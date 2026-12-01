"""Exercise the research cutover transaction without touching live files, account state or systemd."""
from contextlib import ExitStack, nullcontext, redirect_stdout
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


if sys.platform != "linux":
    raise unittest.SkipTest("the release installer targets Linux systemd")

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("paper_release", root / "deploy/paper-automation/release/install.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class PaperRelease(unittest.TestCase):
    def test_switch_and_restore_private_programs_then_recover_from_rejected_check(self):
        with TemporaryDirectory() as scratch, ExitStack() as stack:
            top = Path(scratch)
            data, etc, config = top / "data", top / "units", top / "shadow.env"
            for key, value in {"DATA": data, "ETC": etc, "ENVFILE": config}.items():
                stack.enter_context(patch.object(release, key, value))
            for name in ("check_tree", "verify_stage", "drain", "sysctl", "pause", "resume"):
                stack.enter_context(patch.object(release, name))
            stack.enter_context(patch.object(release, "service_user", new=nullcontext))
            stack.enter_context(patch.object(release, "prop", return_value="active"))
            stack.enter_context(patch.object(release, "previous_timers", return_value={
                t: {"active": True, "enabled": True} for t in release.TIMERS}))
            ledger = stack.enter_context(patch.object(release, "ledger"))
            live = stack.enter_context(patch.object(release, "check_live"))
            stack.enter_context(redirect_stdout(io.StringIO()))
            prefix = top / "program"
            sha = "1" * 40
            staged = prefix / "releases" / sha
            profile = staged / "reports/research/five-league-win-profile.json"
            profile.parent.mkdir(parents=True)
            profile.write_bytes(b"profile")
            old_config = ("SHADOW_STATE=/kept-state\nEPL_DATABASE=/kept-db\nDOMESTIC_ROOT=/kept-root\n"
                          f"SHADOW_PROFILE_SHA256={release.digest(profile.read_bytes())}\n")
            config.write_text(old_config)
            for path in release.paths():
                path.parent.mkdir(parents=True, exist_ok=True)
            for key, code in release.UNITS.items():
                destination = staged / code
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes((root / code).read_bytes())
            for path in release.local_files():
                source = staged / release.PAPER / path
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_bytes(b"candidate program")
            original = data / release.ACCOUNT / "account_engine.py"
            original.write_bytes(b"original program")
            original.chmod(0o640)
            private_file = original.with_name("account-status.json")
            private_file.write_bytes(b"account data")

            release.activate(prefix, sha, {})
            self.assertEqual((prefix / "current").resolve(), staged)
            self.assertEqual(original.read_bytes(), b"candidate program")
            self.assertIn("SHADOW_STATE=/kept-state", config.read_text())
            self.assertIn(str(prefix / "current/venv/bin/python"), config.read_text())
            self.assertEqual(ledger.call_count, 2)
            backup, = (prefix / "backups").iterdir()
            release.restore(prefix, backup)
            self.assertFalse((prefix / "current").is_symlink())
            self.assertEqual(original.read_bytes(), b"original program")
            self.assertEqual(original.stat().st_mode & 0o777, 0o640)
            self.assertEqual(config.read_text(), old_config)
            self.assertFalse((data / release.FEED / "paper_calibration.py").exists())
            live.side_effect = RuntimeError("effective unit does not match")
            with self.assertRaisesRegex(RuntimeError, "effective unit"):
                release.activate(prefix, sha, {})
            self.assertEqual(original.read_bytes(), b"original program")
            self.assertEqual(config.read_text(), old_config)
            self.assertEqual(private_file.read_bytes(), b"account data")
            self.assertFalse((prefix / "current").is_symlink())
            other = staged.with_name("2" * 40)
            other.mkdir()
            (prefix / "current").symlink_to(other)
            with self.assertRaisesRegex(RuntimeError, "another release is active"):
                release.restore(prefix, backup)

    def test_waits_until_queued_followup_and_running_service_have_both_drained(self):
        queued = b"7 pm861-decision-audit.service start waiting\n"
        jobs = [subprocess.CompletedProcess([], 0, stdout=s) for s in (queued, b"", b"", b"")]
        audit_state = iter(("inactive", "activating", "inactive", "inactive"))
        def state(unit, _):
            return next(audit_state) if unit == "pm861-decision-audit.service" else "inactive"
        with patch.object(release, "sysctl", side_effect=jobs) as calls, patch.object(release, "prop", side_effect=state), \
                patch.object(release.time, "sleep", Mock()):
            release.drain()
        self.assertEqual(calls.call_count, 4)
