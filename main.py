import sys, traceback
def _log_crash(exc_type, exc_value, exc_tb):
    text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    for path in (
        "/storage/emulated/0/Download/jobagent_crash.txt",
        "/sdcard/Download/jobagent_crash.txt",
        "jobagent_crash.txt",
    ):
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            break
        except Exception:
            pass
sys.excepthook = _log_crash

import asyncio
import json
import os
import re
import threading
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup
from kivy.app import App
from kivy.clock import Clock
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.checkbox import CheckBox
from kivy.uix.label import Label
from kivy.uix.popup import Popup
from kivy.uix.scrollview import ScrollView
from kivy.uix.spinner import Spinner
from kivy.uix.textinput import TextInput
from pypdf import PdfReader
from telethon import TelegramClient, functions, types
from telethon.errors import SessionPasswordNeededError

CFG_FILE = "android_apk_config.json"
OUT_FILE = "found_jobs.txt"
GEMINI_MODEL = "gemini-3.5-flash-lite"


def read_cv(path):
    path = (path or "").strip().strip('"')
    if not path or not os.path.exists(path):
        return ""
    low = path.lower()
    try:
        if low.endswith(".pdf"):
            return "\n".join((p.extract_text() or "") for p in PdfReader(path).pages).strip()
        if low.endswith(".docx"):
            with zipfile.ZipFile(path) as zf:
                xml_data = zf.read("word/document.xml")
            root = ET.fromstring(xml_data)
            texts = [el.text for el in root.iter() if el.tag.endswith("}t") and el.text]
            return " ".join(texts).strip()
        if low.endswith(".txt"):
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                return f.read().strip()
    except Exception:
        return ""
    return ""


def has_direct_contact(text):
    if not text:
        return False
    if re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text):
        return True
    if re.search(r"@[A-Za-z0-9_]{4,}", text):
        return True
    if re.search(r"\+?\d[\d\s()\-]{6,}\d", text):
        return True
    return False


def gemini_generate(api_key, prompt):
    host = "generativelanguage" + ".googleapis.com"
    url = f"https://{host}/v1beta/models/{GEMINI_MODEL}:generateContent"
    clean_key = "".join(ch for ch in (api_key or "") if 33 <= ord(ch) <= 126)
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": clean_key,
    }
    payload = {"contents": [{"parts": [{"text": prompt}]}]}
    resp = requests.post(url, headers=headers, json=payload, timeout=30)
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status_code} len={len(clean_key)}: {resp.text[:300]}")
    data = resp.json()
    return data["candidates"][0]["content"]["parts"][0]["text"]




def ddg_search_week(query, max_results=6):
    host = "www." + "bing" + ".com"
    url = f"https://{host}/search?q={quote_plus(query)}&format=rss"
    headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 14)"}
    resp = requests.get(url, headers=headers, timeout=15)
    root = ET.fromstring(resp.text)
    links = []
    for item in root.findall("./channel/item")[:max_results]:
        link = item.findtext("link") or ""
        if link.startswith("http"):
            links.append(link)
    return links



def get_web_text(url):
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        s = BeautifulSoup(r.text, "html.parser")
        for t in s(["script", "style", "nav", "footer"]):
            t.extract()
        return s.get_text(separator=" ", strip=True)[:5500]
    except Exception:
        return ""


class JobAgentRoot(BoxLayout):
    def __init__(self, **kwargs):
        super().__init__(orientation="vertical", padding=10, spacing=6, **kwargs)
        self.running = False
        self.seen = set()

        scroll = ScrollView(size_hint=(1, 1))
        form = BoxLayout(orientation="vertical", spacing=6, size_hint_y=None)
        form.bind(minimum_height=form.setter("height"))

        def add_field(label_text, default="", multiline=False, height=44):
            lbl = Label(text=label_text, size_hint_y=None, height=26, halign="left")
            lbl.bind(size=lbl.setter("text_size"))
            ti = TextInput(text=default, multiline=multiline, size_hint_y=None, height=height)
            form.add_widget(lbl)
            form.add_widget(ti)
            return ti

        self.api_id = add_field("TG API ID:")
        self.api_hash = add_field("TG API Hash:")
        self.gem_key = add_field("Gemini API Key:")
        self.cv_path = add_field("Путь к резюме (.pdf / .docx / .txt):")
        self.cities = add_field("Города / регион:", "Dubai, Abu Dhabi, Doha")
        self.criteria = add_field("Критерии и роли:", multiline=True, height=96)

        row_freq = BoxLayout(size_hint_y=None, height=44, spacing=8)
        row_freq.add_widget(Label(text="Поисков в день:"))
        self.freq = Spinner(text="2", values=("1", "2", "3"))
        row_freq.add_widget(self.freq)
        form.add_widget(row_freq)

        self.target = add_field("Куда слать в ТГ ('me' или @канал):", "me")

        row_file = BoxLayout(size_hint_y=None, height=36, spacing=8)
        self.save_file = CheckBox(active=True, size_hint_x=None, width=40)
        row_file.add_widget(self.save_file)
        row_file.add_widget(Label(text="Сохранять в found_jobs.txt", halign="left"))
        form.add_widget(row_file)

        btns = BoxLayout(size_hint_y=None, height=48, spacing=8)
        self.btn_start = Button(text="Запустить", background_color=(0.18, 0.49, 0.2, 1))
        self.btn_stop = Button(text="Стоп", background_color=(0.78, 0.16, 0.16, 1), disabled=True)
        self.btn_start.bind(on_press=self.start_job)
        self.btn_stop.bind(on_press=self.stop_job)
        btns.add_widget(self.btn_start)
        btns.add_widget(self.btn_stop)
        form.add_widget(btns)

        self.log_box = TextInput(text="", readonly=True, multiline=True, size_hint_y=None, height=220)
        form.add_widget(self.log_box)

        scroll.add_widget(form)
        self.add_widget(scroll)
        self.load_cfg()

    def data_dir(self):
        app = App.get_running_app()
        return app.user_data_dir if app else "."

    def cfg_path(self):
        return os.path.join(self.data_dir(), CFG_FILE)

    def out_path(self):
        return os.path.join(self.data_dir(), OUT_FILE)

    def log(self, msg):
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}\n"
        Clock.schedule_once(lambda *_: setattr(self.log_box, "text", self.log_box.text + line))

    def ask_user_input(self, title, is_password=False):
        event = threading.Event()
        holder = {"val": ""}

        def open_popup(*_):
            box = BoxLayout(orientation="vertical", padding=10, spacing=8)
            ti = TextInput(multiline=False, password=is_password)
            ok = Button(text="OK", size_hint_y=None, height=44)
            popup = Popup(title=title, content=box, size_hint=(0.9, 0.32), auto_dismiss=False)

            def submit(*_):
                holder["val"] = ti.text.strip()
                popup.dismiss()
                event.set()

            ok.bind(on_press=submit)
            box.add_widget(ti)
            box.add_widget(ok)
            popup.open()

        Clock.schedule_once(open_popup)
        event.wait()
        return holder["val"]

    def load_cfg(self):
        p = self.cfg_path()
        if not os.path.exists(p):
            return
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            self.api_id.text = d.get("id", "")
            self.api_hash.text = d.get("h", "")
            self.gem_key.text = d.get("g", "")
            self.cv_path.text = d.get("cv", "")
            self.cities.text = d.get("cities", "Dubai, Abu Dhabi, Doha")
            self.criteria.text = d.get("criteria", "")
            self.freq.text = d.get("freq", "2")
            self.target.text = d.get("target", "me")
            self.save_file.active = bool(d.get("save_file", True))
        except Exception:
            pass

    def start_job(self, *_):
        cfg = {
            "id": self.api_id.text.strip(),
            "h": self.api_hash.text.strip(),
            "g": self.gem_key.text.strip(),
            "cv": self.cv_path.text.strip(),
            "cities": self.cities.text.strip(),
            "criteria": self.criteria.text.strip(),
            "freq": self.freq.text.strip(),
            "target": self.target.text.strip() or "me",
            "save_file": self.save_file.active,
        }
        if not cfg["id"] or not cfg["h"] or not cfg["g"]:
            self.log("Заполните TG API ID, TG API Hash и Gemini API Key.")
            return
        with open(self.cfg_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        self.running = True
        self.btn_start.disabled = True
        self.btn_stop.disabled = False
        threading.Thread(target=lambda: asyncio.run(self.worker(cfg)), daemon=True).start()

    def stop_job(self, *_):
        self.running = False
        self.btn_start.disabled = False
        self.btn_stop.disabled = True
        self.log("Остановка...")

    async def worker(self, cfg):
        cv = read_cv(cfg["cv"])
        sess_path = os.path.join(self.data_dir(), "apk_tg_session")
        tg = TelegramClient(
            sess_path,
            int(cfg["id"]),
            cfg["h"],
            device_model="Android",
            system_version="Android 14",
            app_version="1.0",
        )
        await tg.connect()
        if not await tg.is_user_authorized():
            phone = self.ask_user_input("Телефон Telegram (+...)")
            await tg.send_code_request(phone)
            code = self.ask_user_input("Код подтверждения из Telegram")
            try:
                await tg.sign_in(phone, code)
            except SessionPasswordNeededError:
                pwd = self.ask_user_input("Облачный пароль 2FA", is_password=True)
                await tg.sign_in(password=pwd)
        self.log("Подключено к Telegram.")

        hrs = 24.0 / int(cfg["freq"])
        while self.running:
            self.log("Генерация поисковых запросов...")
            try:
                q_prompt = (
                    f"Города: {cfg['cities']}. Роли: {cfg['criteria']}. "
                    f"Игнорируй города из резюме, бери ТОЛЬКО города из поля Города. "
                    f"Пиши запросы из 2-3 слов: конкретная профессия из поля Роли и город "
                    f"(например: сметчик минск, инженер пто гомель). "
                    f"НЕ пиши общие слова вакансия или jobs. "
                    f"Верни ТОЛЬКО JSON: "
                    f'{{"tg": ["запрос1", "запрос2", "запрос3"], "web": ["запрос1", "запрос2", "запрос3"]}}'
                )

                raw = gemini_generate(cfg["g"], q_prompt)
                raw = raw.replace("```json", "").replace("```", "").strip()
                qs = json.loads(raw)
            except Exception as e:
                self.log(f"Ошибка ИИ при генерации запросов: {e}")
                c1 = cfg["cities"].split(",")[0].strip() or "Dubai"
                qs = {"tg": [f"вакансия {c1}", f"jobs {c1}"], "web": [f"вакансия {c1}", f"jobs {c1}"]}

            found = 0
            for q in qs.get("tg", []):
                if not self.running:
                    break
                self.log(f"ТГ поиск: {q}")
                try:
                    res = await tg(
                        functions.messages.SearchGlobalRequest(
                            q=q,
                            filter=types.InputMessagesFilterEmpty(),
                            min_date=None,
                            max_date=None,
                            offset_rate=0,
                            offset_peer=types.InputPeerEmpty(),
                            offset_id=0,
                            limit=15,
                        )
                    )
                    chats = {c.id: c for c in res.chats}
                    self.log(f"ТГ получено: {len(res.messages)}")

                    for m in res.messages:
                        txt = getattr(m, "message", "") or ""
                        uid = "tg_" + re.sub(r"\s+", "", txt.lower())[:200]

                        if len(txt) < 60 or uid in self.seen or not has_direct_contact(txt):
                            continue
                        self.seen.add(uid)
                        ans = self.evaluate(cfg, txt, cv)
                        if ans and "SKIP" not in ans:
                            found += 1
                            ch = chats.get(getattr(m.peer_id, "channel_id", None))
                            un = getattr(ch, "username", None)
                            ref = f"https://t.me/{un}/{m.id}" if un else f"чат (пост {m.id})"
                            await self.deliver(tg, cfg, f"TG: {ref}\n{ans}\n{'-' * 30}\n")
                except Exception as e:
                    self.log(f"Ошибка ТГ: {e}")

            for wq in qs.get("web", []):
                if not self.running:
                    break
                self.log(f"Веб поиск: {wq}")
                try:
                    urls = ddg_search_week(wq, max_results=5)
                    self.log(f"Веб ссылок: {len(urls)}")
                    for url in urls:

                        if not self.running:
                            break
                        if url in self.seen:
                            continue
                        self.seen.add(url)
                        page = get_web_text(url)
                        if len(page) < 200 or not has_direct_contact(page):
                            continue
                        ans = self.evaluate(cfg, page, cv)
                        if ans and "SKIP" not in ans:
                            found += 1
                            await self.deliver(tg, cfg, f"САЙТ: {url}\n{ans}\n{'-' * 30}\n")
                except Exception as e:
                    self.log(f"Ошибка веб: {e}")

            self.log(f"Цикл завершен. Найдено: {found}. Пауза {hrs:.1f} ч.")
            for _ in range(int(hrs * 3600)):
                if not self.running:
                    break
                await asyncio.sleep(1)
        await tg.disconnect()

    def evaluate(self, cfg, text, cv):
        prompt = (
            f"Города: {cfg['cities']}. Критерии: {cfg['criteria']}. Резюме: {cv[:3000]}. "
            f"Если это общий каталог/подборка без конкретной вакансии ИЛИ в тексте нет ни телефона, "
            f"ни email, ни @юзернейма — напиши только SKIP. "
            f"Иначе выпиши должность, город, прямой контакт и короткий отклик.\nТекст:\n{text[:4500]}"
        )
        try:
            return gemini_generate(cfg["g"], prompt)
        except Exception as e:
            self.log(f"ИИ: {e}")
            return None

    async def deliver(self, tg, cfg, msg):
        if cfg["target"]:
            try:
                await tg.send_message(cfg["target"], msg)
            except Exception as e:
                self.log(f"Ошибка отправки ТГ: {e}")
        if cfg["save_file"]:
            with open(self.out_path(), "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M')}]\n{msg}\n")


class JobAgentApp(App):
    def build(self):
        try:
            return JobAgentRoot()
        except Exception:
            import traceback
            return TextInput(text=traceback.format_exc(), readonly=True)


if __name__ == "__main__":
    JobAgentApp().run()

