import unittest
from datetime import date

import core

TODAY = date(2027, 1, 26)
A9, A11 = core.SCALES["astana"]["0-9"], core.SCALES["astana"]["0-11"]


def day(d, temp, wind):
    return (f'<div class="forecastPage-day"> <div class="forecastPage-day__date">{d}</div>'
            f'<div>Ночью:</div><span>{temp} °C</span> <div class="forecastPage-day__stats"><span> ясно </span></div>'
            f'<div>Скорость ветра:<br><span>{wind} м/с</span></div>'
            f'<div>День:</div><span>-1-3 °C</span></div>')


class Forecast(unittest.TestCase):
    def test_temperatures(self):
        for s, want in {"-13-15 °C": (-15, -13), "-2+1 °C": (-2, 1), "3-5 °C": (3, 5), "+3+5": (3, 5),
                        "-30 °C": (-30, -30), "0-2": (0, 2), "-8-13, на севере -18 °C": (-13, -8)}.items():
            self.assertEqual(core.parse_temp(s), want, s)

    def test_wind(self):
        for s, want in {"3-8": (3, 8), "9-14, порывы 15": (9, 14), "ночью 2-7, днем 7-12": (2, 7),
                        "днем 7-12, ночью 2-7": (2, 7), "5": (5, 5)}.items():
            self.assertEqual(core.parse_wind(s), want, s)

    def test_page(self):
        page = "<h2>Город: Астана</h2>" + day("26.01.2027", "-30-32", "9-14, порывы 15") + day("27.01.2027", "-5-7", "3-8")
        f = core.parse_forecast(page)
        self.assertEqual(f["2027-01-26"], {"temp": (-32, -30), "wind": (9, 14), "desc": "ясно", "morning": ""})
        self.assertEqual(len(f), 2)

    def test_bad_pages(self):
        for page in ("<h2>Город: Кокшетау</h2>" + day("26.01.2027", "-5-7", "3-8"), "<h2>Город: Астана</h2>", ""):
            with self.assertRaises(ValueError):
                core.parse_forecast(page)

    def test_missing_days(self):
        week = core.build_week({"2027-01-27": {"temp": (-7, -5), "wind": (3, 8), "desc": ""}}, TODAY)
        self.assertEqual([r["date"] for r in week], [f"2027-01-{d}" for d in range(27, 32)] + ["2027-02-01"])
        self.assertEqual([bool(r["forecast"]) for r in week], [True] + [False] * 5)
        self.assertIsNone(week[1]["chances"])


    def test_kazakh(self):
        page = "<h2>Қала: Астана</h2>" + day("26.01.2027", "-5-7", "3-8").replace("Ночью:", "Түнде:").replace("ясно", "ашық")
        self.assertEqual(core.parse_descriptions_kk(page), {"2027-01-26": "ашық"})
        with self.assertRaises(ValueError):
            core.parse_descriptions_kk("<h1>404</h1>")


    def test_today_until_eight(self):
        f = {TODAY.isoformat(): {"temp": (-25, -25), "wind": (5, 9), "desc": ""}}
        for hour, first, days in ((0, "2027-01-26", 7), (7, "2027-01-26", 7), (8, "2027-01-27", 6), (23, "2027-01-27", 6)):
            week = core.build_week(f, TODAY, hour)
            self.assertEqual((week[0]["date"], len(week)), (first, days), hour)
        self.assertEqual(core.build_week(f, TODAY, 6)[0]["chances"]["astana"]["0-9"], 50)


class Holidays(unittest.TestCase):
    def test_edges(self):
        for d, want in {"2026-12-27": False, "2026-12-28": True, "2027-01-10": True, "2027-01-11": False,
                        "2027-03-22": True, "2027-03-29": False, "2027-02-10": False,
                        "2027-05-25": False, "2027-05-26": True, "2027-09-01": False}.items():
            self.assertEqual(core.is_holiday(date.fromisoformat(d)), want, d)

    def test_calendar_lengths(self):
        days = {k: (date.fromisoformat(b) - date.fromisoformat(a)).days + 1 for k, a, b in core.CALENDAR}
        self.assertEqual(days, {"autumn": 7, "winter": 14, "first": 7, "spring": 7, "summer": 98})

    def test_no_chances(self):
        f = {"temp": (-40, -38), "wind": (5, 9), "desc": ""}
        days = {f"2026-12-{d}": f for d in range(24, 30)}
        week = core.build_week(days, date(2026, 12, 23))  # чт, пт, сб, вс, каникулы
        self.assertEqual([bool(r["chances"]) for r in week], [True, True, False, False, False, False])
        self.assertEqual([r["weekend"] for r in week], [False, False, True, True, False, False])
        self.assertEqual([r["holiday"] for r in week], [False] * 4 + [True] * 2)


class Chance(unittest.TestCase):
    def test_extremes(self):
        self.assertEqual(core.chance((-10, -8), (9, 14), 0, A9), 0)
        self.assertEqual(core.chance((-42, -40), (2, 4), 0, A11), 99 + 1)

    def test_on_threshold_is_half(self):
        self.assertEqual(core.chance((-25, -25), (5, 9), 0, A9), 50)
        self.assertEqual(core.chance((-30, -30), (2, 4), 0, A9), 50)
        self.assertEqual(core.chance((-30, -30), (5, 9), 0, A11), 50)
        self.assertEqual(core.chance((-35, -35), (2, 4), 0, A11), 50)

    def test_blizzard(self):
        b = core.blizzard_chance
        self.assertEqual(b("ясно, гололед", (10, 15)), 0)
        self.assertEqual(b("снег, метель", (3, 8)), 0)
        self.assertAlmostEqual(b("снег, низовая метель", (10, 15)), 0.05)
        self.assertEqual(b("снег, метель", (10, 15)), 0.3)
        self.assertEqual(b("сильная метель", (10, 15)), 0.7)
        self.assertEqual(core.chance((-10, -8), (10, 15), 0, A11, 0.3), 30)
        self.assertEqual(core.chance((-30, -30), (5, 9), 0, A11, 0.3), 65)

    def test_youngest(self):
        th = core.SCALES["astana"]["0-4"]
        self.assertEqual(core.chance((-25, -25), (2, 4), 0, th), 50)
        for t in range(-45, 0):
            self.assertGreaterEqual(core.chance((t, t), (3, 8), 2, th), core.chance((t, t), (3, 8), 2, A9))

    def test_order(self):
        for t in range(-45, 0):
            a, b = core.chance((t, t), (3, 8), 2, A9), core.chance((t, t), (3, 8), 2, A11)
            self.assertGreaterEqual(a, b)
            self.assertGreaterEqual(core.chance((t, t), (6, 9), 2, A9), core.chance((t, t), (2, 4), 2, A9))


class Posts(unittest.TestCase):
    def test_classify(self):
        cancel = ["27 января отменены занятия для 0-9 классов", "Занятия в школах отменяются",
                  "0-11 классы переходят на дистанционное обучение",
                  "27 қаңтарда 0-9 сынып оқушыларына сабақ болмайды"]
        other = ["Будьте в курсе отмены занятий в школах первыми! Скачайте приложение",
                 "Мектепте сабақ болмайтыны жөнінде бірінші болып біліңіз",
                 "В связи с отменой остановки «Школа Binom» изменён маршрут",
                 "Отменен остановочный пункт у школы № 5", "График работы автобусов 31 декабря"]
        for c in cancel:
            self.assertEqual(core.classify(c), "cancel", c)
        for c in other:
            self.assertIsNone(core.classify(c), c)
        self.assertEqual(core.classify("Занятия в школах не отменяются"), "held")
        self.assertEqual(core.classify("Занятия в школах пройдут в обычном режиме"), "held")

    def test_dates(self):
        d = lambda *n: [date(2027, 1, x) for x in n]
        self.assertEqual(core.find_dates("27 января", TODAY), d(27))
        self.assertEqual(core.find_dates("с 27 по 29 января", TODAY), d(27, 28, 29))
        self.assertEqual(core.find_dates("28 қаңтарда", TODAY), d(28))
        self.assertEqual(core.find_dates("27.01.2027", TODAY), d(27))
        self.assertEqual(core.find_dates("температура -30, ветер 5 м/с", TODAY), [])
        self.assertEqual(core.find_dates("2 января", date(2026, 12, 31)), [date(2027, 1, 2)])

    def test_official_filters_old(self):
        post = lambda text, seen="2027-01-26": {"caption": text, "first_seen": seen}
        text = "{} отменены занятия для 0-9 классов"
        got = core.official([post(text.format("25 января")), post(text.format("27 января")),
                             post(text.format("")), post(text.format(""), "2027-01-20")], TODAY)
        self.assertEqual([p["dates"] for p in got], [["2027-01-27"], []])

    def test_parse(self):
        dom = ('<img alt="Фото профиля ikomek109" src="https://a/t51.82787-19/1.jpg">'
               '<img alt="Текст &quot;да&quot;" src="https://a/t51.82787-15/2.jpg?x=1&amp;y=2">')
        self.assertEqual(core.parse_posts(dom), [{"src": "https://a/t51.82787-15/2.jpg?x=1&y=2", "caption": 'Текст "да"'}])
        with self.assertRaises(ValueError):
            core.parse_posts("<html>Войти</html>")


if __name__ == "__main__":
    unittest.main()
