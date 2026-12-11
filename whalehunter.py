#!/usr/bin/env python3
"""WhaleHunter: find Hyperliquid wallets whose entries preceded sharp moves. Run: python whalehunter.py"""
import json, os, re, sqlite3, subprocess, threading, time, urllib.request, urllib.error
from flask import Flask, request, jsonify

API = "https://api.hyperliquid.xyz/info"
BOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"  # unofficial, may change
HOUR, GAP = 3_600_000, 2.5  # GAP: pause between API calls (rate limit)
ADDR = re.compile(r"0x[0-9a-fA-F]{40}")
app = Flask(__name__)
db_lock, net_lock = threading.Lock(), threading.Lock()
scan = {"running": False, "msg": "Abhi scan nahi chala.", "results": []}

def q(sql, args=()):
    with db_lock:
        con = sqlite3.connect("whalehunter.db")
        con.row_factory = sqlite3.Row
        with con:
            rows = [dict(r) for r in con.execute(sql, args).fetchall()]
        con.close()
        return rows

def http(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
        headers={"Content-Type": "application/json", "User-Agent": "wh/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

def info(**body):
    for wait in (10, 30, 60, 0):
        with net_lock:
            time.sleep(GAP)
        try:
            return http(API, body)
        except urllib.error.HTTPError as e:
            if e.code != 429 or not wait:
                raise
            time.sleep(wait)

# ---------- analysis ----------
def outcome(c, i, side, p):
    """Enter at open of candle i. True only if target comes before stop inside the horizon."""
    entry = float(c[i]["o"])
    for k in c[i:i + p["horizon"]]:
        up = (float(k["h"]) / entry - 1) * 100
        down = (1 - float(k["l"]) / entry) * 100
        good, bad = (up, down) if side > 0 else (down, up)
        if bad >= p["stop"]:  # same candle me dono ho to loss maana
            return False
        if good >= p["target"]:
            return True
    return False

def candles(coin, start, cache):
    if coin not in cache:
        c = info(type="candleSnapshot", req={"coin": coin, "interval": "1h",
                 "startTime": start, "endTime": int(time.time() * 1000)})[:-1]
        base = {}
        for side in (1, -1):  # baseline: kisi bhi random time par entry ka result
            n = len(c) - p_now["horizon"]
            base[side] = sum(outcome(c, i, side, p_now) for i in range(n)) / n if n > 0 else 0
        cache[coin] = (c, base)
    return cache[coin]

def fills_since(addr, start, pages=5):
    out = []
    for _ in range(pages):
        page = info(type="userFillsByTime", user=addr, startTime=start)
        out += page
        if len(page) < 2000:
            break
        start = page[-1]["time"] + 1
    return out

def analyse(addr, p, start, cache):
    trades, last = [], {}
    for f in sorted(fills_since(addr, start), key=lambda x: x["time"]):
        coin, d = f["coin"], f.get("dir", "")
        if not d.startswith("Open") or "@" in coin or ":" in coin or "/" in coin:
            continue
        side = 1 if "Long" in d else -1
        if p["coin"] and coin != p["coin"]:
            continue
        if f["time"] - last.get((coin, side), 0) < p["horizon"] * HOUR:
            continue  # ek hi move ko baar baar mat gino
        c, base = candles(coin, start, cache)
        i = next((n for n, k in enumerate(c) if k["t"] > f["time"]), None)
        if i is None or i + p["horizon"] > len(c):
            continue
        last[(coin, side)] = f["time"]
        trades.append((coin, outcome(c, i, side, p), base[side]))
    n = len(trades)
    if n < p["min_entries"]:
        return None
    rate = lambda t: round(100 * sum(x[1] for x in t) / len(t)) if t else 0
    base = round(100 * sum(x[2] for x in trades) / n)
    hit, old, new = rate(trades), rate(trades[:n // 2]), rate(trades[n // 2:])
    edge = hit - base
    # score: edge ko sample size se discount karo
    score = round(edge * n / (n + 10), 1)
    verdict = ("Mazboot" if n >= 20 and edge >= 15 and min(old, new) > base
               else "Dekhne layak" if edge >= 8 else "Luck jaisa")
    wins = [x[0] for x in trades if x[1]]
    return {"address": addr, "entries": n, "hit": hit, "base": base, "edge": edge, "old": old,
            "new": new, "score": score, "verdict": verdict,
            "coins": sorted(set(wins), key=wins.count, reverse=True)[:5]}

def candidates(p):
    if p["addresses"]:
        return [(a, None) for a in p["addresses"]]
    out = []
    for r in http(BOARD)["leaderboardRows"]:
        value = float(r["accountValue"])
        month = dict(r["windowPerformances"]).get("month", {})
        pnl, vlm = float(month.get("pnl", 0)), float(month.get("vlm", 0))
        # bahut zyada turnover = aksar market maker, copy karne layak nahi
        if value >= p["min_value"] and pnl > 0 and 0 < vlm / value < 200:
            out.append((r["ethAddress"], value, pnl / value))
    out.sort(key=lambda x: x[2], reverse=True)
    return [(a, v) for a, v, _ in out[:p["wallets"]]]

p_now = {}

def run_scan(p):
    try:
        p_now.update(p)
        start = int(time.time() * 1000) - p["days"] * 24 * HOUR
        cache, found = {}, candidates(p)
        for n, (addr, value) in enumerate(found, 1):
            scan["msg"] = f"Wallet {n}/{len(found)} check ho raha hai..."
            try:
                r = analyse(addr, p, start, cache)
                if r:
                    r["value"] = value
                    scan["results"] = sorted(scan["results"] + [r], key=lambda x: x["score"], reverse=True)
            except Exception as e:
                print("skip", addr, e)
        scan["msg"] = f"Scan poora. {len(scan['results'])} wallets me kaafi entries mili."
    except Exception as e:
        scan["msg"] = f"Scan ruk gaya: {e}"
    finally:
        scan["running"] = False

# ---------- live tracking ----------
def snapshot(addr):
    s = info(type="clearinghouseState", user=addr)
    pos = {x["position"]["coin"]: x["position"] for x in s["assetPositions"]}
    return float(s["marginSummary"]["accountValue"]), pos

def alert(text):
    q("INSERT INTO alerts VALUES(?,?)", (int(time.time()), text))
    try:  # Termux:API ho to phone par asli notification + awaaz + vibration
        subprocess.run(["termux-notification", "--title", "WhaleHunter", "--content", text, "--priority", "high",
                        "--sound", "--vibrate", "400,200,400"], timeout=8, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass
    token, chat = os.getenv("TG_TOKEN"), os.getenv("TG_CHAT")
    if token and chat:
        try:
            http(f"https://api.telegram.org/bot{token}/sendMessage", {"chat_id": chat, "text": text})
        except Exception as e:
            print("telegram:", e)

def track():
    while True:
        for w in q("SELECT * FROM watch"):
            try:
                value, pos = snapshot(w["address"])
                q("UPDATE watch SET info=? WHERE address=?", (json.dumps({"value": value, "pos": list(pos.values())}), w["address"]))
                new = {c: float(x["szi"]) for c, x in pos.items()}
                if w["pos"] is not None:
                    old = json.loads(w["pos"])
                    for c in set(old) | set(new):
                        a, b = old.get(c, 0), new.get(c, 0)
                        if a == b or (a * b > 0 and abs(b - a) < abs(a) * .1):
                            continue
                        side = "LONG" if (b or a) > 0 else "SHORT"
                        fresh = b and a * b <= 0
                        what = ("NAYI ENTRY" if fresh else "BAND" if not b
                                else "BADHAYA" if abs(b) > abs(a) else "GHATAYA")
                        past = [x for x in trades_of(w["address"]) if x["coin"] == c and x["side"] == side]
                        r = stats(past)
                        record = f" | is coin par record: {r['win']}% win, {r['n']} trades" if past else " | is coin par record nahi"
                        alert(f"{w['label']}: {c} {side} {what} (size {a:g} se {b:g}){record}")
                        paper_event(w, c, a, b)
                        if fresh:
                            px = float(info(type="allMids").get(c, 0))
                            if px:
                                q("INSERT INTO signals VALUES(?,?,?,?,?)", (int(time.time()), w["label"], c, 1 if b > 0 else -1, px))
                q("UPDATE watch SET pos=? WHERE address=?", (json.dumps(new), w["address"]))
            except Exception as e:
                print("track:", w["label"], e)
        time.sleep(30)

# ---------- saved wallet history + stats ----------
def collect():
    while True:
        for w in q("SELECT address,label FROM watch WHERE synced<?", (int(time.time()) - 900,)):
            try:
                a = w["address"]
                last = q("SELECT MAX(ts) t FROM fills WHERE address=?", (a,))[0]["t"]
                start = last or int(time.time() * 1000) - 150 * 24 * HOUR
                for f in fills_since(a, start):
                    q("INSERT OR IGNORE INTO fills VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (a, f["tid"], f["time"], f["coin"], f.get("dir", ""), f["side"], float(f["px"]),
                       float(f["sz"]), float(f.get("closedPnl", 0)), float(f.get("fee", 0)),
                       float(f.get("startPosition", 0))))
                q("UPDATE watch SET synced=? WHERE address=?", (int(time.time()), a))
            except Exception as e:
                print("history:", w["label"], e)
        time.sleep(15)

def trades_from(rows):
    """Ek trade = position khulne se poori band hone tak."""
    open_, done = {}, []
    def new(c, size, ts):
        return {"coin": c, "side": "LONG" if size > 0 else "SHORT", "t0": ts, "pnl": 0,
                "iq": 0, "iv": 0, "oq": 0, "ov": 0, "avgdown": False}
    def add(t, q_, px):
        if t["iq"]:
            avg = t["iv"] / t["iq"]
            if (px < avg * .99) if t["side"] == "LONG" else (px > avg * 1.01):
                t["avgdown"] = True
        t["iq"] += q_
        t["iv"] += q_ * px
    for f in rows:
        if "Long" not in f["dir"] and "Short" not in f["dir"]:
            continue
        c, a, px = f["coin"], f["start"], f["px"]
        b = a + (f["sz"] if f["side"] == "B" else -f["sz"])
        if abs(b) < 1e-9:
            b = 0
        if abs(a) < 1e-9:
            a = 0
            open_[c] = new(c, b, f["ts"])
        t = open_.get(c)
        flip = a * b < 0
        if t:
            t["pnl"] += f["pnl"] - f["fee"]
            if abs(b) > abs(a) and not flip:
                add(t, abs(b) - abs(a), px)
            else:
                out = abs(a) if flip else abs(a) - abs(b)
                t["oq"] += out
                t["ov"] += out * px
            if b == 0 or flip:
                del open_[c]
                if t["iq"] and t["oq"]:
                    entry, exit_ = t["iv"] / t["iq"], t["ov"] / t["oq"]
                    move = (exit_ / entry - 1) * 100 * (1 if t["side"] == "LONG" else -1)
                    done.append({**t, "t1": f["ts"], "entry": entry, "exit": exit_,
                                 "move": move, "size": t["iv"]})
        if flip:
            open_[c] = new(c, b, f["ts"])
            add(open_[c], abs(b), px)
    return done

def trades_of(addr):
    return trades_from(q("SELECT * FROM fills WHERE address=? ORDER BY ts, rowid", (addr,)))

def stats(t):
    n = len(t)
    wins = [x["pnl"] for x in t if x["pnl"] > 0]
    loss = [-x["pnl"] for x in t if x["pnl"] <= 0]
    net = sum(wins) - sum(loss)
    pf = min(sum(wins) / sum(loss), 99) if sum(loss) else (99 if wins else 0)
    total = peak = dd = 0
    for x in t:
        total += x["pnl"]
        peak = max(peak, total)
        dd = max(dd, peak - total)
    # Wilson lower bound: kam trades wale high winrate par kam bharosa
    p, z = len(wins) / n if n else 0, 1.96
    low = (p + z*z/(2*n) - z * ((p*(1-p) + z*z/(4*n)) / n) ** .5) / (1 + z*z/n) if n else 0
    return {"n": n, "win": round(p * 100), "net": net, "pf": round(pf, 2), "dd": dd,
            "avg_win": sum(wins) / len(wins) if wins else 0, "avg_loss": sum(loss) / len(loss) if loss else 0,
            "hold": round(sum(x["t1"] - x["t0"] for x in t) / n / HOUR, 1) if n else 0,
            "month": sum(x["pnl"] for x in t if x["t1"] > (time.time() - 30 * 86400) * 1000),
            "score": round(low * 100 * min(pf, 3) / 3, 1) if net > 0 else 0}

def mid(values, frac=.5):
    v = sorted(values)
    return v[int((len(v) - 1) * frac)] if v else 0

def strategy(t):
    if len(t) < 5:
        return ["Strategy samajhne ke liye trades kam hain."]
    n = len(t)
    hold = mid([(x["t1"] - x["t0"]) / HOUR for x in t])
    style = "Scalper (copy karna mushkil)" if hold < 1 else "Intraday" if hold < 24 else "Swing"
    longs = round(100 * sum(x["side"] == "LONG" for x in t) / n)
    names = [x["coin"] for x in t]
    out = [f"Style: {style}, aam hold {hold:.1f} ghante",
           f"Long {longs}%, Short {100 - longs}%",
           "Pasandida coins: " + ", ".join(sorted(set(names), key=names.count, reverse=True)[:4]),
           f"Aam position size ${mid([x['size'] for x in t]):,.0f}",
           f"Loss me aur kharidta hai: {round(100 * sum(x['avgdown'] for x in t) / n)}% trades"]
    for side in ("LONG", "SHORT"):
        w = [x["move"] for x in t if x["side"] == side and x["move"] > 0]
        l = [-x["move"] for x in t if x["side"] == side and x["move"] <= 0]
        if w:
            out.append(f"{side} jeet me aam move {mid(w):.1f}% (80% jeet {mid(w, .8):.1f}% tak)"
                       + (f", haar me {mid(l):.1f}% par nikalta hai" if l else ""))
    return out

def entry_habit(t):
    cache, trend, against, seen = {}, 0, 0, 0
    for x in t[-30:]:
        c = x["coin"]
        if c not in cache:
            if len(cache) >= 6:
                continue
            cache[c] = info(type="candleSnapshot", req={"coin": c, "interval": "1h",
                "startTime": int(time.time() * 1000) - 160 * 24 * HOUR, "endTime": int(time.time() * 1000)})
        before = [k for k in cache[c] if k["T"] < x["t0"]][-24:]
        if len(before) < 24:
            continue
        chg = (float(before[-1]["c"]) / float(before[0]["o"]) - 1) * 100 * (1 if x["side"] == "LONG" else -1)
        seen += 1
        trend += chg > 1
        against += chg < -1
    if not seen:
        return "Entry aadat: data nahi mila"
    return f"Entry aadat ({seen} trades): {round(100*trend/seen)}% trend ke saath, {round(100*against/seen)}% trend ke ulta"

@app.get("/api/profile/<addr>")
def profile(addr):
    t = trades_of(addr)
    return jsonify(strategy=strategy(t) + [entry_habit(t)], trades=t[::-1][:60])

@app.get("/api/best")
def best():
    out, votes = [], {}
    for w in q("SELECT address,label,info,synced,src FROM watch"):
        t = trades_of(w["address"])
        now = json.loads(w["info"] or "{}")
        pos = now.get("pos", [])
        r = {**stats(t), "address": w["address"], "label": w["label"], "synced": w["synced"],
             "upnl": sum(float(p["unrealizedPnl"]) for p in pos)}
        r["verdict"] = ("Data kam" if r["n"] < 20 else "Avoid" if r["net"] <= 0
                        else "Accha" if r["pf"] >= 1.5 and r["month"] > 0 and r["net"] + r["upnl"] > 0 else "Average")
        flags = []
        if r["avg_loss"] > 2 * r["avg_win"]:
            flags.append("Loss, win se 2 guna se bada")
        if r["upnl"] < 0 and -r["upnl"] > max(r["net"], 0) * .5:
            flags.append("Bada loss abhi khula pada hai, winrate dhokha de sakta hai")
            r["verdict"] = "Avoid"
        r["flags"] = flags
        r["kind"] = classify(t, now.get("value", 0))
        r["src"] = w.get("src") or "manual"
        groups = {}
        for x in t:
            groups.setdefault((x["coin"], x["side"]), []).append(x)
        coins = [{"coin": c, "side": d, **stats(g)} for (c, d), g in groups.items()]
        r["coins"] = sorted([c for c in coins if c["n"] >= 5 and c["net"] > 0 and c["pf"] > 1.2],
                            key=lambda c: c["score"], reverse=True)[:3]
        good = {(c["coin"], c["side"]) for c in r["coins"]}
        r["open"] = []
        for p in pos:
            key = (p["coin"], "LONG" if float(p["szi"]) > 0 else "SHORT")
            strong = key in good and r["verdict"] == "Accha"
            r["open"].append({"coin": key[0], "side": key[1], "entry": p["entryPx"], "strong": strong})
            if r["verdict"] == "Accha":
                votes.setdefault(key, []).append(w["label"])
        out.append(r)
    out.sort(key=lambda r: (r["verdict"] == "Accha", r["score"]), reverse=True)
    agree = [{"coin": c, "side": d, "who": v} for (c, d), v in votes.items() if len(v) >= 2]
    return jsonify(wallets=out, agree=sorted(agree, key=lambda x: len(x["who"]), reverse=True))

# ---------- paper trading (top wallets ko copy) ----------
SLIP, FEE = 0.0005, 0.00045  # slippage aur fee, har side par
DEF = {"on": 0, "balance": 10000, "size_pct": 10, "atr_mult": 3, "auto_scan_h": 6, "auto_on": 0}
_top = {"t": 0, "ids": []}

def paper_tables():
    q("CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT)")
    q("CREATE TABLE IF NOT EXISTS evaluated(address TEXT PRIMARY KEY, ts INTEGER)")
    q("CREATE TABLE IF NOT EXISTS paper(id INTEGER PRIMARY KEY, ts INTEGER, label TEXT, address TEXT, coin TEXT, side TEXT, qty REAL, entry REAL, sl REAL, ts_close INTEGER, exit REAL, reason TEXT, pnl REAL)")

def cfg():
    c = dict(DEF)
    for r in q("SELECT k,v FROM settings"):
        c[r["k"]] = float(r["v"])
    return c

def top_ids():
    """Abhi ke sabse acche (verdict 'Accha') 2 wallets. 10 minute cache."""
    if time.time() - _top["t"] > 600:
        with app.app_context():
            d = best().get_json()
        _top.update(t=time.time(), ids=[(w["address"], w["label"]) for w in d["wallets"] if w["verdict"] == "Accha"][:2])
    return _top["ids"]

def atr(coin):
    now = int(time.time() * 1000)
    k = info(type="candleSnapshot", req={"coin": coin, "interval": "1h", "startTime": now - 40 * HOUR, "endTime": now})
    tr = [max(float(k[i]["h"]) - float(k[i]["l"]), abs(float(k[i]["h"]) - float(k[i - 1]["c"])),
              abs(float(k[i]["l"]) - float(k[i - 1]["c"]))) for i in range(1, len(k))][-14:]
    return sum(tr) / len(tr) if tr else 0

def open_paper(w, coin, side, c):
    if q("SELECT 1 FROM paper WHERE address=? AND coin=? AND ts_close IS NULL", (w["address"], coin)):
        return
    if q("SELECT COUNT(*) n FROM paper WHERE ts_close IS NULL")[0]["n"] >= 60:
        return
    mid = float(info(type="allMids").get(coin, 0))
    if not mid:
        return
    sign = 1 if side == "LONG" else -1
    entry = mid * (1 + SLIP * sign)
    equity = c["balance"] + (q("SELECT SUM(pnl) p FROM paper WHERE ts_close IS NOT NULL")[0]["p"] or 0)
    dist = max(atr(coin) * c["atr_mult"], entry * 0.015)
    sl = entry - sign * dist
    q("INSERT INTO paper(ts,label,address,coin,side,qty,entry,sl) VALUES(?,?,?,?,?,?,?,?)",
      (int(time.time() * 1000), w["label"], w["address"], coin, side, min(equity * 0.005 / (dist / entry), equity * 0.10) / entry, entry, sl))
    alert(f"PAPER ENTRY: {coin} {side} @ {entry:.6g} (SL {sl:.6g}), copy of {w['label']}")

def close_row(r, mid, reason):
    sign = 1 if r["side"] == "LONG" else -1
    exit_ = mid * (1 - SLIP * sign)
    pnl = sign * (exit_ - r["entry"]) * r["qty"] - FEE * (r["entry"] + exit_) * r["qty"]
    q("UPDATE paper SET ts_close=?, exit=?, reason=?, pnl=? WHERE id=?", (int(time.time() * 1000), exit_, reason, pnl, r["id"]))
    alert(f"PAPER EXIT: {r['coin']} {r['side']} ({r['label']}) {pnl:+.2f}$, {reason}")

def close_where(address, coin, reason):
    mid = None
    for r in q("SELECT * FROM paper WHERE address=? AND coin=? AND ts_close IS NULL", (address, coin)):
        mid = mid or float(info(type="allMids").get(coin, r["entry"]))
        close_row(r, mid, reason)

def paper_event(w, coin, a, b):
    """track() se bulaya jata hai jab wallet ki position badle."""
    if a and (b == 0 or a * b < 0):
        close_where(w["address"], coin, "wallet ne nikala")
    c = cfg()
    if b and a * b <= 0 and c["on"] and w.get("paper", 1) != 0:
        open_paper(w, coin, "LONG" if b > 0 else "SHORT", c)

def paper_loop():
    while True:
        try:
            rows = q("SELECT * FROM paper WHERE ts_close IS NULL")
            mids = info(type="allMids") if rows else {}
            for r in rows:
                mid = float(mids.get(r["coin"], 0))
                if mid and ((mid <= r["sl"]) if r["side"] == "LONG" else (mid >= r["sl"])):
                    close_row(r, mid, "SL laga")
        except Exception as e:
            print("paper:", e)
        time.sleep(20)

auto = {"msg": "Auto scan band hai.", "now": False, "last": 0}
MAXW = 15

def to_rows(fills):
    return [{"ts": f["time"], "coin": f["coin"], "dir": f.get("dir", ""), "side": f["side"], "px": float(f["px"]),
             "sz": float(f["sz"]), "pnl": float(f.get("closedPnl", 0)), "fee": float(f.get("fee", 0)),
             "start": float(f.get("startPosition", 0))} for f in fills]

def classify(t, value=0):
    if len(t) < 5:
        return "Data kam"
    hold = mid([(x["t1"] - x["t0"]) / HOUR for x in t])
    tpd = len(t) / max(1, (t[-1]["t1"] - t[0]["t0"]) / (24 * HOUR))
    kind = "Scalper" if hold < 1 else "Daily trader" if hold < 24 else "Swing trader" if hold < 168 else "Investor (lamba hold)"
    return kind + (", fund/whale jaisa size (pakka nahi)" if value >= 5e6 else "") + f" ({tpd:.1f} trade/din)"

def analyse(rows, value=0, pos=None):
    t = trades_from(sorted(rows, key=lambda f: f["ts"]))
    r, now, notes = stats(t), time.time() * 1000, []
    if t:
        idle = (now - t[-1]["t1"]) / 86400000
        wins = sorted((x["pnl"] for x in t if x["pnl"] > 0), reverse=True)
        if idle > 14:
            notes.append(f"{idle:.0f} din se koi trade band nahi hua, inactive ho sakta hai")
        if wins and r["net"] > 0 and wins[0] > .4 * sum(wins):
            notes.append("Zyada munafa ek hi trade se aaya, bharosa kam")
        if r["avg_loss"] > 2 * r["avg_win"]:
            notes.append("Aam loss, aam jeet se 2 guna se bada")
        longs = round(100 * sum(x["side"] == "LONG" for x in t) / len(t))
        notes.append(f"Long {longs}%, Short {100 - longs}% trades")
        names = [x["coin"] for x in t]
        notes.append("Zyada trade: " + ", ".join(sorted(set(names), key=names.count, reverse=True)[:4]))
        notes.append(f"Sabse bada loss {min(x['pnl'] for x in t):,.0f}$, sabse badi jeet {max(x['pnl'] for x in t):,.0f}$")
    for p in pos or []:
        if float(p["leverage"]["value"]) > 20:
            notes.append(f"{p['coin']} par {p['leverage']['value']}x leverage, bahut risky")
        if value and float(p["positionValue"]) > .5 * value:
            notes.append(f"{p['coin']} akeli position account ka aadha hissa hai")
    if pos and sum(float(p["unrealizedPnl"]) for p in pos) < -.3 * max(r["net"], 1):
        notes.append("Abhi khule trades me bada loss pada hai")
    hold = mid([(x["t1"] - x["t0"]) / HOUR for x in t])
    recent = sum(x["t1"] > now - 14 * 86400000 for x in t)
    return {"stats": r, "kind": classify(t, value), "hold": hold, "recent": recent, "notes": notes,
            "ok": qualifies(r, hold, recent)}

def qualifies(r, hold, recent):
    return (r["n"] >= 20 and r["win"] >= 60 and r["net"] > 0 and r["pf"] >= 1.5 and r["month"] > 0
            and hold >= 1 and recent >= 5 and r["avg_loss"] <= 3 * r["avg_win"])

def drop_wallet(addr):
    q("DELETE FROM watch WHERE address=?", (addr,))
    q("DELETE FROM fills WHERE address=?", (addr,))

def auto_add(addr, score):
    mine = q("SELECT address,score FROM watch WHERE src='auto' ORDER BY score")
    if len(mine) >= MAXW:
        weak = next((x for x in mine if not q("SELECT 1 FROM paper WHERE address=? AND ts_close IS NULL", (x["address"],))), None)
        if not weak or score <= (weak["score"] or 0) * 1.2:
            return False
        drop_wallet(weak["address"])
    q("INSERT OR IGNORE INTO watch(address,label,src,score) VALUES(?,?,?,?)", (addr, "auto-" + addr[2:8], "auto", score))
    return True

def auto_cycle():
    """Leaderboard se bahut wallets uthao, 120 din ki history se parkho, jo criteria pass kare unhe watch me daalo."""
    auto["msg"] = "Leaderboard le raha hai..."
    now = int(time.time())
    skip = {r["address"] for r in q("SELECT address FROM evaluated WHERE ts>?", (now - 3 * 86400,))}
    skip |= {r["address"] for r in q("SELECT address FROM watch")}
    pool = []
    for r in http(BOARD)["leaderboardRows"]:
        perf = dict(r["windowPerformances"])
        mo, al, v = perf.get("month", {}), perf.get("allTime", {}), float(r["accountValue"])
        vl = float(mo.get("vlm", 0))
        if (r["ethAddress"] not in skip and v >= 20000 and float(mo.get("pnl", 0)) > 0
                and float(al.get("pnl", 0)) > 0 and 0 < vl / v < 200):
            pool.append((float(mo.get("roi", 0)), r["ethAddress"], v))
    pool = sorted(pool, reverse=True)[:200]
    added = good = 0
    for i, (_, addr, v) in enumerate(pool, 1):
        auto["msg"] = f"Auto scan: {i}/{len(pool)} wallets parkhe, {good} criteria me pass, {added} list me jude"
        try:
            an = analyse(to_rows(fills_since(addr, now * 1000 - 120 * 86400000, 2)), v)
            q("INSERT OR REPLACE INTO evaluated VALUES(?,?)", (addr, now))
            if an["ok"]:
                good += 1
                added += auto_add(addr, an["stats"]["score"])
        except Exception as e:
            print("auto:", addr, e)
    with app.app_context():
        for w in best().get_json()["wallets"]:
            if w["src"] == "auto" and w["verdict"] == "Avoid" and not q("SELECT 1 FROM paper WHERE address=? AND ts_close IS NULL", (w["address"],)):
                drop_wallet(w["address"])
    auto["msg"] = f"Auto scan poora: {len(pool)} wallets parkhe, {good} pass, {added} naye jude. Agla scan thodi der me."

def autoscan():
    while True:
        try:
            c = cfg()
            if (auto["now"] or (c["auto_on"] and time.time() - auto["last"] > c["auto_scan_h"] * 3600)) and not scan["running"]:
                auto.update(now=False, last=time.time())
                auto_cycle()
        except Exception as e:
            auto["msg"] = f"Auto scan error: {e}"
        time.sleep(20)

def prow(w, rows, open_):
    s = stats([{"pnl": r["pnl"], "t0": r["ts"], "t1": r["ts_close"]} for r in rows])
    v = "Data kam" if s["n"] < 5 else "Kharab" if s["net"] <= 0 or s["win"] < 40 else "Sahi" if s["win"] >= 55 else "Theek"
    return {"address": w["address"], "label": w["label"], "copy": w["paper"] != 0, "verdict": v,
            "open": sum(o["address"] == w["address"] for o in open_), **s}

@app.get("/api/auto")
def auto_view():
    c = cfg()
    return jsonify(msg=auto["msg"], on=c["auto_on"], hours=c["auto_scan_h"])

@app.post("/api/auto/run")
def auto_run():
    auto["now"] = True
    return jsonify(ok=True)

@app.post("/api/scan/clear")
def scan_clear():
    if not scan["running"]:
        scan.update(results=[], msg="Saaf kar diya.")
    return jsonify(ok=True)

@app.get("/api/newalerts")
def newalerts():
    return jsonify(q("SELECT * FROM alerts WHERE ts>? ORDER BY ts DESC LIMIT 5", (int(float(request.args.get("since", 0))),)))

@app.post("/api/paper/wallet")
def paper_wallet():
    d = request.get_json()
    if d.get("action") == "clear":
        q("DELETE FROM paper WHERE address=?", (d["address"],))
    else:
        q("UPDATE watch SET paper=1-COALESCE(paper,1) WHERE address=?", (d["address"],))
    return jsonify(ok=True)

@app.get("/api/paper")
def paper_view():
    c = cfg()
    open_ = q("SELECT * FROM paper WHERE ts_close IS NULL ORDER BY ts DESC")
    mids = info(type="allMids") if open_ else {}
    for r in open_:
        mid = float(mids.get(r["coin"], r["entry"]))
        r["now"] = mid
        r["upnl"] = (1 if r["side"] == "LONG" else -1) * (mid - r["entry"]) * r["qty"]
    closed = q("SELECT * FROM paper WHERE ts_close IS NOT NULL ORDER BY ts_close")
    as_t = lambda rows: [{"pnl": r["pnl"], "t0": r["ts"], "t1": r["ts_close"]} for r in rows]
    by = {}
    for r in closed:
        by.setdefault(r["address"], []).append(r)
    realized = sum(r["pnl"] for r in closed)
    return jsonify(cfg=c, copying=[w["label"] for w in q("SELECT label FROM watch WHERE paper!=0")], open=open_, closed=closed[::-1][:30],
                   equity=c["balance"] + realized + sum(r["upnl"] for r in open_), stats=stats(as_t(closed)),
                   wallets=[prow(w, by.get(w["address"], []), open_) for w in q("SELECT address,label,paper FROM watch")])

@app.post("/api/paper/settings")
def paper_set():
    d = request.get_json()
    lim = {"on": (0, 1), "auto_on": (0, 1), "balance": (100, 1e8), "auto_scan_h": (1, 168)}
    for k, (lo, hi) in lim.items():
        if k in d:
            q("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, str(min(hi, max(lo, float(d[k]))))))
    _top["t"] = 0
    return jsonify(ok=True)

@app.post("/api/paper/reset")
def paper_reset():
    q("DELETE FROM paper")
    q("INSERT OR REPLACE INTO settings VALUES('balance',?)", (str(min(1e8, max(100, float(request.get_json().get("balance", 10000))))),))
    return jsonify(ok=True)

@app.post("/api/paper/close/<int:i>")
def paper_close(i):
    for r in q("SELECT * FROM paper WHERE id=? AND ts_close IS NULL", (i,)):
        close_row(r, float(info(type="allMids").get(r["coin"], r["entry"])), "haath se band")
    return jsonify(ok=True)

# ---------- web ----------
@app.errorhandler(Exception)
def fail(e):
    return jsonify(error=str(e)), getattr(e, "code", 500)

@app.post("/api/scan")
def start_scan():
    d = request.get_json()
    if scan["running"]:
        return jsonify(error="Ek scan pehle se chal raha hai"), 409
    num = lambda k, lo, hi: min(hi, max(lo, float(d[k])))
    p = {"days": int(num("days", 14, 150)), "target": num("target", 1, 100), "stop": num("stop", 1, 50),
         "horizon": int(num("horizon", 4, 168)), "min_entries": int(num("min_entries", 3, 100)),
         "wallets": int(num("wallets", 5, 200)), "min_value": num("min_value", 0, 1e9),
         "coin": d.get("coin", "").strip().upper(), "addresses": ADDR.findall(d.get("addresses", ""))}
    scan.update(running=True, msg="Shuru ho raha hai...", results=[])
    threading.Thread(target=run_scan, args=(p,), daemon=True).start()
    return jsonify(ok=True)

@app.get("/api/scan")
def scan_status():
    return jsonify(scan)

@app.get("/api/wallet/<addr>")
def wallet(addr):
    if not ADDR.fullmatch(addr):
        return jsonify(error="Address 0x se shuru, 42 characters ka hona chahiye"), 400
    value, pos = snapshot(addr)
    spot = info(type="spotClearinghouseState", user=addr)["balances"]
    fills = info(type="userFills", user=addr)[:30]
    an = analyse(to_rows(fills_since(addr, int(time.time() * 1000) - 150 * 86400000, 3)), value, list(pos.values()))
    return jsonify(an=an, value=value, positions=list(pos.values()),
                   spot=[b for b in spot if float(b["total"])], fills=fills)

@app.post("/api/watch")
def watch():
    d = request.get_json()
    a = d.get("address", "")
    if not ADDR.fullmatch(a):
        return jsonify(error="Galat address"), 400
    if d.get("remove"):
        q("DELETE FROM watch WHERE address=?", (a,))
        q("DELETE FROM fills WHERE address=?", (a,))
    else:
        q("INSERT OR IGNORE INTO watch(address,label) VALUES(?,?)", (a, (d.get("label") or a[:10])[:30]))
    return jsonify(ok=True)

@app.get("/api/live")
def live():
    sig = q("SELECT * FROM signals ORDER BY ts DESC LIMIT 30")
    if sig:
        mids = info(type="allMids")
        for s in sig:
            s["move"] = (float(mids.get(s["coin"], s["px"])) / s["px"] - 1) * 100 * s["side"]
    return jsonify(watch=q("SELECT address,label FROM watch"), signals=sig,
                   alerts=q("SELECT * FROM alerts ORDER BY ts DESC LIMIT 30"))

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>WhaleHunter</title><style>
:root{color-scheme:light dark;--bg:#edf2f7;--fg:#13233a;--card:#fff;--line:#c6d3e3;--hi:#1857a8}
@media(prefers-color-scheme:dark){:root{--bg:#0f1b2d;--fg:#e4edf8;--card:#182943;--line:#324a6c;--hi:#8fc0ff}}
body{margin:0 auto;max-width:760px;padding:12px;background:var(--bg);color:var(--fg);font:15px system-ui}
input,textarea,button{font:inherit;padding:8px;width:100%;box-sizing:border-box;margin:2px 0}
button{background:var(--card);color:var(--hi);border:1px solid var(--line)}
nav,.g{display:grid;grid-template-columns:1fr 1fr 1fr;gap:6px}nav{grid-template-columns:repeat(5,1fr);position:sticky;top:0;background:var(--bg)}
.r{background:var(--card);border-bottom:1px solid var(--line);padding:10px;overflow-wrap:anywhere}small{opacity:.75}label{font-size:13px}</style>
<h1>WhaleHunter</h1><button id=snd onclick=soundOn()>Alert awaaz + notification chalu karo</button><nav><button onclick=tab('s')>Scan</button><button onclick=tab('f')>Wallet search</button><button onclick=tab('l')>Live</button><button onclick=tab('b')>Best IDs</button><button onclick=tab('pt')>Paper</button></nav><p id=msg></p>
<section id=s><h3>Auto scan (bot khud parkhta hai)</h3><label><input id=aon type=checkbox style="width:auto"> Auto scan chalu</label>
<div class=g><label>Har kitne ghante<input id=ahrs type=number value=6></label><button onclick=asave()>Save</button><button onclick=arun()>Abhi chalao</button></div><p id=ast></p>
<h3>Manual scan</h3><div class=g>
<label>Kitne din<input id=days value=90 type=number></label><label>Move %<input id=target value=8 type=number></label><label>Kitne ghante me<input id=horizon value=48 type=number></label>
<label>Stop %<input id=stop value=4 type=number></label><label>Min entries<input id=min_entries value=8 type=number></label><label>Wallets scan<input id=wallets value=40 type=number></label>
<label>Min balance $<input id=min_value value=100000 type=number></label><label>Sirf coin<input id=coin placeholder=sab></label></div>
<textarea id=addresses placeholder="Optional: apne addresses paste karo (warna leaderboard se uthega)"></textarea>
<button onclick=go()>Scan shuru karo</button><button onclick=clr()>Screen saaf karo</button><p id=st></p><div id=res></div></section>
<section id=f hidden><input id=addr placeholder="0x wallet address"><button onclick=find()>Wallet dekho</button><div id=out></div></section>
<section id=b hidden><input id=nid placeholder="0x address save karo"><button onclick="add($('nid').value.trim())">Save aur track karo</button><div id=best></div></section>
<section id=pt hidden><label><input id=pon type=checkbox style="width:auto"> Paper trading chalu (sab tracked wallets copy)</label>
<div class=g><input id=pbal type=number placeholder="Balance $"><button onclick=psave()>Save</button><button onclick=preset()>Sab paper data clear</button></div><div id=pview></div></section>
<section id=l hidden><div id=live></div></section>
<script>
const $=i=>document.getElementById(i);
const e=s=>String(s??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const m=n=>(n<0?'-$':'$')+Math.round(Math.abs(n)).toLocaleString('en');
const t=s=>new Date(s).toLocaleString();
const box=a=>a.map(x=>`<div class=r>${x}</div>`).join('')||'<div class=r>Kuch nahi.</div>';
async function api(u,body){const r=await fetch(u,body&&{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}),j=await r.json();if(!r.ok){$('msg').textContent=j.error;throw j}$('msg').textContent='';return j}
function tab(i){for(const x of['s','f','l','b','pt'])$(x).hidden=x!=i;if(i=='l')live();if(i=='b')best();if(i=='pt')paper(1)}
async function go(){const d={};for(const k of['days','target','horizon','stop','min_entries','wallets','min_value','coin','addresses'])d[k]=$(k).value;await api('/api/scan',d);poll()}
async function poll(){const s=await api('/api/scan');$('st').textContent=s.msg;$('res').innerHTML=s.results.map(r=>`<div class=r><b>${r.verdict}</b>, score ${r.score}<br>${r.address}<br>Hit ${r.hit}% vs random ${r.base}% (edge ${r.edge}) , ${r.entries} entries<br><small>Purana half ${r.old}%, naya half ${r.new}%. Coins: ${e(r.coins.join(', '))} ${r.value?'. Balance '+m(r.value):''}</small><div class=g><button onclick="navigator.clipboard.writeText('${r.address}')">Copy</button><button onclick="$('addr').value='${r.address}';tab('f');find()">Dekho</button><button onclick="add('${r.address}')">Track</button></div></div>`).join('');if(s.running)setTimeout(poll,3000)}
async function add(a){const label=prompt('Is wallet ka naam?');if(label===null)return;await api('/api/watch',{address:a,label});$('msg').textContent='Tracking shuru.'}
async function drop(a){if(!confirm('Wallet aur uska saved data hatana hai?'))return;await api('/api/watch',{address:a,remove:1});live();best()}
async function prof(a){const box_=$('p'+a);box_.textContent='Analyse ho raha hai...';const d=await api('/api/profile/'+a);box_.innerHTML=d.strategy.map(e).join('<br>')+'<hr>'+box(d.trades.map(x=>`${e(x.coin)} ${x.side}: ${x.move.toFixed(2)}%, ${m(x.pnl)}<br><small>Entry ${t(x.t0)} @ ${+x.entry.toPrecision(6)}<br>Exit ${t(x.t1)} @ ${+x.exit.toPrecision(6)}</small>`))}
async function best(){const d=await api('/api/best');$('best').innerHTML='<h3>2+ acche wallets ek hi taraf</h3>'+box(d.agree.map(a=>`${e(a.coin)} ${a.side}<br><small>${e(a.who.join(', '))}</small>`))+'<h3>Ranking</h3>'+box(d.wallets.map((w,i)=>`<b>${i<5&&w.verdict=='Accha'?'★ TOP ':''}${i+1}. ${e(w.label)} [${e(w.src)}]: ${w.verdict}</b> (score ${w.score})<br><small>${e(w.kind)}</small><br><small>${e(w.address)}</small><br>${w.synced?'':'History load ho rahi hai...<br>'}Winrate ${w.win}% (${w.n} trades), net ${m(w.net)}, 30 din ${m(w.month)}<br>Profit factor ${w.pf}, drawdown ${m(w.dd)}, khula PnL ${m(w.upnl)}<br><small>Avg win ${m(w.avg_win)}, avg loss ${m(w.avg_loss)}, hold ${w.hold} ghante</small>${w.flags.map(f=>`<br>Savdhan: ${f}`).join('')}<br>Iska record accha: ${w.coins.map(c=>`${e(c.coin)} ${c.side} (${c.win}% of ${c.n}, ${m(c.net)})`).join('; ')||'abhi koi nahi'}<br>Abhi open: ${w.open.map(o=>`${e(o.coin)} ${o.side} @ ${e(o.entry)}${o.strong?' [record se match]':''}`).join('; ')||'kuch nahi'}<button onclick="prof('${w.address}')">Strategy aur trade history</button><div id="p${w.address}"></div><button onclick="drop('${w.address}')">Remove</button>`))}
async function find(){const a=$('addr').value.trim();$('out').textContent='Load ho raha hai...';const w=await api('/api/wallet/'+encodeURIComponent(a));
$('out').innerHTML=anBox(w.an)+`<h3>Perp account ${m(w.value)}</h3><button onclick="add('${e(a)}')">Track karo</button><h3>Khuli positions</h3>`+box(w.positions.map(p=>`${e(p.coin)} ${p.szi>0?'LONG':'SHORT'} ${m(p.positionValue)}<br><small>entry ${e(p.entryPx)}, PnL ${m(p.unrealizedPnl)}, leverage ${e(p.leverage.value)}x</small>`))+'<h3>Spot coins</h3>'+box(w.spot.map(b=>`${e(b.coin)}: ${e(b.total)}`))+'<h3>Recent trades</h3>'+box(w.fills.map(f=>`${e(f.coin)} ${e(f.dir)} ${e(f.sz)} @ ${e(f.px)}<br><small>${t(f.time)}</small>`))}
async function live(){const d=await api('/api/live');$('live').innerHTML='<h3>Tracked wallets</h3>'+box(d.watch.map(w=>`<b>${e(w.label)}</b><br>${e(w.address)}<button onclick="drop('${e(w.address)}')">Hatao</button>`))+'<h3>Alerts</h3>'+box(d.alerts.map(a=>`${e(a.text)}<br><small>${t(a.ts*1000)}</small>`))+'<h3>Scorecard: alert ke baad kya hua</h3>'+box(d.signals.map(s=>`${e(s.label)}: ${e(s.coin)} ${s.side>0?'LONG':'SHORT'}, ab tak ${s.move.toFixed(2)}%<br><small>${t(s.ts*1000)}</small>`))}
let snd=false,last=Date.now()/1000,ctx,once=0;
function anBox(a){if(!a)return'';const s=a.stats;return `<h3>${e(a.kind)}</h3><div class=r>${a.ok?'Auto criteria pass: copy layak':'Auto criteria pass nahi'}<br>Winrate ${s.win}% (${s.n} poore trades), net ${m(s.net)}, 30 din ${m(s.month)}, PF ${s.pf}, drawdown ${m(s.dd)}<br>${a.notes.map(x=>'&bull; '+e(x)).join('<br>')}</div>`}
function ring(x){try{const o=ctx.createOscillator();o.connect(ctx.destination);o.frequency.value=880;o.start();setTimeout(()=>o.stop(),500)}catch(z){}try{new Notification('WhaleHunter',{body:x})}catch(z){}if(navigator.vibrate)navigator.vibrate([300,100,300])}
function soundOn(){ctx=new(window.AudioContext||window.webkitAudioContext)();snd=true;try{Notification.requestPermission()}catch(z){}$('snd').textContent='Alert chalu (page khula rakho)'}
setInterval(async()=>{try{const a=await(await fetch('/api/newalerts?since='+last)).json();if(a.length){last=Math.max(...a.map(x=>x.ts));$('msg').textContent=a[0].text;if(snd)ring(a[0].text)}}catch(z){}},15000);
async function clr(){await api('/api/scan/clear',{});poll()}
async function autoStat(){const d=await api('/api/auto');$('ast').textContent=d.msg;if(!once){once=1;$('aon').checked=!!d.on;$('ahrs').value=d.hours}}
async function asave(){await api('/api/paper/settings',{auto_on:$('aon').checked?1:0,auto_scan_h:$('ahrs').value});$('msg').textContent='Save ho gaya.'}
async function arun(){await api('/api/auto/run',{});autoStat()}
setInterval(()=>{if(!$('s').hidden)autoStat()},5000);autoStat();
async function paper(init){const d=await api('/api/paper'),c=d.cfg,s=d.stats;
if(init){$('pon').checked=!!c.on;$('pbal').value=c.balance}
d.wallets.sort((x,y)=>y.net-x.net);
$('pview').innerHTML=`<h3>Equity ${m(d.equity)} <small>(balance ${m(c.balance)})</small></h3>${d.copying.length} wallets copy ho rahe<br>Sab milake: ${s.n} band trades, winrate ${s.win}%, net ${m(s.net)}, PF ${s.pf}, drawdown ${m(s.dd)}<h3>Kaun kaisa hai</h3>`+box(d.wallets.map(w=>`<b>${e(w.label)}</b>: ${e(w.verdict)}<br>${w.n} trades, win ${w.win}%, net ${m(w.net)}, open ${w.open}<br><button onclick="pw('${w.address}','toggle')">${w.copy?'Copy band karo':'Copy chalu karo'}</button><button onclick="pw('${w.address}','clear')">Iska paper data saaf</button>`))+'<h3>Open paper trades</h3>'+box(d.open.map(r=>`${e(r.coin)} ${r.side} (${e(r.label)})<br><small>entry ${+r.entry.toPrecision(6)}, ab ${+r.now.toPrecision(6)}, SL ${+r.sl.toPrecision(6)}</small><br>PnL ${m(r.upnl)}<button onclick="pclose(${r.id})">Abhi band karo</button>`))+'<h3>Band trades</h3>'+box(d.closed.map(r=>`${e(r.coin)} ${r.side} (${e(r.label)}): ${m(r.pnl)}<br><small>${e(r.reason)}, ${t(r.ts_close)}</small>`))}
async function psave(){await api('/api/paper/settings',{on:$('pon').checked?1:0,balance:$('pbal').value||10000});$('msg').textContent='Save ho gaya.';paper()}
async function preset(){if(!confirm('Saare paper trades mit jayenge. Pakka?'))return;await api('/api/paper/reset',{balance:$('pbal').value||10000});paper(1)}
async function pw(a,act){if(act=='clear'&&!confirm('Is wallet ka paper data mitana hai?'))return;await api('/api/paper/wallet',{address:a,action:act});paper()}
async function pclose(i){await api('/api/paper/close/'+i,{});paper()}
poll();setInterval(()=>{if(!$('l').hidden)live();if(!$('pt').hidden)paper();if(!$('b').hidden&&!$('best').querySelector('hr'))best()},30000);
</script>"""

@app.get("/")
def home():
    return PAGE

if __name__ == "__main__":
    q("CREATE TABLE IF NOT EXISTS watch(address TEXT PRIMARY KEY, label TEXT, pos TEXT)")
    q("CREATE TABLE IF NOT EXISTS alerts(ts INTEGER, text TEXT)")
    paper_tables()
    q("CREATE TABLE IF NOT EXISTS signals(ts INTEGER, label TEXT, coin TEXT, side INTEGER, px REAL)")
    q("CREATE TABLE IF NOT EXISTS fills(address TEXT, tid INTEGER, ts INTEGER, coin TEXT, dir TEXT, side TEXT, px REAL, sz REAL, pnl REAL, fee REAL, start REAL, UNIQUE(address,tid))")
    have = [c["name"] for c in q("PRAGMA table_info(watch)")]
    for col, kind in (("synced", "INTEGER DEFAULT 0"), ("info", "TEXT"), ("src", "TEXT"), ("score", "REAL"), ("paper", "INTEGER DEFAULT 1")):
        if col not in have:
            q(f"ALTER TABLE watch ADD COLUMN {col} {kind}")
    threading.Thread(target=track, daemon=True).start()
    threading.Thread(target=collect, daemon=True).start()
    threading.Thread(target=paper_loop, daemon=True).start()
    threading.Thread(target=autoscan, daemon=True).start()
    print("Kholo: http://127.0.0.1:7000")
    app.run(host="127.0.0.1", port=7000, threaded=True)
