"""追加学習の道具を、偽の colab コマンドで試す。本物の Colab にはつながない。"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from koe import train, train_colab, voices

# 偽の colab。FAKE_DIR に呼ばれた内容と借りた状態を残し、FAKE_MODE で失敗の場所を選ぶ
FAKE = r'''
import json, os, sys, zipfile
from pathlib import Path
root = Path(os.environ["FAKE_DIR"])
mode = os.environ.get("FAKE_MODE", "ok")
args = sys.argv[1:]
command = args[0]
with (root / "calls.jsonl").open("a", encoding="utf-8") as f:
    f.write(json.dumps(args, ensure_ascii=False) + "\n")
state = root / "session"
def value(flag):
    return args[args.index(flag) + 1]
if command == "sessions":
    lines = ["[video] m-s-other | Hardware: T4 | Shape: Standard | Variant: GPU"]
    if state.exists():
        lines.append(f"[{state.read_text()}] m-s-mine | Hardware: T4 | Shape: Standard | Variant: GPU")
    if (root / "orphan").exists():
        lines.append("[?] m-s-orphan | Hardware: T4 | Shape: Standard | Variant: GPU")
    print("\n".join(lines))
elif command == "new":
    if mode == "new":
        sys.exit(1)
    if mode == "new_timeout":
        (root / "orphan").touch()
        sys.exit(1)
    state.write_text(value("-s"))
elif command == "stop":
    if mode == "stop":
        sys.exit(1)
    if state.exists() and value("-s") in (state.read_text(), "m-s-mine"):
        state.unlink()
    else:
        sys.exit(1)
elif command == "upload":
    if mode == "upload":
        sys.exit(1)
elif command == "exec":
    code = Path(value("-f")).read_text(encoding="utf-8")
    compile(code, "exec", "exec")
    if "KOE_STATUS" in code:
        if mode == "lost":
            sys.exit(1)
        status = {"stage": "done", "done": True, "ok": True, "alive": False}
        if mode in ("train", "stop"):
            status = {"stage": "failed", "done": True, "ok": False, "error": "boom", "alive": False}
        if mode == "died":
            status = {"stage": "training", "done": False, "ok": False, "alive": False}
        print("KOE_STATUS " + json.dumps(status))
elif command == "download":
    if mode == "download":
        sys.exit(1)
    with zipfile.ZipFile(args[-1], "w") as z:
        if mode != "broken":
            z.writestr("adapter_config.json", "{}")
        z.writestr("../adapter_model.safetensors", "new")
else:
    sys.exit(99)
'''


class TrainTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        fake = self.root / "fake_colab.py"
        fake.write_text(FAKE, encoding="utf-8")
        env = mock.patch.dict(os.environ, {
            "KOE_ENGINE": "fake", "KOE_HOME": str(self.root / "home"), "KOE_FAKE_DELAY": "0",
            "KOE_COLAB": str(fake), "FAKE_DIR": str(self.root), "KOE_TRAIN_POLL": "0",
            "FAKE_MODE": "ok"})
        env.start()
        self.addCleanup(env.stop)
        voices.add_voice("わたし", "a.wav", b"x", True)
        self.clips = self.root / "clips"
        self.clips.mkdir()
        (self.clips / "朝の録音.m4a").write_bytes(b"audio" * 100)
        (self.clips / "memo.txt").write_text("x", encoding="utf-8")
        self.lora = voices.voice_dir("わたし") / "lora"

    def run_train(self, mode="ok", extra=("--yes",), voice="わたし"):
        os.environ["FAKE_MODE"] = mode
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = train.main(["--voice", voice, "--clips", str(self.clips), *extra])
        return code, out.getvalue()

    def calls(self) -> list[list[str]]:
        log = self.root / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def assert_cleaned_up(self):
        """自分のセッションを止め、そのあと一覧を確かめている。ほかは触らない。"""
        calls = self.calls()
        names = [c[c.index("-s") + 1] for c in calls if c[0] == "new"]
        self.assertEqual(len(names), 1)
        stops = [i for i, c in enumerate(calls) if c[0] == "stop"]
        self.assertTrue(stops, "stop が呼ばれていない")
        for i in stops:
            self.assertIn(calls[i], (["stop", "-s", names[0]], ["stop", "-s", "m-s-mine"]))
        self.assertIn(["sessions"], calls[stops[-1] + 1:])
        self.assertFalse(any("--all" in c or c[0] == "pay" for c in calls))
        self.assertEqual(list((self.root / "home" / "output").glob(".train-*")), [])

    def test_success(self):
        code, out = self.run_train()
        self.assertEqual(code, 0, out)
        self.assertIn("Colab(クラウド)に上がります", out)
        self.assertIn("停止を確認しました", out)
        self.assertEqual(voices.list_voices(), [{"name": "わたし", "lora": True}])
        self.assertEqual((self.lora / "adapter_model.safetensors").read_text(), "new")
        self.assert_cleaned_up()
        self.assertFalse((self.root / "session").exists())
        new = next(c for c in self.calls() if c[0] == "new")
        self.assertEqual(new[-2:], ["--gpu", "T4"])
        self.assertFalse(any("朝の録音" in a for c in self.calls() for a in c))

    def test_failures_always_stop(self):
        for mode in ("upload", "train", "died", "lost", "download", "broken"):
            with self.subTest(mode):
                (self.root / "calls.jsonl").unlink(missing_ok=True)
                code, out = self.run_train(mode)
                self.assertEqual(code, 1, out)
                self.assert_cleaned_up()
                self.assertFalse((self.root / "session").exists())
                self.assertFalse(self.lora.exists())

    def test_failure_keeps_previous_lora(self):
        self.assertEqual(self.run_train()[0], 0)
        (self.lora / "adapter_model.safetensors").write_text("old")
        self.assertEqual(self.run_train("broken")[0], 1)
        self.assertEqual((self.lora / "adapter_model.safetensors").read_text(), "old")

    def test_interrupt_stops(self):
        with mock.patch.object(train, "wait_for_training", side_effect=KeyboardInterrupt):
            code, out = self.run_train()
        self.assertEqual(code, 130, out)
        self.assert_cleaned_up()
        self.assertFalse((self.root / "session").exists())

    def test_new_refused(self):
        code, out = self.run_train("new")
        self.assertEqual(code, 1, out)
        self.assert_cleaned_up()
        self.assertNotIn("upload", [c[0] for c in self.calls()])

    def test_new_timeout_warns_about_unknown_vm_without_stopping_it(self):
        code, out = self.run_train("new_timeout")
        self.assertEqual(code, 1, out)
        self.assertIn("m-s-orphan", out)
        self.assert_cleaned_up()

    def test_unverified_stop_is_reported(self):
        code, out = self.run_train("stop")
        self.assertEqual(code, 1)
        self.assertIn("停止を確認できません", out)
        self.assert_cleaned_up()

    def test_success_but_unverified_stop_is_not_ok(self):
        with mock.patch.object(train, "stop_session", return_value=False):
            code, out = self.run_train()
        self.assertEqual(code, 1)
        self.assertIn("停止を確認できません", out)

    def test_needs_confirmation(self):
        for answer in ("", EOFError):
            with self.subTest(answer), mock.patch("builtins.input", side_effect=[answer]):
                code, out = self.run_train(extra=())
                self.assertEqual(code, 2)
                self.assertIn("何も送っていません", out)
        self.assertEqual(self.calls(), [])
        with mock.patch("builtins.input", return_value="yes"):
            self.assertEqual(self.run_train(extra=())[0], 0)

    def test_unregistered_voice_or_empty_folder(self):
        self.assertEqual(self.run_train(voice="いない人")[0], 1)
        (self.clips / "朝の録音.m4a").unlink()
        self.assertEqual(self.run_train()[0], 1)
        self.assertEqual(self.calls(), [])

    def test_parts_join_back_to_zip(self):
        work = self.root / "work"
        work.mkdir()
        with mock.patch.object(train, "PART_BYTES", 100):
            parts = train.pack(train.find_clips(self.clips), work)
        self.assertGreater(len(parts), 1)
        with mock.patch.object(train_colab, "WORK", work):
            train_colab.unpack()
        self.assertEqual((work / "raw" / "0001.m4a").read_bytes(), b"audio" * 100)

    def test_group_words(self):
        words = [(i * 1.0, i * 1.0 + 0.9, "あ") for i in range(30)]
        rows = train_colab.group_words(words)
        self.assertEqual("".join(r[2] for r in rows), "あ" * 30)
        self.assertTrue(all(end - start <= 13 for start, end, _ in rows))
        rows = train_colab.group_words([(0, 2, "はい。"), (5, 7, "次です。")])
        self.assertEqual([r[2] for r in rows], ["はい。", "次です。"])

    def test_pinned_commit(self):
        self.assertEqual(train_colab.COMMIT, "7b511d3b3dda66a0e66b50e7c20a8e6b4229c8a1")
        self.assertEqual(train_colab.STEPS, 200)


if __name__ == "__main__":
    unittest.main()
