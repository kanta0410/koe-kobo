import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from koe import remote


class LeftoverTest(unittest.TestCase):
    def test_stops_only_sessions_of_dead_processes(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"KOE_HOME": tmp}):
            records = remote._records()
            records.mkdir(parents=True)
            (records / "koe-alive").write_text(str(os.getpid()))
            (records / "koe-dead").write_text(str(dead.pid))
            with mock.patch.object(remote, "find_colab", return_value=["x"]), \
                    mock.patch.object(remote, "stop_session", return_value=True) as stop:
                remote.cleanup_leftover()
            self.assertEqual([c.args[1] for c in stop.call_args_list], ["koe-dead"])
            self.assertEqual([p.name for p in records.iterdir()], ["koe-alive"])


if __name__ == "__main__":
    unittest.main()
