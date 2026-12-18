"""連続生成・自動停止・切断・異常終了・まとめて保存・設定の試験。偽の colab を使う。"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from koe import cli, remote_worker, settings, voices
from koe.engine import FakeEngine
from koe.server import page
from koe.service import Service

APP = Path(__file__).resolve().parents[1]
FAKE = APP / "tests" / "fake_colab_vm.py"


def script(*texts):
    return json.dumps({"items": [{"id": f"{n:03d}", "text": t} for n, t in enumerate(texts, 1)]},
                      ensure_ascii=False)


def until(condition, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


class Base(unittest.TestCase):
    idle = "600"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = mock.patch.dict(os.environ, {
            "KOE_ENGINE": "fake", "KOE_HOME": str(self.root / "home"), "KOE_FAKE_DELAY": "0",
            "KOE_COLAB": str(FAKE), "FAKE_DIR": str(self.root), "FAKE_MODE": "ok", "FAKE_SYNTH": "0",
            "KOE_COLAB_PAUSE": "0.2", "KOE_WATCHDOG_PAUSE": "0.1", "KOE_IDLE_SECONDS": self.idle})
        env.start()
        self.addCleanup(env.stop)
        voices.add_voice("わたし", "a.wav", b"RIFF", True)

    def service(self):
        service = Service(FakeEngine(0))
        self.addCleanup(service.close, 30)
        return service

    def calls(self, command=None):
        log = self.root / "calls.jsonl"
        if not log.exists():
            return []
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        return [r for r in rows if command in (None, r[0])]

    def rented(self):
        return (self.root / "session").exists()

    def records(self):
        return list((self.root / "home" / "output" / "colab_sessions").glob("koe-*"))

    def assert_only_own_stopped(self):
        names = {r[r.index("-s") + 1] for r in self.calls("new")}
        for call in self.calls("stop"):
            self.assertIn(call[call.index("-s") + 1], names | {"m-s-mine"})
        self.assertFalse(any("--all" in c or c[0] == "pay" for c in self.calls()))

    def run_job(self, service, *texts, **options):
        job = service.wait(service.batch(script(*texts), "わたし", device="colab", **options), 60)
        self.assertNotIn(job["status"], ("waiting", "running"))
        return job


class SessionTest(Base):
    def test_without_keep_stops_before_job_is_done(self):
        service = self.service()
        job = self.run_job(service, "おはよう", "失敗してください")
        self.assertEqual((job["status"], job["done"], job["failed"]), ("done", 1, 1))
        self.assertTrue((Path(job["folder"]) / "001.wav").is_file())
        self.assertFalse(self.rented())
        self.assertEqual(self.records(), [])
        self.assertFalse(service.colab_status()["connected"])
        self.assert_only_own_stopped()

    def test_keep_reuses_one_session_and_uploads_voice_once(self):
        service = self.service()
        self.run_job(service, "いち", keep=True)
        uploads = len(self.calls("upload"))
        status = service.colab_status()
        self.assertTrue(status["connected"] and status["keep"])
        self.assertGreater(status["idle_seconds_left"], 590)
        second = self.run_job(service, "に", "さん", keep=True)
        self.assertEqual(second["done"], 2)
        self.assertEqual(len(self.calls("new")), 1)
        self.assertEqual(len(self.calls("upload")), uploads)
        self.assertEqual(self.calls("stop"), [])
        service.disconnect()
        self.assertTrue(until(lambda: not service.colab_status()["connected"]))
        self.assertFalse(self.rented())
        self.assert_only_own_stopped()

    def test_new_voice_is_uploaded_to_the_same_session(self):
        voices.add_voice("べつ", "b.wav", b"RIFF2", True)
        service = self.service()
        self.run_job(service, "いち", keep=True)
        job = service.wait(service.batch(script("に"), "べつ", device="colab", keep=True), 60)
        self.assertEqual(job["done"], 1)
        self.assertEqual(len(self.calls("new")), 1)
        self.assertEqual(sum("/voices/" in c[-1] for c in self.calls("upload")), 2)

    def test_reclaimed_session_is_rented_again(self):
        service = self.service()
        self.run_job(service, "いち", keep=True)
        (self.root / "session").unlink()  # Colab 側で回収された
        job = self.run_job(service, "に", keep=True)
        self.assertEqual(job["done"], 1, job["stage"])
        self.assertEqual(len(self.calls("new")), 2)
        self.assertTrue(service.colab_status()["keep"])

    def test_close_stops_session(self):
        service = self.service()
        self.run_job(service, "いち", keep=True)
        service.close(30)
        self.assertFalse(self.rented())
        self.assertEqual(self.records(), [])

    def test_disconnect_during_generation_cancels_and_stops(self):
        os.environ["FAKE_SYNTH"] = "0.5"
        service = self.service()
        job_id = service.batch(script(*["ながい"] * 20), "わたし", device="colab", keep=True)
        self.assertTrue(until(lambda: service.job(job_id)["done"] >= 1))
        service.disconnect()
        job = service.wait(job_id, 60)
        self.assertEqual(job["status"], "cancelled")
        self.assertLess(job["done"], 20)
        self.assertTrue(until(lambda: not self.rented()))
        self.assert_only_own_stopped()

    def test_cancel_keeps_connection(self):
        os.environ["FAKE_SYNTH"] = "0.5"
        service = self.service()
        job_id = service.batch(script(*["ながい"] * 20), "わたし", device="colab", keep=True)
        self.assertTrue(until(lambda: service.job(job_id)["done"] >= 1))
        service.cancel(job_id)
        self.assertEqual(service.wait(job_id, 60)["status"], "cancelled")
        os.environ["FAKE_SYNTH"] = "0"
        self.assertEqual(self.run_job(service, "つぎ", keep=True)["done"], 1)
        self.assertEqual(len(self.calls("new")), 1)

    def test_failure_stops(self):
        os.environ["FAKE_MODE"] = "worker"
        service = self.service()
        job = self.run_job(service, "いち", keep=True)
        self.assertEqual(job["failed"], 1)
        self.assertIn("boom", job["stage"])
        self.assertFalse(self.rented())

    def test_unverified_stop_is_reported_and_record_kept(self):
        os.environ["FAKE_MODE"] = "stop"
        service = self.service()
        with mock.patch("koe.train.time.sleep"):
            job = self.run_job(service, "いち")
        self.assertIn("停止を確認できません", service.colab_status()["error"])
        self.assertIn("停止を確認できません", job["stage"])
        self.assertEqual(len(self.records()), 1)

    def test_app_killed_then_watchdog_stops(self):
        code = ("import json, time\n"
                "from koe.engine import FakeEngine\n"
                "from koe.service import Service\n"
                "s = Service(FakeEngine(0))\n"
                "s.wait(s.speak('a', 'わたし', device='colab', keep=True), 60)\n"
                "print('ready', flush=True)\n"
                "time.sleep(120)\n")
        app = subprocess.Popen([sys.executable, "-c", code], cwd=APP, stdout=subprocess.PIPE,
                               env={**os.environ, "PYTHONPATH": str(APP), "PYTHONIOENCODING": "utf-8"})
        self.addCleanup(app.stdout.close)
        self.assertEqual(app.stdout.readline().strip(), b"ready")
        self.assertTrue(self.rented())
        app.kill()
        app.wait()
        self.assertTrue(until(lambda: not self.rented()), "見張りが止めていない")
        self.assertTrue(until(lambda: not self.records()))
        self.assert_only_own_stopped()


class IdleTest(Base):
    idle = "1.5"

    def test_idle_session_is_stopped(self):
        service = self.service()
        self.run_job(service, "いち", keep=True)
        self.assertTrue(self.rented())
        self.assertTrue(until(lambda: not self.rented(), 20))
        self.assertTrue(until(lambda: "自動で切りました" in service.colab_status()["message"]))


class OldClientTest(unittest.TestCase):
    def test_worker_serves_the_old_layout_of_a_running_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "items.json").write_text(json.dumps([{"n": "0"}, {"n": "1"}]), encoding="utf-8")

            def synthesize(item, voice, out):
                self.assertEqual(voice, work)
                out.write_bytes(b"RIFF")

            remote_worker.serve(work, synthesize)
            remote_worker.status(work, "終了", done=True, ok=True)  # main() の最後と同じ
            state = json.loads((work / "status.json").read_text(encoding="utf-8"))
            self.assertEqual((state["ok"], state["files"], state["failed"]), (True, ["0", "1"], {}))
            self.assertTrue((work / "out" / "1.wav").is_file())


class SaveTest(Base):
    def test_save_many_without_overwriting(self):
        service = self.service()
        first = service.wait(service.speak("こんにちは", "わたし"), 30)["id"]
        second = service.wait(service.speak("=こんばんは", "わたし"), 30)["id"]
        dest = self.root / "納品"
        one = service.save([first], str(dest))
        again = service.save([first], f'"{dest}"')  # エクスプローラーの「パスのコピー」は引用符つき
        self.assertNotEqual(one["folder"], again["folder"])
        both = service.save([first, second, first], str(dest))
        self.assertEqual(both["count"], 2)
        self.assertEqual(len(list(Path(both["folder"]).glob("*.wav"))), 2)
        text = (Path(both["folder"]) / "index.csv").read_text(encoding="utf-8-sig")
        self.assertIn("'=こんばんは", text)
        for bad in ([[first], "relative"], [[], str(dest)], [[first], ""]):
            with self.assertRaises(ValueError):
                service.save(*bad)
        settings.save({"save_dir": str(dest)})
        self.assertEqual(service.save([first])["count"], 1)

    def test_settings_and_design(self):
        self.assertEqual(settings.load()["design"], "classic")
        self.assertIn(b'data-design="classic"', page())
        settings.save({"design": "dark"})
        self.assertIn(b'<html lang="ja" data-design="dark">', page())
        self.assertNotIn(b"/*THEMES*/", page())
        for bad in ({"design": "x"}, {"keep_connected": "yes"}, {"other": 1}):
            with self.assertRaises(ValueError):
                settings.save(bad)
        (self.root / "home" / "settings.json").write_text("{壊れた", encoding="utf-8")
        self.assertEqual(settings.load()["design"], "classic")

    def test_cli(self):
        done = subprocess.run(
            [sys.executable, "-m", "koe.cli", "--voice", "わたし", "--text", "こんにちは",
             "--save", str(self.root / "out")], cwd=APP, capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        result = json.loads(done.stdout.decode("utf-8"))
        self.assertEqual(result["saved"]["count"], 1)
        self.assertTrue(Path(result["files"][0]).is_file())
        missing = subprocess.run([sys.executable, "-m", "koe.cli", "--voice", "いない", "--text", "a"],
                                 cwd=APP, capture_output=True, timeout=60)
        self.assertEqual(missing.returncode, 1)
        self.assertIn("error", json.loads(missing.stdout.decode("utf-8")))
        self.assertTrue(callable(cli.main))


if __name__ == "__main__":
    unittest.main()
