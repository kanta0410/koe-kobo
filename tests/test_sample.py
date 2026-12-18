import os
import tempfile
import unittest
from unittest import mock

from koe import voices
from koe.engine import FakeEngine
from koe.service import Service
from koe.styles import SAMPLES, STYLES


class SampleTest(unittest.TestCase):
    def test_every_style_has_a_phrase_and_is_cached(self):
        self.assertEqual(list(SAMPLES), list(STYLES))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"KOE_HOME": tmp}):
            voices.add_voice("てすと", "a.wav", b"RIFF", True)
            service = Service(FakeEngine(0))
            first = service.sample("てすと", "うれしい")
            self.assertIsNone(first["url"])
            self.assertEqual(service.wait(first["job_id"])["status"], "done")
            self.assertEqual(service.sample("てすと", "うれしい")["url"], "/audio/sample_てすと/うれしい.wav")
            with self.assertRaises(ValueError):
                service.sample("てすと", "ない型")


if __name__ == "__main__":
    unittest.main()
