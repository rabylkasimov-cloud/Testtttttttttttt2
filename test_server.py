"""Обновление прогноза без сети: ответы Казгидромета подменяются."""
import unittest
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


if __name__ == "__main__":
    unittest.main()
