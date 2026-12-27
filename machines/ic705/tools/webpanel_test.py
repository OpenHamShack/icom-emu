#!/usr/bin/env python3
"""Host checks for speaker fan-out and HTTP framing; no QEMU or socket binding."""
import io
import queue
import shutil
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import webpanel


class SpeakerTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "browser player check needs node")
    def test_browser_discards_old_scheduled_audio(self):
        subprocess.run(["node", str(Path(__file__).with_name("webpanel_audio_check.js"))],
                       input=webpanel.PAGE, text=True, check=True)

    def test_fragmented_pcm_and_fanout(self):
        class Upstream:
            def connect(self, path):
                pass

            def settimeout(self, timeout):
                pass

            def recv(self, size):
                return next(chunks)

            def close(self):
                pass

        chunks = iter([b"\x01", b"\x02\x03\x04\x05", b"\x06", b""])
        hub = webpanel.AudioHub("unused")
        listeners = [queue.Queue(), queue.Queue()]
        hub.listeners = listeners[:]
        with patch.object(webpanel.socket, "socket", return_value=Upstream()):
            hub._run()
        for listener in listeners:
            data = []
            while (item := listener.get_nowait()) is not None:
                self.assertEqual(len(item) % 2, 0)
                data.append(item)
            self.assertEqual(b"".join(data), bytes(range(1, 7)))
        self.assertEqual(hub.listeners, [])

    def test_slow_listener_discards_oldest_chunk(self):
        listener = queue.Queue(2)
        for data in (b"\x01\x00", b"\x02\x00", b"\x03\x00"):
            webpanel.AudioHub._offer(listener, data)
        self.assertEqual(listener.get_nowait(), b"\x02\x00")
        self.assertEqual(listener.get_nowait(), b"\x03\x00")

    def test_stalled_listener_gets_newest_40ms(self):
        hub = webpanel.AudioHub("unused")
        # Use the actual listen() queue capacity, without starting a socket thread.
        with patch.object(webpanel.threading.Thread, "start"):
            listener = hub.listen()
        chunks = [bytes([i, 0]) * (hub.CHUNK // 2) for i in range(1, 7)]

        class Upstream:
            def connect(self, path):
                pass

            def settimeout(self, timeout):
                pass

            def recv(self, size):
                if chunks:
                    return chunks.pop(0)
                retained = []
                while not listener.empty():
                    retained.append(listener.get_nowait())
                self_check.assertLessEqual(sum(map(len, retained)), 48000 * 2 * 40 // 1000)
                self_check.assertEqual(retained, [bytes([i, 0]) * (hub.CHUNK // 2)
                                                 for i in (5, 6)])
                return b""

            def close(self):
                pass

        self_check = self
        with patch.object(webpanel.socket, "socket", return_value=Upstream()):
            hub._run()

    def response(self, audio):
        cls = webpanel.make_handler(SimpleNamespace(audio=audio))
        handler = cls.__new__(cls)
        handler.wfile = io.BytesIO()
        handler.request_version = "HTTP/1.1"
        handler.requestline = "GET /audio.pcm HTTP/1.1"
        handler.path = "/audio.pcm"
        handler.do_GET()
        return handler.wfile.getvalue()

    def test_http_pcm(self):
        class Hub:
            left = False

            def listen(self):
                q = queue.Queue()
                for chunk in (b"\x00\x80\xff\x7f", b"\x01\x00", None):
                    q.put(chunk)
                return q

            def leave(self, q):
                self.left = True

        hub = Hub()
        response = self.response(hub)
        headers, body = response.split(b"\r\n\r\n", 1)
        self.assertIn(b"200 OK", headers)
        self.assertIn(b"X-Audio-Format: s16le; rate=48000; channels=1", headers)
        self.assertIn(b"Transfer-Encoding: chunked", headers)
        self.assertEqual(body, b"4\r\n\x00\x80\xff\x7f\r\n2\r\n\x01\x00\r\n0\r\n\r\n")
        self.assertTrue(hub.left)

    def test_disabled_audio(self):
        response = self.response(None)
        self.assertIn(b"404 Not Found", response)
        self.assertIn(b"start webpanel.py with --audio", response)


if __name__ == "__main__":
    unittest.main()
