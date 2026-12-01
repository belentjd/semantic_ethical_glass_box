"""Tests that start processes must not depend on the stdin they were started with.

`subprocess.run` hands the child the parent's stdin unless told otherwise. A fake `isql` that runs `cat` then waits
for input that never ends whenever the suite is started with an open pipe or a terminal: the test sits until its own
timeout and the whole run fails after about 10 s, while it passes when stdin is /dev/null (the usual case in CI).
"""

import os
import subprocess
import sys
import unittest
from pathlib import Path

UNIT_TESTS = Path(__file__).resolve().parent


class TestSubprocessTestsIgnoreAmbientStdin(unittest.TestCase):
    def test_the_provisioning_tests_pass_when_stdin_is_an_open_pipe_nobody_closes(self) -> None:
        read_end, write_end = os.pipe()  # kept open on purpose: nothing is ever written and EOF never arrives
        try:
            result = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", str(UNIT_TESTS),
                 "-p", "test_query_reader_provisioning.py"],
                stdin=read_end,
                capture_output=True,
                text=True,
                timeout=60,
            )
        finally:
            os.close(read_end)
            os.close(write_end)

        self.assertEqual(result.returncode, 0, result.stderr[-1500:])
        self.assertIn("OK", result.stderr)


if __name__ == "__main__":
    unittest.main()
