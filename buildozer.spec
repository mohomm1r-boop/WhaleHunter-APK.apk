[app]

title = WhaleHunter

package.name = whalehunter
package.domain = org.whalehunter

source.dir = .

source.include_exts = py,png,jpg,jpeg,kv,atlas,html,css,js,sql,json

version = 1.0.0

requirements = python3,kivy,flask

orientation = portrait
fullscreen = 0

android.permissions = INTERNET,WAKE_LOCK,VIBRATE

android.api = 35
android.minapi = 24
android.ndk = 28c
android.ndk_api = 24

android.archs = arm64-v8a

android.allow_backup = True
android.accept_sdk_license = True
android.wakelock = True

p4a.bootstrap = sdl2

source.exclude_dirs = .git,.github,.buildozer,bin,__pycache__,.venv,venv

icon.filename = assets/icon.png


[buildozer]

log_level = 2
warn_on_root = 1
