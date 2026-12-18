import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from koe import pack, voices


class PackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"KOE_HOME": self.tmp.name})
        patch.start()
        self.addCleanup(patch.stop)

    def test_round_trip_keeps_lora_and_skips_cache(self):
        voices.add_voice("わたし", "a.wav", b"RIFFdata", True)
        folder = voices.voice_dir("わたし")
        (folder / "cache.wav").write_bytes(b"x")
        (folder / "lora").mkdir()
        for name in ("adapter_config.json", "adapter_model.safetensors"):
            (folder / "lora" / name).write_bytes(b"{}")
        data = pack.export_voice("わたし").read_bytes()
        self.assertNotIn("cache.wav", zipfile.ZipFile(io.BytesIO(data)).namelist())
        with self.assertRaisesRegex(ValueError, "同じ名前"):
            pack.import_voice(data, True)
        self.assertEqual(pack.import_voice(data, True, overwrite=True), {"name": "わたし", "lora": True})

    def test_needs_consent_and_ignores_paths_outside(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("voice.json", '{"format": 1, "name": "../../evil"}')
            z.writestr("ref.wav", b"RIFF")
            z.writestr("../outside.txt", b"no")
            z.writestr("lora/../../outside2.txt", b"no")
        with self.assertRaises(ValueError):
            pack.import_voice(buf.getvalue(), False)
        self.assertEqual(pack.import_voice(buf.getvalue(), True)["name"], "evil")
        self.assertEqual(list(Path(self.tmp.name).rglob("outside*")), [])

    def test_broken_file(self):
        with self.assertRaisesRegex(ValueError, "壊れて"):
            pack.import_voice(b"not a zip", True)


if __name__ == "__main__":
    unittest.main()
