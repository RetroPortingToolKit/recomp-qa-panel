import glob
import io
import os
import subprocess
import sys
import unittest

from recomp_qa_panel.log_sink import consume
from recomp_qa_panel.process import identity, terminate_verified
from tests.util import TempDirCase


class RecoveryTests(TempDirCase):
    def test_console_output_is_bounded_at_eof(self):
        path = os.path.join(self.dir, "runtime.log")
        consume(path, io.BufferedReader(io.BytesIO(b"x" * 100000)), limit=4096)
        logs = glob.glob(path + "*")
        self.assertLessEqual(len(logs), 3)
        self.assertTrue(all(os.path.getsize(p) <= 4096 for p in logs))

    def test_force_close_rejects_recycled_identity(self):
        proc = subprocess.Popen([sys.executable, "-B", "-c", "import sys; sys.stdin.read()"],
                                stdin=subprocess.PIPE)
        self.procs.append(proc)
        token = identity(proc.pid)
        self.assertIsNotNone(token)
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            terminate_verified(proc.pid, token + "-old")
        self.assertIsNone(proc.poll())
        proc.stdin.close()
        proc.wait()


if __name__ == "__main__":
    unittest.main()
