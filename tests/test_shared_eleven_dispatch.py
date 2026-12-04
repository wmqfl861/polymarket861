import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class ElevenDispatchTest(unittest.TestCase):
    def test_companion_receives_exact_historical_arguments(self):
        template = Path(__file__).resolve().parents[1] / "deploy" / "shared-history-cli.py"
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "pm861"
            shutil.copyfile(template, script)
            args = ["--data-dir=study", "football11", "backtest", "--league", "kor"]
            failed = subprocess.run([sys.executable, script, *args], capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn(b"eleven-league historical CLI", failed.stderr)
            companion = script.with_name("football11-pm861")
            companion.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
            os.chmod(companion, 0o755)
            for action in ("backtest", "form-replay", "handicap-replay", "k1-handicap-replay", "lineup-replay", "lineup-score"):
                with self.subTest(action=action):
                    args = ["--data-dir=study", "football11", action, "--league", "kor"]
                    accepted = subprocess.run([sys.executable, script, *args], capture_output=True, check=True)
                    self.assertEqual(accepted.stdout.decode().splitlines(), args)
