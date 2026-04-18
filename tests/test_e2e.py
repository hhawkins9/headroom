"""End-to-end smoke test: fake Ollama HTTP server + real stream_chat over the wire."""

from __future__ import annotations

import io
import json
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import headroom
from headroom import (
    ChatState, check_ollama_alive, get_model_context_window, stream_chat,
    do_model, do_models, list_local_models,
)


class FakeOllamaHandler(BaseHTTPRequestHandler):
    # Silence access logs during tests
    def log_message(self, *a, **kw):
        pass

    def do_GET(self):
        if self.path == "/api/version":
            body = json.dumps({"version": "fake-0.0.0"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/tags":
            body = json.dumps({
                "models": [{"name": "fake"}, {"name": "other:7b"}],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body_bytes = self.rfile.read(length)

        if self.path == "/api/show":
            try:
                req = json.loads(body_bytes)
            except Exception:
                req = {}
            if req.get("model") == "bogus":
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps({
                "parameters": "stop \"<end>\"\nnum_ctx              2048\n",
                "model_info": {},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == "/api/chat":
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            chunks = [
                {"message": {"content": "Hello"}, "done": False},
                {"message": {"content": " world"}, "done": False},
                {"message": {"content": ""}, "done": True,
                 "prompt_eval_count": 7, "eval_count": 4},
            ]
            for c in chunks:
                self.wfile.write(json.dumps(c).encode() + b"\n")
                self.wfile.flush()
            return

        self.send_response(404)
        self.end_headers()


class TestEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllamaHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.host = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_alive_check_passes(self):
        check_ollama_alive(self.host)  # should not exit

    def test_context_window_roundtrip(self):
        self.assertEqual(get_model_context_window(self.host, "fake"), 2048)

    def test_full_chat_turn(self):
        state = ChatState(model="fake", host=self.host, num_ctx=2048)
        buf = io.StringIO()
        with redirect_stdout(buf):
            stream_chat(state, "hi")
        out = buf.getvalue()
        self.assertIn("Hello world", out)
        self.assertEqual(state.context_tokens, 11)  # 7 + 4
        self.assertEqual(state.messages[-1],
                         {"role": "assistant", "content": "Hello world"})
        # Status line printed
        self.assertIn("tokens", out)
        self.assertIn("11", out)


class TestModelCommands(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllamaHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.host = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _state(self):
        return ChatState(model="fake", host=self.host, num_ctx=2048)

    def test_model_no_arg_prints_current(self):
        state = self._state()
        buf = io.StringIO()
        with redirect_stdout(buf):
            do_model(state, "")
        self.assertIn("fake", buf.getvalue())
        self.assertIn("2,048", buf.getvalue())
        self.assertEqual(state.model, "fake")

    def test_model_bogus_leaves_state_unchanged(self):
        state = self._state()
        buf = io.StringIO()
        with redirect_stdout(buf):
            do_model(state, "bogus")
        self.assertEqual(state.model, "fake")
        self.assertEqual(state.num_ctx, 2048)

    def test_model_valid_updates_state(self):
        state = self._state()
        state.messages = [{"role": "user", "content": "hi"}]
        state.context_tokens = 5
        do_model(state, "other:7b")
        self.assertEqual(state.model, "other:7b")
        self.assertEqual(state.num_ctx, 2048)
        # messages and context_tokens untouched
        self.assertEqual(len(state.messages), 1)
        self.assertEqual(state.context_tokens, 5)

    def test_models_lists_names(self):
        state = self._state()
        buf = io.StringIO()
        with redirect_stdout(buf):
            do_models(state)
        out = buf.getvalue()
        self.assertIn("fake", out)
        self.assertIn("other:7b", out)

    def test_list_local_models_sorted(self):
        names = list_local_models(self.host)
        self.assertEqual(names, ["fake", "other:7b"])


if __name__ == "__main__":
    unittest.main()
