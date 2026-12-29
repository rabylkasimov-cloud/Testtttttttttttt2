"""Сайт «Прогноз отмены школы» для Астаны. Запуск: python server.py [--demo [--date 2026-12-28]] [--port 8109]"""
import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.request
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import core
import tutor

ROOT = Path(__file__).parent
DATA = ROOT / "data"
MEDIA = DATA / "media"
TZ = timezone(timedelta(hours=5))  # Астана
WEEK_URL = "https://www.kazhydromet.kz/ru/weather/in_city_7_days/20/347"
NEAR_URL = "https://www.kazhydromet.kz/ru/weather/in_city/20/347"  # ближайшие дни, подробнее
KK_URLS = [u.replace("/ru/", "/") for u in (WEEK_URL, NEAR_URL)]  # те же страницы на казахском
INSTAGRAM_URL = "https://www.instagram.com/ikomek109/embed/"
# Страница спрашивает этот сервер каждую секунду, а он источники — реже:
# на ежесекундные запросы Instagram и Казгидромет отвечают блокировкой.
FORECAST_EVERY, POSTS_EVERY, KAZAKH_EVERY = 15, 3 * 60, 5 * 60
RETRY_MAX = 5 * 60
ASK_MAX = 1_000_000  # байт в вопросе консультанту вместе с разговором
FORECAST_MAX_AGE = 12 * 3600  # старше — считаем, что актуальных данных нет
UA = {"User-Agent": "Mozilla/5.0"}

lock = threading.Lock()
state = {
    "forecast": {"value": None, "updated": 0, "failed": False},
    "posts": {"value": [], "updated": 0, "failed": False},
}


demo_date = None  # дата для демонстрации, например каникул


def now():
    t = datetime.now(TZ)
    return t.replace(year=demo_date.year, month=demo_date.month, day=demo_date.day) if demo_date else t


def download(url, limit=10_000_000):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25) as r:
        body = r.read(limit + 1)
        if len(body) > limit:
            raise ValueError("слишком большой ответ")
        return body


pages = {}  # адрес -> (когда получен, разобранные дни)


def load_page(url, parse):
    """Свежая копия страницы. При ошибке в pages остаётся прошлая."""
    pages[url] = (time.time(), parse(download(url).decode("utf-8", "replace")))


def merged(urls):
    """Дни из последних удачных копий; подробная страница важнее недельной."""
    days = {}
    for url in urls:
        got, value = pages.get(url, (0, {}))
        if time.time() - got < FORECAST_MAX_AGE:
            days.update(value)
    return days


def add_kazakh(days, previous):
    """Казахские описания: сразу при изменении русских и раз в KAZAKH_EVERY."""
    changed = {d: f["desc"] for d, f in days.items()} != {d: f["desc"] for d, f in (previous or {}).items()}
    for url in KK_URLS:
        if changed or time.time() - pages.get(url, (0,))[0] > KAZAKH_EVERY:
            try:
                load_page(url, core.parse_descriptions_kk)
            except Exception as e:
                pages.pop(url, None)  # лучше русское описание, чем устаревшее казахское
                print("Казгидромет, казахская версия:", e, flush=True)
    texts = merged(KK_URLS)
    return {d: {**f, "desc_kk": texts.get(d)} for d, f in days.items()}


def fetch_forecast():
    """Недельный прогноз, где ближайшие дни заменены более подробным."""
    error = None
    for url in (WEEK_URL, NEAR_URL):
        try:
            load_page(url, core.parse_forecast)
        except Exception as e:
            print("Казгидромет:", url, e, flush=True)
            error = e
    days = merged((WEEK_URL, NEAR_URL))
    if not days:
        raise error
    # Время сверки — по самой старой из двух страниц, чтобы не обещать лишнего.
    checked = min(pages[u][0] for u in (WEEK_URL, NEAR_URL) if u in pages)
    return add_kazakh(days, state["forecast"]["value"]), checked, error


def find_browser():
    for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        for tail in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
            p = Path(os.environ.get(base, ""), tail)
            if p.is_file():
                return str(p)
    raise RuntimeError("не найден Edge или Chrome")


def render(url):
    """HTML страницы после работы скриптов: без них Instagram посты не отдаёт."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        out = Path(tmp, "dom.html")
        with out.open("wb") as f:
            p = subprocess.Popen(
                [find_browser(), "--headless=new", "--disable-gpu", "--no-first-run", "--lang=ru",
                 f"--user-data-dir={tmp}\\profile", "--virtual-time-budget=15000",
                 "--timeout=20000", "--dump-dom", url],
                stdout=f, stderr=subprocess.DEVNULL)
            try:
                p.wait(timeout=45)
            except subprocess.TimeoutExpired:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
                raise
        return out.read_text("utf-8", "replace")


def save_image(url):
    """Ссылки Instagram протухают, поэтому картинку храним у себя."""
    u = urlparse(url)
    if u.scheme != "https" or not (u.hostname or "").endswith((".cdninstagram.com", ".fbcdn.net")):
        raise ValueError("чужой адрес картинки")
    name = hashlib.sha256(u.path.encode()).hexdigest()[:24] + ".jpg"
    MEDIA.mkdir(parents=True, exist_ok=True)
    if not (MEDIA / name).exists():
        (MEDIA / name).write_bytes(download(url))
    return "/media/" + name


def fetch_posts():
    """Новые посты об отмене добавляются к сохранённым: в embed видны только последние шесть."""
    store = DATA / "posts.json"
    known = json.loads(store.read_text("utf-8")) if store.exists() else {}
    for post in core.parse_posts(render(INSTAGRAM_URL)):
        key = urlparse(post["src"]).path
        if not core.classify(post["caption"]):
            continue
        entry = known.setdefault(key, {"first_seen": now().date().isoformat()})
        entry["caption"] = post["caption"]
        if not entry.get("image"):
            try:
                entry["image"] = save_image(post["src"])
            except Exception as e:
                print("картинка не скачалась:", e, flush=True)
    DATA.mkdir(exist_ok=True)
    store.write_text(json.dumps(known, ensure_ascii=False, indent=1), "utf-8")
    return list(known.values()), time.time(), None


def loop(name, fetch, every):
    pause = every
    while True:
        try:
            value, updated, error = fetch()
            with lock:
                state[name] = {"value": value, "updated": updated, "failed": bool(error)}
        except Exception as e:
            print(f"{name}: {type(e).__name__}: {e}", flush=True)
            error = e
            with lock:
                state[name]["failed"] = True
        # После ошибок пауза удваивается до RETRY_MAX, чтобы источник не заблокировал.
        pause = min(pause * 2, RETRY_MAX) if error else every
        time.sleep(pause)


def stamp(ts):
    return datetime.fromtimestamp(ts, TZ).isoformat(timespec="minutes") if ts else None


def payload(demo=False):
    current = now()
    today = current.date()
    with lock:
        f, p = dict(state["forecast"]), dict(state["posts"])
    fresh = f["value"] if time.time() - f["updated"] < FORECAST_MAX_AGE else None
    return {
        "demo": demo,
        "tutor": bool(tutor.read_key()),
        "now": current.isoformat(timespec="minutes"),
        "holiday": core.is_holiday(today),
        "calendar": core.CALENDAR,
        "week": core.build_week(fresh, today, current.hour),
        "forecast": {"updated": stamp(f["updated"]), "failed": f["failed"]},
        "official": core.official(p["value"], today),
        "posts": {"updated": stamp(p["updated"]), "failed": p["failed"]},
    }


def load_demo():
    """Выдуманные морозы и пост — чтобы увидеть, как выглядит отмена."""
    today = now().date()
    rows = [(-19, -17, 3, 8), (-32, -30, 3, 8), (-36, -34, 5, 10), (-29, -27, 9, 14), (-14, -12, 10, 15)]
    tomorrow = today + timedelta(days=1)
    state["forecast"].update(updated=time.time(), value={
        (today + timedelta(days=i + 1)).isoformat():
            {"temp": (a, b), "wind": (c, d), "desc": "вымышленные данные" + (", снег, метель" if c == 10 else ""),
             "desc_kk": "ойдан шығарылған деректер" + (", қар, бұрқасын" if c == 10 else "")}
        for i, (a, b, c, d) in enumerate(rows)})
    state["posts"].update(updated=time.time(), value=[{
        "first_seen": today.isoformat(), "image": "/demo.svg",
        "caption": f"ПРИМЕР, не настоящий пост.\n\n{tomorrow:%d.%m.%Y} отменены занятия "
                   "в первую смену для учащихся 0–9 классов."}])


DEMO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 400"><rect width="400" height="400"
fill="#26506b"/><g fill="#fff" font-family="sans-serif" text-anchor="middle"><text x="200" y="190"
font-size="34">ПРИМЕР</text><text x="200" y="230" font-size="18">здесь будет фото из поста</text></g></svg>"""


class Handler(BaseHTTPRequestHandler):
    demo = False

    def reply(self, body, kind, status=200):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            return self.reply((ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/data":
            return self.reply(json.dumps(payload(self.demo), ensure_ascii=False), "application/json; charset=utf-8")
        if path == "/demo.svg" and self.demo:
            return self.reply(DEMO_SVG, "image/svg+xml")
        if path.startswith("/media/"):
            f = MEDIA / Path(path).name
            if f.suffix == ".jpg" and f.is_file():
                return self.reply(f.read_bytes(), "image/jpeg")
        if path.startswith("/topics/"):
            f = ROOT / "topics" / Path(path).name
            if f.suffix == ".txt" and f.is_file():
                return self.reply(f.read_bytes(), "text/plain; charset=utf-8")
        self.reply("Не найдено", "text/plain; charset=utf-8", 404)

    def do_POST(self):
        """Вопрос ИИ-консультанту. Ответ уходит строками JSON по мере появления."""
        if urlparse(self.path).path != "/api/ask":
            return self.reply("Не найдено", "text/plain; charset=utf-8", 404)
        # Чужие сайты не могут отправить сюда JSON из браузера ученика и потратить деньги на счёте.
        if self.headers.get_content_type() != "application/json":
            return self.reply("Нужен JSON", "text/plain; charset=utf-8", 415)
        try:
            size = int(self.headers.get("Content-Length", ""))
            if not 0 < size <= ASK_MAX:
                raise ValueError("неверный размер")
            talk = tutor.messages(json.loads(self.rfile.read(size))["turns"])
        except (ValueError, KeyError, TypeError):
            return self.reply("Неверный вопрос", "text/plain; charset=utf-8", 400)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        with closing(tutor.answer(talk)) as parts:
            try:
                for part in parts:
                    self.wfile.write(json.dumps(part).encode() + b"\n")
            except ConnectionError:
                pass  # ученик нажал «Стоп» или закрыл страницу: closing обрывает и запрос к ИИ

    def log_message(self, *args):
        pass


def main():
    global demo_date
    a = argparse.ArgumentParser()
    a.add_argument("--demo", action="store_true")
    a.add_argument("--port", type=int, default=8109)
    a.add_argument("--date", type=date.fromisoformat, help="дата для --demo, например 2026-12-28")
    args = a.parse_args()
    if args.date and not args.demo:
        a.error("--date работает только вместе с --demo")
    if args.demo:
        demo_date = args.date or date(2027, 1, 17)  # впереди учебная неделя, чтобы были видны шансы
    Handler.demo = args.demo
    if args.demo:
        load_demo()
    else:
        for job in (("forecast", fetch_forecast, FORECAST_EVERY), ("posts", fetch_posts, POSTS_EVERY)):
            threading.Thread(target=loop, args=job, daemon=True).start()
    print(f"http://localhost:{args.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
