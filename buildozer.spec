[app]
title = JobAgent
package.name = jobagent
package.domain = org.jobagent
source.dir = .
source.include_exts = py,png,jpg,kv,atlas,json
version = 1.0
requirements = python3==3.11.9,kivy==2.3.1,requests,urllib3,certifi,charset-normalizer,idna,beautifulsoup4,soupsieve,pypdf,telethon,pyaes,rsa,pyasn1
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,READ_EXTERNAL_STORAGE,READ_MEDIA_DOCUMENTS
android.api = 34
android.minapi = 24
android.build_tools = 34.0.0
android.ndk = 25b
android.accept_sdk_license = True
android.skip_update = True

android.archs = arm64-v8a
android.allow_backup = True

[buildozer]
log_level = 2
warn_on_root = 1
