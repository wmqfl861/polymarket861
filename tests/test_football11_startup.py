import subprocess
import sys
import textwrap
import unittest
from argparse import ArgumentParser


class Football11StartupTest(unittest.TestCase):
    def test_research_replays_default_to_every_registered_league(self):
        from polymarket861.football11 import register
        from polymarket861.football11.registry import LEAGUES

        parser = ArgumentParser()
        register(parser.add_subparsers())
        window = ["--kickoff-from", "2026-11-30T00:00Z", "--kickoff-until", "2026-12-04T06:25Z",
                  "--as-of", "2026-12-04T06:25Z"]
        for action, flags in (("form-replay", []), ("handicap-replay", []), ("lineup-replay", window),
                              ("lineup-score", [*window, "--labels-as-of", "2026-12-04T06:25Z"])):
            with self.subTest(action=action):
                args = ["football11", action, *flags]
                self.assertEqual(parser.parse_args(args).leagues, list(LEAGUES))
                self.assertEqual(parser.parse_args([*args, "--league", "jap", "kor"]).leagues, ["jap", "kor"])

    def test_observation_registry_defers_historical_model_until_backtest(self):
        program = textwrap.dedent("""
            import argparse
            import sys
            import tempfile
            from unittest.mock import patch
            from polymarket861 import football11

            parser = argparse.ArgumentParser()
            football11.register(parser.add_subparsers())
            for action in ("collect", "lineups", "scan", "status"):
                args = parser.parse_args(["football11", action])
                assert args.func is football11.run
            replay = parser.parse_args(["football11", "backtest", "--archives", "."])
            with tempfile.TemporaryDirectory() as directory:
                with football11.storage.database(directory, write=True):
                    pass
                snapshot = football11.status(directory, leagues=["mls"])
                assert snapshot["fixture_forecasts"] == snapshot["fixture_forecasts_lookahead"] == []
            assert "polymarket861.football11.forecast_team_fits" not in sys.modules
            assert "polymarket861.football11.history" not in sys.modules
            assert "scipy" not in sys.modules
            with patch("polymarket861.football11.history.backtest") as backtest:
                assert replay.func(replay) is backtest.return_value
                backtest.assert_called_once_with(replay)
        """)
        subprocess.run([sys.executable, "-c", program], check=True)
