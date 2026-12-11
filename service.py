"""Background service: asli whalehunter.py ko bina badle chalata hai, aur naye alerts par Android notification deta hai."""
import os, runpy, sqlite3, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(os.environ.get("ANDROID_PRIVATE", HERE))  # whalehunter.db yahin banega


def notifier():
    from jnius import autoclass
    svc = autoclass("org.kivy.android.PythonService").mService
    nm = svc.getSystemService(autoclass("android.content.Context").NOTIFICATION_SERVICE)
    Channel = autoclass("android.app.NotificationChannel")
    nm.createNotificationChannel(Channel("wh", "WhaleHunter alerts",
                                         autoclass("android.app.NotificationManager").IMPORTANCE_HIGH))
    Builder = autoclass("android.app.Notification$Builder")
    last = None
    while True:
        try:
            con = sqlite3.connect("whalehunter.db")
            if last is None:
                last = con.execute("SELECT COALESCE(MAX(rowid),0) FROM alerts").fetchone()[0]
            rows = con.execute("SELECT rowid, text FROM alerts WHERE rowid>? ORDER BY rowid", (last,)).fetchall()
            con.close()
            for rid, text in rows:
                last = rid
                n = (Builder(svc, "wh").setContentTitle("WhaleHunter").setContentText(text)
                     .setSmallIcon(svc.getApplicationInfo().icon).setAutoCancel(True).build())
                nm.notify(rid % 100000, n)
        except Exception as e:
            print("notifier:", e)
        time.sleep(8)


threading.Thread(target=notifier, daemon=True).start()
runpy.run_path(os.path.join(HERE, "whalehunter.py"), run_name="__main__")
