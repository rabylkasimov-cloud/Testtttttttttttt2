"""Логика без сети: разбор прогноза, шансы отмены, распознавание постов iKomek."""
import math
import re
from datetime import date, timedelta
from html import unescape
from html.parser import HTMLParser

# (порог °C при ветре 5+ м/с, порог °C при более слабом ветре)
SCALES = {
    "astana": {"0-4": (-25, -25), "0-9": (-25, -30), "0-11": (-30, -35)},  # шкала управления образования
    "rk": {"0-9": (-29, -30), "0-11": (-30, -33)},      # обновлённые сводки по РК
}
STRONG_WIND = 5
# Метель отменяет занятия всем классам при ветре от 10 м/с и плохой видимости.
# Видимость Казгидромет не прогнозирует, поэтому вес каждого вида метели — допущение.
BLIZZARD_WIND = 10
BLIZZARD = [(r"сильн\w* (?:\w+ )?метел|буран|ухудшени\w* видимости", 0.7),
            (r"(?<!низовая )(?<!низовой )(?<!низовую )метел", 0.3),
            (r"низов\w+ метел", 0.05)]

# Каникулы: приказ Минпросвещения РК от 29.07.2026 № 213-НҚ.
# Летние — от конца учебного года (25 мая) до 1 сентября. Даты обновлять каждый год.
CALENDAR = [("autumn", "2026-10-26", "2026-11-01"), ("winter", "2026-12-28", "2027-01-10"),
            ("first", "2027-02-08", "2027-02-14"),  # только первоклассники
            ("spring", "2027-03-22", "2027-03-28"), ("summer", "2027-05-26", "2027-08-31")]
HOLIDAYS = [(a, b) for kind, a, b in CALENDAR if kind != "first"]  # каникулы всех классов


def is_holiday(d):
    return any(a <= d.isoformat() <= b for a, b in HOLIDAYS)


# ---------- прогноз Казгидромета ----------

def _text(fragment):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def parse_temp(s):
    """'-13-15 °C' -> (-15, -13); '-2+1' -> (-2, 1); '3-5' -> (3, 5)."""
    s = s.replace("−", "-").replace("–", "-").split("°")[0].split(",")[0]
    parts = re.findall(r"([+-]?)\s*(\d+)", s)[:2]
    if not parts:
        return None
    first_sign = -1 if parts[0][0] == "-" else 1
    values = [first_sign * int(parts[0][1])]
    if len(parts) == 2:
        sign, num = parts[1]
        # Во втором числе дефис служит и тире, и минусом: знак берём от первого.
        values.append(int(num) if sign == "+" else first_sign * int(num))
    return min(values), max(values)


def parse_wind(s):
    """'9-14, порывы 15 м/с' -> (9, 14); 'днем 7-12, ночью 2-7' -> (2, 7)."""
    s = s.lower().split("ночью")[-1]
    nums = [int(n) for n in re.findall(r"\d+", s.split(",")[0])[:2]]
    return (min(nums), max(nums)) if nums else None


def parse_forecast(page):
    """HTML страницы in_city или in_city_7_days -> {дата ISO: {...}} по ночному блоку."""
    if "Город: Астана" not in _text(page):
        raise ValueError("на странице Казгидромета нет прогноза для Астаны")
    days = {}
    for block in re.split(r'<div class="forecastPage-day">', page)[1:]:
        d = re.search(r'forecastPage-day__date">\s*(\d\d)\.(\d\d)\.(\d{4})', block)
        night = re.search(r"Ночью:(.*?)(?:День:(.*)|$)", block, re.S)
        if not d or not night:
            continue
        body = night.group(1)
        temp = re.search(r"<span>([^<]*°[^<]*)</span>", body)
        wind = re.search(r"Скорость ветра\s*:(.*?)м/с", body, re.S)
        temp = parse_temp(unescape(temp.group(1))) if temp else None
        wind = parse_wind(_text(wind.group(1))) if wind else None
        if not temp or not wind:
            continue
        stats = r'forecastPage-day__stats">\s*<span>(.*?)</span>'
        desc = re.search(stats, body, re.S)
        daytime = re.search(stats, night.group(2) or "", re.S)
        daytime = _text(daytime.group(1)) if daytime else ""
        iso = date(int(d.group(3)), int(d.group(2)), int(d.group(1))).isoformat()
        days[iso] = {"temp": temp, "wind": wind, "desc": _text(desc.group(1)) if desc else "",
                     "morning": daytime if "утр" in daytime.lower() else ""}
    if not days:
        raise ValueError("не удалось разобрать прогноз Казгидромета")
    return days


def parse_descriptions_kk(page):
    """Казахская версия тех же страниц -> {дата ISO: описание ночи}."""
    if "Қала: Астана" not in _text(page):
        raise ValueError("на казахской странице Казгидромета нет Астаны")
    result = {}
    for block in re.split(r'<div class="forecastPage-day">', page)[1:]:
        d = re.search(r'forecastPage-day__date">\s*(\d\d)\.(\d\d)\.(\d{4})', block)
        desc = re.search(r'Түнде:.*?forecastPage-day__stats">\s*<span>(.*?)</span>', block, re.S)
        if d and desc:
            result[f"{d.group(3)}-{d.group(2)}-{d.group(1)}"] = _text(desc.group(1))
    return result


# ---------- шансы отмены ----------

def blizzard_chance(text, wind):
    """Вероятность (0..1) отмены из-за метели по описанию погоды и ветру."""
    weight = next((w for rx, w in BLIZZARD if re.search(rx, text, re.I)), 0)
    speeds = range(wind[0], wind[1] + 1)
    return weight * (sum(v >= BLIZZARD_WIND for v in speeds) / len(speeds))


def chance(temp, wind, lead_days, thresholds, blizzard=0.0):
    """Вероятность (0..100), что утром выполнится критерий по морозу или по метели.

    Температура — нормальное распределение вокруг середины прогноза; погрешность
    растёт от 2 °C (сегодня) на 0,4 °C в день. Ветер — любое целое из диапазона.
    Величина погрешности — допущение этой модели, а не данные Казгидромета.
    """
    mean, sigma = sum(temp) / 2, 2 + 0.4 * lead_days
    below = lambda t: 0.5 * (1 + math.erf((t - mean) / (sigma * math.sqrt(2))))
    speeds = range(wind[0], wind[1] + 1)
    strong = sum(v >= STRONG_WIND for v in speeds) / len(speeds)
    cold = strong * below(thresholds[0]) + (1 - strong) * below(thresholds[1])
    return round(100 * (1 - (1 - cold) * (1 - blizzard)))


MORNING_ENDS = 8  # час, после которого сегодняшнее утро уже не нужно


def build_week(forecast, today, hour=MORNING_ENDS):
    """Шесть следующих дней, а до 8:00 — ещё и сегодняшний."""
    week = []
    for lead in range(0 if hour < MORNING_ENDS else 1, 7):
        d = today + timedelta(days=lead)
        f = (forecast or {}).get(d.isoformat())
        row = {"date": d.isoformat(), "weekend": d.weekday() >= 5, "holiday": is_holiday(d),
               "forecast": f, "chances": None}
        if f and not (row["holiday"] or row["weekend"]):
            snow = blizzard_chance(f["desc"] + ". " + f.get("morning", ""), f["wind"])
            row["chances"] = {
                scale: {g: chance(f["temp"], f["wind"], lead, th, snow) for g, th in groups.items()}
                for scale, groups in SCALES.items()
            }
        week.append(row)
    return week


# ---------- посты iKomek ----------

class _Images(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "img" and a.get("src") and a.get("alt"):
            self.items.append({"src": a["src"], "caption": a["alt"].strip()})


def parse_posts(dom):
    p = _Images()
    p.feed(dom)
    posts = [i for i in p.items if "/t51.82787-19/" not in i["src"]
             and not i["caption"].startswith(("Фото профиля", "ikomek109's profile"))]
    if not posts:
        raise ValueError("Instagram не показал посты iKomek")
    return posts


_SCHOOL = re.compile(r"школ|класс|колледж|мектеп|сынып", re.I)
_LESSONS = re.compile(r"занят|уроки|сабақ|обучени|оқу", re.I)
_CANCEL = re.compile(r"(?<!не )отмен(?:ен|ён|я[ею]т|или)|(?<!не )отменить|дистанцион|онлайн-формат"
                     r"|сабақ\w*\s+(?:\w+\s+)?(?:болмайды|тоқтатыл)|қашықтан", re.I)
_HELD = re.compile(r"не отмен|(?:штатном|обычном) режиме|сабақ\w*\s+(?:\w+\s+)?(?:болады|өтеді)", re.I)


def classify(caption):
    """'cancel' | 'held' | None"""
    if not (_SCHOOL.search(caption) and _LESSONS.search(caption)):
        return None
    if _CANCEL.search(caption):
        return "cancel"
    return "held" if _HELD.search(caption) else None


_MONTHS = ["январ|қаңтар", "феврал|ақпан", "март|наурыз", "апрел|сәуір", "ма[йя]|мамыр",
           "июн|маусым", "июл|шілде", "август|тамыз", "сентябр|қыркүйек", "октябр|қазан",
           "ноябр|қараша", "декабр|желтоқсан"]


def find_dates(text, today):
    """Даты из подписи; для «27–29 января» возвращаются все дни."""
    found = set()

    def add(day, month, year=None):
        years = [year] if year else [today.year - 1, today.year, today.year + 1]
        options = []
        for y in years:
            try:
                options.append(date(y, month, day))
            except ValueError:
                pass
        if options:
            found.add(min(options, key=lambda d: abs((d - today).days)))

    for i, names in enumerate(_MONTHS, 1):
        rx = rf"(?<!\d)(\d{{1,2}})(?:\s*(?:-|–|—|по|и|мен)\s*(\d{{1,2}}))?\s+(?:{names})"
        for m in re.finditer(rx, text, re.I):
            a, b = int(m.group(1)), int(m.group(2) or m.group(1))
            for day in range(a, b + 1) if a <= b else (a, b):
                add(day, i)
    for m in re.finditer(r"(?<![\d.])(\d{1,2})\.(\d{2})(?:\.(\d{4}))?(?![\d.]*\d)", text):
        if 1 <= int(m.group(2)) <= 12:
            add(int(m.group(1)), int(m.group(2)), int(m.group(3)) if m.group(3) else None)
    return sorted(found)


def official(posts, today):
    """Посты об отмене, которые относятся к сегодня или будущим дням."""
    result = []
    for p in posts:
        kind = classify(p["caption"])
        if not kind:
            continue
        dates = find_dates(p["caption"], today)
        if dates and dates[-1] < today:
            continue
        if not dates and (today - date.fromisoformat(p["first_seen"])).days > 1:
            continue
        result.append({"kind": kind, "caption": p["caption"], "image": p.get("image"),
                       "dates": [d.isoformat() for d in dates if d >= today]})
    return result
