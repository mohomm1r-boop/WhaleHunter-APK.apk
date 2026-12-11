[app]
title = WhaleHunter
package.name = whalehunter
package.domain = org.whale
source.dir = .
source.include_exts = py
source.exclude_dirs = .github,bin,.buildozer
version = 1.0
# python3 aur hostpython3 ek hi version par pin: "3.12 != 3.14" wali error yahin se aati thi
requirements = python3==3.11.5,hostpython3==3.11.5,kivy==2.3.0,flask,werkzeug,jinja2,markupsafe,itsdangerous,click,blinker,sqlite3,pyjnius,android
orientation = portrait
services = whale:service.py:foreground
android.permissions = INTERNET,FOREGROUND_SERVICE,WAKE_LOCK,POST_NOTIFICATIONS
android.api = 33
android.minapi = 26
android.archs = arm64-v8a
android.accept_sdk_license = True
p4a.branch = v2024.01.21

[buildozer]
log_level = 2
warn_on_root = 1
