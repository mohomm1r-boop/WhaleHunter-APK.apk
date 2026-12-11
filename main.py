
import threading
import webbrowser

from kivy.app import App
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.label import Label
from kivy.uix.button import Button
from kivy.clock import Clock
from kivy.utils import platform

from whalehunter import WhaleHunterEngine, create_dashboard


class WhaleHunterApp(App):

    def build(self):
        self.title = "WhaleHunter"

        self.engine = WhaleHunterEngine(
            self.user_data_dir + "/whalehunter.db"
        )
        self.engine.initialize()

        self.server_started = False

        layout = BoxLayout(
            orientation="vertical",
            padding=25,
            spacing=18
        )

        self.status = Label(
            text="WHALEHUNTER\n\nStarting...",
            font_size="22sp",
            halign="center"
        )

        layout.add_widget(self.status)

        dashboard_button = Button(
            text="OPEN DASHBOARD",
            size_hint=(1, 0.22),
            font_size="18sp"
        )
        dashboard_button.bind(
            on_press=self.open_dashboard
        )
        layout.add_widget(dashboard_button)

        refresh_button = Button(
            text="REFRESH STATUS",
            size_hint=(1, 0.22),
            font_size="18sp"
        )
        refresh_button.bind(
            on_press=self.refresh_status
        )
        layout.add_widget(refresh_button)

        Clock.schedule_once(self.start_server, 1)

        return layout

    def start_server(self, dt):
        if self.server_started:
            return

        self.server_started = True

        def run_server():
            try:
                app = create_dashboard(self.engine)
                app.run(
                    host="127.0.0.1",
                    port=7000,
                    debug=False,
                    use_reloader=False
                )
            except Exception as error:
                print("Dashboard error:", error)

        threading.Thread(
            target=run_server,
            daemon=True
        ).start()

        self.refresh_status()

    def refresh_status(self, *args):
        try:
            data = self.engine.get_status()

            self.status.text = (
                "WHALEHUNTER\n\n"
                "Application: Running\n"
                "Database: Connected\n"
                f"Signals: {data['signals']}\n"
                "\nPaper trading dashboard"
            )
        except Exception as error:
            self.status.text = (
                "WHALEHUNTER\n\n"
                f"Status error: {error}"
            )

    def open_dashboard(self, *args):
        url = "http://127.0.0.1:7000"

        if platform == "android":
            try:
                from jnius import autoclass

                PythonActivity = autoclass(
                    "org.kivy.android.PythonActivity"
                )
                Intent = autoclass(
                    "android.content.Intent"
                )
                Uri = autoclass("android.net.Uri")

                intent = Intent(
                    Intent.ACTION_VIEW,
                    Uri.parse(url)
                )

                PythonActivity.mActivity.startActivity(
                    intent
                )

            except Exception as error:
                self.status.text = (
                    "Dashboard opening error:\n"
                    + str(error)
                )
        else:
            webbrowser.open(url)


if __name__ == "__main__":
    WhaleHunterApp().run()
