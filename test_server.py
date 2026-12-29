"""Обновление прогноза без сети: ответы Казгидромета подменяются."""
import re
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

import server
from test_core import day


def page(city, *days):
    return (f"<h2>{city}: Астана</h2>" + "".join(days)).encode()


class Refresh(unittest.TestCase):
    def setUp(self):
        server.pages.clear()
        server.state["forecast"] = {"value": None, "updated": 0, "failed": False}
        kk = page("Қала", day("26.01.2027", "-5-7", "3-8").replace("Ночью:", "Түнде:").replace("ясно", "ашық"))
        self.web = {server.WEEK_URL: page("Город", day("26.01.2027", "-5-7", "3-8"), day("27.01.2027", "-9-11", "3-8")),
                    server.NEAR_URL: page("Город", day("26.01.2027", "-20-22", "3-8")),
                    **{u: kk for u in server.KK_URLS}}

    def fetch(self):
        def answer(url):
            if self.web[url] is None:
                raise OSError("нет связи")
            return self.web[url]
        with mock.patch.object(server, "download", answer), mock.patch("builtins.print"):
            days, updated, error = server.fetch_forecast()
        server.state["forecast"]["value"] = days
        return days, error

    def test_new_data_is_used_at_once(self):
        self.assertEqual(self.fetch()[0]["2027-01-26"]["temp"], (-22, -20))
        self.web[server.NEAR_URL] = page("Город", day("26.01.2027", "-30-32", "3-8"))
        self.assertEqual(self.fetch()[0]["2027-01-26"]["temp"], (-32, -30))

    def test_failed_page_keeps_detailed_forecast(self):
        self.fetch()
        self.web[server.NEAR_URL] = None
        days, error = self.fetch()
        self.assertEqual(days["2027-01-26"]["temp"], (-22, -20))
        self.assertTrue(error)

    def test_no_stale_kazakh(self):
        self.assertEqual(self.fetch()[0]["2027-01-26"]["desc_kk"], "ашық")
        self.web[server.NEAR_URL] = self.web[server.NEAR_URL].replace("ясно".encode(), "снег".encode())
        self.web.update({u: None for u in server.KK_URLS})
        day26 = self.fetch()[0]["2027-01-26"]
        self.assertEqual((day26["desc"], day26["desc_kk"]), ("снег", None))

    def test_nothing_available(self):
        self.web = dict.fromkeys(self.web)
        with self.assertRaises(OSError):
            self.fetch()


class Topics(unittest.TestCase):
    """Тексты вкладки «Подготовка»: формат файлов и их выдача."""
    FILES = sorted((server.ROOT / "topics").glob("*.txt"))

    def test_format(self):
        def mark(row):  # какой это вид строки; у рисунка важно и имя
            return row.split(" ", 1)[0] if row.startswith("%") else row[:2] if row[:2] in ("> ", "@ ", "! ", "? ", "=") else ""
        pics = re.findall(r'<svg id="([\w-]+)"', (server.ROOT / "topics" / "pics.svg").read_text("utf-8"))
        self.assertEqual(len(pics), len(set(pics)))
        for f in self.FILES:
            blocks = re.split(r"\n(?=##? )", f.read_bytes().decode("utf-8").rstrip("\n"))
            self.assertTrue(blocks[0].startswith("# "), f.name)
            for block in blocks:
                head, *rows = block.split("\n")
                with self.subTest(file=f.name, block=head):
                    self.assertEqual(head.count(" | "), 1)
                    if head.startswith("# "):
                        self.assertRegex(head, r"^# ([1-9]|1[01])\.[0-4] ")
                        self.assertEqual(rows, [])
                        continue
                    self.assertEqual(rows.count("~"), 1)
                    ru, kk = rows[:rows.index("~")], rows[rows.index("~") + 1:]
                    self.assertTrue(ru and all(ru + kk))
                    self.assertEqual([mark(r) for r in ru], [mark(r) for r in kk])
                    self.assertLessEqual(ru.count("="), 1)
                    if "=" in ru:
                        for row in ru[:ru.index("=")] + kk[:kk.index("=")]:
                            self.assertEqual(row.count(" | "), row.startswith("? "), row)
                            self.assertLessEqual(row.count(" // "), row.startswith("> "), row)
                            if row.startswith("%"):
                                self.assertIn(row.split(" ", 1)[0][1:], pics)
                    self.assertEqual(block.count("[["), len(re.findall(r"\[\[[^\[\]\n]+?;;[^\[\]\n]+?\]\]", block)))
                    self.assertEqual(block.count("**") % 2, 0)
                    self.assertNotRegex(block, r"[\^_]\{[^{}]*(\{|\n)")
                    self.assertNotRegex(block, r"[A-Za-z][А-яЁёӘ-ӿ]|[А-яЁёӘ-ӿ][A-Za-z]")

    def test_subjects_match_files(self):
        page = (server.ROOT / "index.html").read_text("utf-8")
        listed = re.findall(r"^  \['(\w+)', (\d+), (\d+), ", page, re.M)
        self.assertEqual(sorted(name for name, *_ in listed), [f.stem for f in self.FILES])
        for name, first, last in listed:
            if name == "ent":
                continue
            grades = {int(g) for g in re.findall(r"^# (\d+)\.", (server.ROOT / "topics" / f"{name}.txt").read_text("utf-8"), re.M)}
            self.assertEqual(grades, set(range(int(first), int(last) + 1)), name)

    def test_only_topic_files_are_served(self):
        web = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        address = f"http://127.0.0.1:{web.server_port}/topics/"
        with urllib.request.urlopen(address + "algebra.txt") as answer:
            self.assertEqual(answer.read(), (server.ROOT / "topics" / "algebra.txt").read_bytes())
        for name in ("none.txt", "../server.py", "..%2Fserver.py", ""):
            with self.subTest(name=name), self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(address + name)
            self.assertEqual(error.exception.code, 404)
            error.exception.close()


if __name__ == "__main__":
    unittest.main()
