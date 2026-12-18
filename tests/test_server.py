"""サーバーの試験。モデルは使わない(KOE_ENGINE=fake)。"""
import base64
import http.client
import io
import json
import os
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from koe import paths
from koe.server import serve


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp(prefix=".test-home-", dir=paths.APP)
        cls.env = mock.patch.dict(os.environ, {"KOE_ENGINE": "fake", "KOE_HOME": cls.home,
                                               "KOE_FAKE_DELAY": "0"})
        cls.env.start()
        cls.server = serve()
        cls.port = cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.env.stop()
        shutil.rmtree(cls.home, ignore_errors=True)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        if method == "POST":
            headers = {"Content-Type": "application/json", **(headers or {})}
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        if response.headers.get_content_type() == "application/json":
            data = json.loads(data)
        return response.status, data, response.headers

    def add_voice(self, name="テスト", **extra):
        body = {"name": name, "filename": "a.wav", "consent": True,
                "data_base64": base64.b64encode(b"dummy").decode(), **extra}
        return self.request("POST", "/api/voices", body)

    def finish(self, job_id):
        self.server.service.wait(job_id, timeout=30)
        status, job, _ = self.request("GET", f"/api/jobs/{job_id}")
        self.assertEqual(status, 200)
        return job

    def test_pages_and_prompt(self):
        status, data, headers = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("こえ工房", data.decode())
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        status, data, _ = self.request("GET", "/api/state")
        self.assertEqual((status, data["engine"]["ready"]), (200, True))
        status, data, _ = self.request("GET", "/api/prompt?topic=%E6%9C%9D&count=3&style=")
        self.assertIn("本数: 3", data["prompt"])
        self.assertEqual(self.request("GET", "/api/prompt?count=abc")[0], 400)
        self.assertEqual(self.request("GET", "/nothing")[0], 404)
        self.assertEqual(self.request("GET", "/api/jobs/none")[0], 404)
        self.assertEqual(self.request("POST", "/api/jobs/none/cancel", {})[0], 404)
        self.assertEqual(self.request("POST", "/api/open", {"job_id": "none"})[0], 404)

    def test_voice_speak_and_audio(self):
        status, voice, _ = self.add_voice()
        self.assertEqual((status, voice), (200, {"name": "テスト", "lora": False}))
        status, data, _ = self.request("POST", "/api/speak",
                                       {"text": "こんにちは", "voice": "テスト", "style": "ふつう"})
        self.assertEqual(status, 200)
        job = self.finish(data["job_id"])
        self.assertEqual((job["status"], job["done"]), ("done", 1))

        url = f"/audio/{job['id']}/{job['items'][0]['file']}"
        status, wav, headers = self.request("GET", url)
        self.assertEqual((status, headers["Content-Type"]), (200, "audio/wav"))
        with wave.open(io.BytesIO(wav)) as w:
            self.assertGreater(w.getnframes(), 0)
        status, part, headers = self.request("GET", url, headers={"Range": "bytes=0-3"})
        self.assertEqual((status, part), (206, b"RIFF"))
        self.assertEqual(headers["Content-Range"], f"bytes 0-3/{len(wav)}")

        with mock.patch("koe.server.os.startfile") as startfile:
            self.assertEqual(self.request("POST", "/api/open", {"job_id": job["id"]})[0], 200)
        startfile.assert_called_once_with(Path(job["folder"]))

    def test_voice_refused(self):
        self.assertEqual(self.add_voice(consent=False)[0], 400)
        self.assertEqual(self.add_voice(consent="true")[0], 400)
        self.assertEqual(self.add_voice(filename="a.exe")[0], 400)
        self.assertEqual(self.add_voice(data_base64="%%%")[0], 400)

    def test_batch_and_japanese_file_name(self):
        self.add_voice("台本の声")
        script = 'どうぞ\n```json\n{"items": [{"id": "朝", "text": "おはよう"}, {"text": "こんばんは"}]}\n```'
        status, data, _ = self.request("POST", "/api/batch", {"script": script, "voice": "台本の声"})
        self.assertEqual(status, 200)
        job = self.finish(data["job_id"])
        self.assertEqual((job["total"], job["done"], job["failed"]), (2, 2, 0))
        self.assertEqual(self.request("GET", f"/audio/{job['id']}/%E6%9C%9D.wav")[0], 200)
        self.assertEqual(self.request("POST", f"/api/jobs/{job['id']}/cancel", {})[0], 200)

    def test_batch_errors(self):
        self.add_voice("エラー用")
        script = json.dumps({"items": [{"text": "よい"}, {"text": ""}, {"text": "あ", "style": "謎"}]})
        status, data, _ = self.request("POST", "/api/batch", {"script": script, "voice": "エラー用"})
        self.assertEqual(status, 400)
        self.assertEqual([e["line"] for e in data["errors"]], [2, 3])
        for body in ({"script": "これは台本ではない", "voice": "エラー用"},
                     {"script": script.replace('""', '"a"').replace("謎", "ふつう"), "voice": "いない"},
                     {"voice": "エラー用"}):
            self.assertEqual(self.request("POST", "/api/batch", body)[0], 400, body)
        self.assertEqual(self.request("POST", "/api/speak", b"{broken")[0], 400)
        self.assertEqual(self.request("POST", "/api/speak", b"[]")[0], 400)

    def test_host_is_checked(self):
        for host in ("evil.example", f"evil.example:{self.port}", "127.0.0.1", f"127.0.0.1:{self.port + 1}"):
            self.assertEqual(self.request("GET", "/api/state", headers={"Host": host})[0], 403, host)
            self.assertEqual(self.request("POST", "/api/speak", {}, {"Host": host})[0], 403, host)
        local = {"Host": f"localhost:{self.port}"}
        self.assertEqual(self.request("GET", "/api/state", headers=local)[0], 200)

    def test_origin_is_checked(self):
        for origin in ("http://evil.example", "null", f"https://127.0.0.1:{self.port}"):
            status = self.request("POST", "/api/voices", {}, {"Origin": origin})[0]
            self.assertEqual(status, 403, origin)
        status = self.add_voice("同じ所")[0]
        self.assertEqual(status, 200)
        own = {"Origin": f"http://127.0.0.1:{self.port}"}
        self.assertEqual(self.request("POST", "/api/jobs/none/cancel", {}, own)[0], 404)

    def test_content_type_is_checked(self):
        for kind in ("text/plain", "application/x-www-form-urlencoded", ""):
            status = self.request("POST", "/api/speak", b"{}", {"Content-Type": kind})[0]
            self.assertEqual(status, 415, kind)
        ok = {"Content-Type": "application/json; charset=utf-8"}
        self.assertEqual(self.request("POST", "/api/jobs/none/cancel", b"{}", ok)[0], 404)

    def test_audio_stays_inside_output(self):
        secret = Path(self.home) / "secret.wav"
        secret.write_bytes(b"secret")
        paths.output_dir().mkdir(exist_ok=True)
        (paths.output_dir() / "top.wav").write_bytes(b"top")
        (paths.output_dir() / "j").mkdir(exist_ok=True)
        (paths.output_dir() / "j" / "manifest.json").write_text("{}")
        for path in ("/audio/../secret.wav", "/audio/%2e%2e/secret.wav", "/audio/j/..%2F..%2Fsecret.wav",
                     "/audio/j/..%5C..%5Csecret.wav", "/audio/./top.wav", "/audio/j/manifest.json",
                     f"/audio/j/{str(secret).replace(chr(92), '%5C').replace(':', '%3A')}",
                     "/audio/j/%00.wav", "/audio/j/x/y.wav"):
            self.assertEqual(self.request("GET", path)[0], 404, path)


if __name__ == "__main__":
    unittest.main()
