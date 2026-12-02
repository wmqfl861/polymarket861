import subprocess
import sys
import textwrap
import unittest


class Football11StartupTest(unittest.TestCase):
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
