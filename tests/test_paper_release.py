"""Exercise the research cutover transaction without touching live files, account state or systemd."""
from contextlib import ExitStack, nullcontext, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import venv


if sys.platform != "linux":
    raise unittest.SkipTest("the release installer targets Linux systemd")

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("paper_release", root / "deploy/paper-automation/release/install.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
PROFILE = Path("reports/research/five-league-win-profile.json")
PIN = "d15d7d6e6525b68ad113cdeafdf5fbfaf25bcfd941051bad3754aca6dadae9ea"


def staged_profile(staged):
    environment = staged / "venv"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    installed = environment / "lib" / version / "site-packages/polymarket861"
    shutil.copytree(root / "src/polymarket861", installed, ignore=shutil.ignore_patterns("__pycache__"))
    profile = staged / PROFILE
    profile.parent.mkdir(parents=True)
    shutil.copyfile(root / PROFILE, profile)
    return profile


def shadow_settings():
    return ("SHADOW_STATE=/kept-state\nEPL_DATABASE=/kept-db\nDOMESTIC_ROOT=/kept-root\n"
            f"SHADOW_PROFILE_SHA256={PIN}\n")


class PaperRelease(unittest.TestCase):
    def test_operator_scan_uses_the_audit_release_for_the_script_and_evidence_module(self):
        paper = root / release.PAPER
        unit = (paper / "systemd/system/pm861-decision-audit.service").read_text()
        command = next(line.removeprefix("ExecStart=").split() for line in unit.splitlines()
                       if line.startswith("ExecStart="))
        current = Path(command[0]).parents[2]
        with TemporaryDirectory() as scratch:
            tmp = Path(scratch)
            staged = tmp / "release"
            staged_profile(staged)
            script = staged / Path(command[2]).relative_to(current)
            script.parent.mkdir(parents=True)
            script.write_text(
                "import json, sys\nfrom polymarket861 import pregame_evidence as evidence\n"
                "gate = evidence.evaluate(None, sport='nba', game_id=None, kickoff=None, home=None, "
                "away=None, seal=None, now=None)\n"
                "print(json.dumps([__file__, sys.prefix, evidence.__file__, gate, sys.argv[1:]]))\n")
            # Resolve the service's current link once. A second lookup during the same scan fails.
            link = tmp / "current"
            resolver = tmp / "realpath"
            resolver.write_text('#!/bin/sh\nset -eu\nfor arg do last=$arg; done\n'
                                '[ "$last" = "$EXPECTED_CURRENT" ]\n/usr/bin/realpath -e "$TEST_CURRENT"\n'
                                'unlink "$TEST_CURRENT"\n')
            resolver.chmod(0o755)
            (tmp / "polymarket861.py").write_text("raise RuntimeError('wrong package on PYTHONPATH')")
            env = dict(os.environ, PATH=str(tmp) + os.pathsep + os.defpath, PYTHONPATH=str(tmp),
                       EXPECTED_CURRENT=str(current), TEST_CURRENT=str(link))
            for args in ([], ["--odds-detail"], ["--nba-feed", "file with spaces.json"]):
                with self.subTest(args=args):
                    link.symlink_to(staged)
                    reply = subprocess.check_output([paper / "research/pm861-research-scan", *args], env=env)
                    entry, prefix, module, gate, forwarded = json.loads(reply)
                    self.assertEqual(Path(entry), script)
                    self.assertEqual(Path(prefix), staged / "venv")
                    self.assertTrue(Path(module).is_relative_to(staged / "venv"))
                    self.assertIn("decision_sha256", gate)
                    self.assertFalse(gate["eligible"])
                    if "--nba-feed" in args:
                        self.assertEqual(forwarded, args)
                    else:
                        self.assertEqual(forwarded[::2][:3], ["--football-feed", "--football-account", "--nba-feed"])
                        self.assertEqual(forwarded[6:], args)

    def test_frozen_json_pin_accepts_whitespace_and_key_order_but_rejects_new_value(self):
        with TemporaryDirectory() as scratch:
            top = Path(scratch)
            profile = staged_profile(top)
            config = top / "active.env"
            config.write_text(shadow_settings())
            with patch.object(release, "ENVFILE", config):
                expected = release.env_for_current(top, top / "current")
                original = json.loads(profile.read_bytes())
                self.assertNotEqual(release.digest(profile.read_bytes()), PIN)
                profile.write_text(json.dumps(dict(reversed(list(original.items()))), separators=(",", ":")))
                self.assertEqual(release.env_for_current(top, top / "current"), expected)
                original["profile"]["slope"] += 0.01
                profile.write_text(json.dumps(original))
                with self.assertRaisesRegex(RuntimeError, "shadow profile changed"):
                    release.env_for_current(top, top / "current")

    def test_switch_and_restore_private_programs_then_recover_from_rejected_check(self):
        with TemporaryDirectory() as scratch, ExitStack() as stack:
            top = Path(scratch)
            data, etc, config = top / "data", top / "units", top / "shadow.env"
            for key, value in {"DATA": data, "ETC": etc, "ENVFILE": config}.items():
                stack.enter_context(patch.object(release, key, value))
            for name in ("check_tree", "verify_stage", "drain", "pause", "resume"):
                stack.enter_context(patch.object(release, name))
            systemctl = stack.enter_context(patch.object(release, "sysctl"))
            stack.enter_context(patch.object(release, "service_user", new=nullcontext))
            stack.enter_context(patch.object(release, "prop", return_value="active"))
            previous_timers = {t: {"active": True, "enabled": True} for t in release.TIMERS}
            previous_timers[release.SHADOW + ".timer"] = {"active": False, "enabled": False}
            stack.enter_context(patch.object(release, "previous_timers", return_value=previous_timers))
            stack.enter_context(patch.object(release, "OBSOLETE", {
                name: release.digest(b"legacy override") for name in release.OBSOLETE}))
            ledger = stack.enter_context(patch.object(release, "ledger"))
            live = stack.enter_context(patch.object(release, "check_live"))
            stack.enter_context(redirect_stdout(io.StringIO()))
            prefix = top / "program"
            sha = "1" * 40
            staged = prefix / "releases" / sha
            staged_profile(staged)
            old_config = shadow_settings()
            config.write_text(old_config)
            for path in release.paths():
                path.parent.mkdir(parents=True, exist_ok=True)
            for name in release.OBSOLETE:
                (etc / name).write_bytes(b"legacy override")
            (etc / (release.SHADOW + ".service")).write_bytes(b"legacy service")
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
            systemctl.assert_any_call("disable", release.SHADOW + ".timer")
            self.assertFalse((etc / (release.SHADOW + ".timer")).exists())
            self.assertEqual((etc / (release.SHADOW + ".service")).read_bytes(), b"legacy service")
            self.assertTrue(all((etc / name).read_bytes() == b"legacy override" for name in release.OBSOLETE))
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
