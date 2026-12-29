"""ИИ-консультант без сети и без ключа: вместо Claude API отвечает поддельный сервер."""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import server
import tutor


def text(s):
    return {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": s}}


def end(reason):
    return [{"type": "message_delta", "delta": {"stop_reason": reason}}, {"type": "message_stop"}]


class FakeApi(BaseHTTPRequestHandler):
    replies, seen = [], []  # ответы по порядку: список событий или код ошибки

    def do_POST(self):
        self.seen.append((self.headers, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        reply = self.replies.pop(0)
        self.send_response(reply if isinstance(reply, int) else 200)
        self.send_header("retry-after", "0")
        self.end_headers()
        if isinstance(reply, int):
            self.wfile.write(b'{"type":"error","error":{"type":"x","message":"x"}}')
        else:
            for e in reply:
                self.wfile.write(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode())

    def log_message(self, *args):
        pass


def start(test, handler):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    test.addCleanup(httpd.server_close)
    test.addCleanup(httpd.shutdown)
    return f"http://127.0.0.1:{httpd.server_port}"


class Tutor(unittest.TestCase):
    def setUp(self):
        FakeApi.replies, FakeApi.seen = [], []
        tutor.asked.update(day=None, count=0)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.key = Path(folder.name, "key.txt")
        self.key.write_text("\ufeffsk-ant-test_1\n", "utf-8")
        for name, value in (("URL", start(self, FakeApi)), ("KEY_FILE", self.key)):
            patch = mock.patch.object(tutor, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        printed = mock.patch("builtins.print")
        printed.start()
        self.addCleanup(printed.stop)
        self.site = start(self, server.Handler)

    def ask(self, *turns, kind="application/json"):
        turns = turns or ({"q": "Что такое НОД?", "notes": "Тема: НОД"},)
        request = urllib.request.Request(self.site + "/api/ask", json.dumps({"turns": turns}).encode(), {"Content-Type": kind})
        with urllib.request.urlopen(request, timeout=10) as r:
            return [json.loads(row) for row in r]

    def test_answer_comes_in_parts(self):
        FakeApi.replies = [[{"type": "message_start"}, {"type": "ping"}, text("НОД — это "), text("делитель")] + end("end_turn")]
        self.assertEqual(self.ask(), [{"text": "НОД — это "}, {"text": "делитель"}, {"stop": "ok"}])
        headers, body = FakeApi.seen[0]
        self.assertEqual(headers["x-api-key"], "sk-ant-test_1")
        self.assertEqual([m["role"] for m in body["messages"]], ["user"])
        self.assertIn("Тема: НОД", body["messages"][0]["content"][0]["text"])

    def test_conversation_is_sent(self):
        FakeApi.replies = [[text("4")] + end("end_turn")]
        self.ask({"q": "2+1?", "notes": "n", "a": "3"}, {"q": "а 2+2?", "notes": "n"})
        self.assertEqual([m["role"] for m in FakeApi.seen[0][1]["messages"]], ["user", "assistant", "user"])

    def test_how_answers_end(self):
        for events, stop in ((end("refusal"), "refusal"), (end("max_tokens"), "cut"), ([text("обрыв")], "offline"),
                             ([{"type": "error", "error": {"type": "overloaded_error"}}], "busy")):
            FakeApi.replies = [events]
            self.assertEqual(self.ask()[-1], {"stop": stop})

    def test_api_errors(self):
        for codes, stop in (([401], "key"), ([402], "money"), ([400], "error"), ([529, 529], "busy")):
            FakeApi.replies = list(codes)
            self.assertEqual(self.ask(), [{"stop": stop}])
            self.assertEqual(FakeApi.replies, [])

    def test_overload_is_retried(self):
        FakeApi.replies = [529, [text("да")] + end("end_turn")]
        self.assertEqual(self.ask(), [{"text": "да"}, {"stop": "ok"}])

    def test_no_key(self):
        for broken in ("", "сюда вставить ключ"):
            self.key.write_text(broken, "utf-8")
            self.assertFalse(server.payload()["tutor"])
            self.assertEqual(self.ask(), [{"stop": "key"}])
        self.assertEqual(FakeApi.seen, [])

    def test_day_limit(self):
        with mock.patch.object(tutor, "DAY_LIMIT", 1):
            FakeApi.replies = [end("end_turn")]
            self.assertEqual([self.ask(), self.ask()], [[{"stop": "ok"}], [{"stop": "limit"}]])

    def test_bad_requests(self):
        good = {"q": "?", "notes": "n"}
        for turns, kind, code in (([good], "text/plain", 415), ([{"q": "", "notes": "n"}], "application/json", 400),
                                  ([{"q": "x" * 2001, "notes": "n"}], "application/json", 400),
                                  ([{"q": "?"}], "application/json", 400), ([5], "application/json", 400),
                                  ([good] * 11, "application/json", 400), ([good, good], "application/json", 400)):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.ask(*turns, kind=kind)
            self.assertEqual(e.exception.code, code)
            e.exception.close()
        self.assertEqual(FakeApi.seen, [])


if __name__ == "__main__":
    unittest.main()
