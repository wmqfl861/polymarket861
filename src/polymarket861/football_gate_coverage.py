"""Fourteen days of prospective football screening, deduplicated by league and native fixture."""

from collections import Counter
from datetime import timedelta

from . import store
from .pregame_evidence import DIMENSIONS, SIDES


class GateCoverage:
    def __init__(self, cutoff):
        self.end = store.instant(cutoff)
        self.start = self.end - timedelta(days=14)
        self.feeds = set()
        self.without_fixture_rows = 0
        self.games = {}
        self.versions = set()

    def add(self, scan):
        archived = store.instant(scan.get("checked_at") or scan.get("as_of") or scan["generated_at"])
        if not self.start <= archived <= self.end:
            return
        stamp = scan.get("football_feed_checked_at")
        rows = scan.get("football_gate_fixtures")
        if not stamp or not isinstance(rows, list):
            self.without_fixture_rows += 1
            return
        received = store.instant(stamp)
        if not self.start <= received <= archived or received in self.feeds:
            return
        self.feeds.add(received)
        for row in rows:
            key = (row["league"], row["fixture_id"])
            kickoff = store.instant(row["kickoff"])
            if not all(isinstance(v, str) and v for v in key) or received >= kickoff:
                continue
            self.versions.add((*key, kickoff))
            measures, blocked, blocked_at_price = self.games.setdefault(key, (set(), set(), set()))
            entered = row.get("price_screen_entered")
            if type(entered) is bool:
                measures.add("price_screen_known")
            if entered is True:
                measures.add("entered_price_screen")
            passed_price = entered is True and row.get("price_strategy_passed") is True
            if passed_price:
                measures.add("passed_price_strategy")
            gate = row.get("decision_review")
            if not isinstance(gate, dict) or type(gate.get("eligible")) is not bool:
                continue
            measures.add("gate_assessed")
            if gate["eligible"]:
                measures.add("passed_evidence_gate")
                if passed_price:
                    measures.add("passed_price_and_evidence_same_scan")
            for reason in gate.get("reasons", ()):
                parts = reason.split(".", 2)
                if len(parts) == 3 and parts[0] in DIMENSIONS and parts[1] in SIDES:
                    dimension = ".".join(parts[:2])
                    blocked.add(dimension)
                    if entered is True:
                        blocked_at_price.add(dimension)

    def report(self):
        counts = Counter(m for measures, _, _ in self.games.values() for m in measures)
        dimensions = [f"{name}.{side}" for name in DIMENSIONS for side in SIDES]
        blocked = Counter(d for _, reasons, _ in self.games.values() for d in reasons)
        blocked_at_price = Counter(d for _, _, reasons in self.games.values() for d in reasons)
        return {"window_start": store.iso(self.start), "window_end": store.iso(self.end),
                "first_measured_feed": store.iso(min(self.feeds)) if self.feeds else None,
                "last_measured_feed": store.iso(max(self.feeds)) if self.feeds else None,
                "distinct_feeds": len(self.feeds), "archives_without_fixture_rows": self.without_fixture_rows,
                "distinct_fixtures": len(self.games), "distinct_scheduled_versions": len(self.versions),
                **{name: counts[name] for name in ("price_screen_known", "entered_price_screen", "passed_price_strategy",
                                                   "gate_assessed", "passed_evidence_gate", "passed_price_and_evidence_same_scan")},
                "blocked_at_least_once": {d: blocked[d] for d in dimensions},
                "blocked_in_price_screen": {d: blocked_at_price[d] for d in dimensions}}
