import os
import threading
import webbrowser

from kivy.app import App
from kivy.clock import Clock
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.label import Label
from kivy.uix.button import Button
from kivy.utils import platform

from whalehunter import WhaleHunterEngine, create_dashboard


class WhaleHunterApp(App):

    def build(self):
        self.title = "WhaleHunter"

        self.engine = WhaleHunterEngine(
            os.path.join(self.user_data_dir, "whalehunter.db")
        )

        self.engine.initialize()

        self.dashboard_url = "http://127.0.0.1:7000"

        layout = BoxLayout(
            orientation="vertical",
            padding=20,
            spacing=15
        )

        heading = Label(
            text="WHALEHUNTER",
            font_size="28sp",
            bold=True,
            size_hint=(1, 0.2)
        )

        self.status = Label(
            text="Starting WhaleHunter...",
            font_size="16sp"
        )

        dashboard_button = Button(
            text="OPEN DASHBOARD",
            size_hint=(1, 0.2)
        )
        dashboard_button.bind(on_press=self.open_dashboard)

        refresh_button = Button(
            text="REFRESH STATUS",
            size_hint=(1, 0.2)
        )
        refresh_button.bind(on_press=self.refresh_status)

        layout.add_widget(heading)
        layout.add_widget(self.status)
        layout.add_widget(dashboard_button)
        layout.add_widget(refresh_button)

        threading.Thread(
            target=self.start_server,
            daemon=True
        ).start()

        return layout

    def start_server(self):
        app = create_dashboard(self.engine)
        app.run(
            host="127.0.0.1",
            port=7000,
            debug=False,
            use_reloader=False
        )

    def open_dashboard(self, instance):
        if platform == "android":
            from jnius import autoclass
            PythonActivity = autoclass(
                "org.kivy.android.PythonActivity"
            )
            Intent = autoclass("android.content.Intent")
            Uri = autoclass("android.net.Uri")

            intent = Intent(
                Intent.ACTION_VIEW,
                Uri.parse(self.dashboard_url)
            )
            PythonActivity.mActivity.startActivity(intent)
        else:
            webbrowser.open(self.dashboard_url)

    def refresh_status(self, instance):
        self.status.text = "WhaleHunter Engine is running"

    def on_start(self):
        self.status.text = "WhaleHunter started successfully"


if __name__ == "__main__":
    WhaleHunterApp().run()
