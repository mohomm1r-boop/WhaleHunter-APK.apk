"""APK ka dikhne wala hissa: service chalata hai aur whalehunter ka page WebView me kholta hai."""
import threading, time, urllib.request
from kivy.app import App
from kivy.uix.label import Label
from jnius import autoclass
from android.runnable import run_on_ui_thread
from android.permissions import request_permissions

URL = "http://127.0.0.1:7000"
Activity = autoclass("org.kivy.android.PythonActivity").mActivity


@run_on_ui_thread
def show_page():
    WebView = autoclass("android.webkit.WebView")
    web = WebView(Activity)
    s = web.getSettings()
    s.setJavaScriptEnabled(True)
    s.setDomStorageEnabled(True)
    web.setWebViewClient(autoclass("android.webkit.WebViewClient")())
    web.setWebChromeClient(autoclass("android.webkit.WebChromeClient")())  # confirm()/prompt() ke liye
    Activity.setContentView(web)
    web.loadUrl(URL)


def boot():
    autoclass("org.whale.whalehunter.ServiceWhale").start(Activity, "")
    for _ in range(90):
        try:
            urllib.request.urlopen(URL, timeout=2)
            break
        except Exception:
            time.sleep(1)
    show_page()


class WhaleApp(App):
    def build(self):
        request_permissions(["android.permission.POST_NOTIFICATIONS"])
        threading.Thread(target=boot, daemon=True).start()
        return Label(text="WhaleHunter shuru ho raha hai...")


WhaleApp().run()
