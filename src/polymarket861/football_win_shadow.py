"""Freeze or record the registered five-league research arm against native T-60 seals."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from . import football, football_model, football_win_study as study
from . import league_registry, league_study, pipeline, result_pairings, store
from .big5_market import NEW_LEAGUES
from .football_win_calibration import calibrate_matrix, forward_slope_test


SEASON = "2026-27"
END = "2027-08-01T00:00:00.000000Z"
FORMAT = "football-win-shadow-2026-27-v1"
LEAGUES = tuple(sorted(league_registry.PROFILES))


@dataclass(frozen=True)
class TrainingRow:
    fixture: football.Fixture
    cutoff: datetime
    model: str
    input_sha256: str
    probabilities: dict


def freeze_profile(history, report, paired):
    if (report["registration_commit"] != study.REGISTRATION or report["protocol"] != study.PROTOCOL
            or report["paired_sha256"] != store.digest(paired)
            or study.disposition(report["pooled"], report["by_season"][study.TARGETS[-1]])["decision"]
            != "eligible_for_prospective_shadow"):
        raise ValueError("a matching eligible historical comparison is required")
    with TemporaryDirectory() as tmp:
        source = Path(tmp)
        manifest = league_study._snapshot(history, source, LEAGUES)
        if manifest != report["inputs"]:
            raise ValueError("historical inputs do not match the study")
        fixtures = {f.fixture_id: f for code in LEAGUES
                    for f in football.load_fixtures(source, archive_lag_hours=24, league=code)}
    rows = []
    for r in paired:
        f = fixtures[r["fixture_id"]]
        if f.season != r["season"] or (f.home_goals, f.away_goals) != tuple(r["goals"]):
            raise ValueError("paired forecast differs from pinned fixture")
        rows.append(TrainingRow(f, store.instant(r["cutoff"]), r["model"], r["baseline_input_sha256"],
                                r["baseline"]["probabilities"]))
    return {"format": FORMAT, "study_sha256": store.digest(report), "paired_sha256": report["paired_sha256"],
            "protocol_commit": study.REGISTRATION, "end_at": END, "profile": study.freeze(rows, SEASON)}


def _source_paths(primary_db, domestic_root):
    paths = {code: domestic_root / code / "runtime.sqlite3" for code in NEW_LEAGUES}
    primary, = set(LEAGUES).difference(paths)
    paths[primary] = primary_db
    return paths


def _seals(db, league, registered, checked, *, elapsed=False):
    now = store.instant(checked)
    # Native T-60 seals can arrive in the five minutes before the deadline.
    first = store.instant(registered) + timedelta(hours=1) if elapsed else now + timedelta(hours=1)
    last = now + timedelta(minutes=60 if elapsed else 65)
    clocks = (store.iso(first), store.iso(min(last, store.instant(END))), registered, checked)
    if league not in NEW_LEAGUES:
        for row in db.execute(
            "SELECT * FROM forecast_seals WHERE horizon='T-60m' AND (mode='technical' OR (? AND mode='formal')) "
            "AND kickoff BETWEEN ? AND ? AND sealed_at BETWEEN ? AND ?", (elapsed, *clocks),
        ):
            base = pipeline._verified_seal(row)
            if base["purpose"] == "main" and base["model_version"].split("@")[0] == "B1":
                yield row["digest"], row["sealed_at"], base["input_cutoff"], base
    else:
        for row in db.execute(
            "SELECT fixture,kickoff,sealed,digest,payload FROM domestic_jobs WHERE horizon='T-60m' "
            "AND revision='' AND kickoff BETWEEN ? AND ? AND sealed BETWEEN ? AND ?", clocks,
        ):
            body = json.loads(row["payload"])
            base = body["baseline"]
            if (store.digest(body) != row["digest"] or body["horizon"] != "T-60m" or body["mode"] != "technical"
                    or body["fixture"]["league"] != league or base["league"] != league
                    or any(body["fixture"][k] != base[k] for k in ("fixture_id", "kickoff", "season"))
                    or row["fixture"] != base["fixture_id"] or row["kickoff"] != base["kickoff"]
                    or body["input_cutoff"] != base["cutoff"]
                    or store.instant(body["deadline"]) != store.instant(base["kickoff"]) - timedelta(hours=1)):
                raise ValueError("invalid domestic T-60 seal binding")
            yield row["digest"], row["sealed"], body["input_cutoff"], base


def _pair(league, profile, seal, registered, recorded):
    digest, sealed, cutoff, base = seal
    kickoff = store.instant(base["kickoff"])
    deadline = kickoff - timedelta(hours=1)
    if not (store.instant(registered) <= store.instant(cutoff) <= store.instant(sealed)
            <= store.instant(recorded) <= deadline < kickoff < store.instant(END)):
        return None
    if base["season"] != SEASON or base["model"] not in ("B0", "B1"):
        return None
    if not base["fixture_id"].startswith(f"{league}/{SEASON}/"):
        raise ValueError("forecast league or season differs from its fixture")
    if store.instant(base["evidence"]["latest_result_available_at"]) > store.instant(cutoff):
        raise ValueError("future training result in native forecast")
    original = base["probabilities"]
    computed, _ = football_model.probabilities(base["matrix"], ())
    if any(not math.isclose(original[k], p, abs_tol=1e-10, rel_tol=0) for k, p in computed.items()):
        raise ValueError("native probabilities differ from archived score matrix")
    adjusted = original
    if base["model"] == "B1":
        adjusted, _ = football_model.probabilities(calibrate_matrix(base["matrix"], profile["slope"]), ())
    return {"league": league, "fixture_id": base["fixture_id"], "season": SEASON, "kickoff": store.iso(kickoff),
            "input_cutoff": cutoff, "baseline_sealed": sealed, "model": base["model"], "source_sha256": digest,
            "training_sha256": base["evidence"]["input_sha256"], "baseline": original, "candidate": adjusted}


def collect(state, primary_db, domestic_root, profile, expected_digest, *, clock=store.now_utc):
    profile_digest = store.digest(profile)
    if (expected_digest != profile_digest or profile["format"] != FORMAT or profile["end_at"] != END
            or profile["protocol_commit"] != study.REGISTRATION or profile["profile"]["season"] != SEASON):
        raise ValueError("incorrect prospective research profile")
    state.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(state / "win-calibration-shadow.sqlite3")) as out:
        out.executescript("""
            CREATE TABLE IF NOT EXISTS registration(
                id INTEGER PRIMARY KEY CHECK(id=1), registered TEXT NOT NULL, digest TEXT NOT NULL, profile TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS pairs(league TEXT NOT NULL, fixture TEXT NOT NULL, kickoff TEXT NOT NULL,
                recorded TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(league,fixture,kickoff));
        """)
        with out:
            out.execute("INSERT OR IGNORE INTO registration VALUES(1,?,?,?)",
                        (clock(), profile_digest, store.canonical(profile)))
        registered, pinned, original = out.execute("SELECT registered,digest,profile FROM registration").fetchone()
        if pinned != profile_digest or store.digest(json.loads(original)) != pinned:
            raise ValueError("state already registered with a different or damaged profile")
        checked = clock()
        seen, inserted, errors = {}, {}, {}
        for league, path in _source_paths(primary_db, domestic_root).items():
            seen[league] = inserted[league] = 0
            try:
                with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as src:
                    src.row_factory = sqlite3.Row
                    for seal in _seals(src, league, registered, checked):
                        seen[league] += 1
                        pair = _pair(league, profile["profile"], seal, registered, clock())
                        if pair is None:
                            continue
                        # Take the final timestamp inside the write lock after computing both forecasts.
                        with out:
                            out.execute("BEGIN IMMEDIATE")
                            recorded = clock()
                            if not store.instant(seal[1]) <= store.instant(recorded) <= store.instant(pair["kickoff"]) - timedelta(hours=1):
                                continue
                            pair.update(recorded_at=recorded, profile_sha256=pinned)
                            inserted[league] += out.execute("INSERT OR IGNORE INTO pairs VALUES(?,?,?,?,?,?)",
                                (league, pair["fixture_id"], pair["kickoff"], recorded, store.digest(pair),
                                 store.canonical(pair))).rowcount
            except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
                errors[league] = str(exc)
        counts = dict(out.execute("SELECT league,count(*) FROM pairs GROUP BY league"))
    status = "end_of_window" if checked >= END else "observing"
    return {"status": "source_error" if errors else status, "registered_at": registered,
            "checked_at": checked, "profile_sha256": pinned, "native_seals_in_window": seen,
            "new_pairs": inserted, "total_by_league": {c: counts.get(c, 0) for c in LEAGUES}, "errors": errors}


def _outcomes(db, league):
    if league not in NEW_LEAGUES:
        return {(r["fixture_id"], r["kickoff"]): (r["home_goals"], r["away_goals"])
                for r in store.eligible_fixture_rows(db, season=SEASON)
                if r["result_source"] == result_pairings.SOURCE and r["home_goals"] is not None
                and (r["result_kickoff"] or r["kickoff"]) == r["kickoff"]}
    outcomes = {}
    for row in db.execute("SELECT * FROM domestic_result_heads WHERE complete=1"):
        record = json.loads(row["record"])
        if record.get("grade") in football.RECEIPT_GRADES and record.get("received") == row["result_at"]:
            if isinstance(record.get("score"), list) and store.valid_score(record["score"]):
                outcomes[(row["fixture"], row["kickoff"])] = record["score"]
    return outcomes


def review(state, primary_db, domestic_root, *, clock=store.now_utc):
    checked = clock()
    finished = store.instant(checked) >= store.instant(END)
    with closing(sqlite3.connect((state / "win-calibration-shadow.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        registered, pinned, original = db.execute("SELECT registered,digest,profile FROM registration").fetchone()
        if store.digest(json.loads(original)) != pinned:
            raise ValueError("damaged registered research profile")
        pairs = defaultdict(dict)
        for league, fixture, kickoff, recorded, digest, raw in db.execute("SELECT * FROM pairs"):
            pair = json.loads(raw)
            if (store.digest(pair) != digest or pair["profile_sha256"] != pinned or pair["recorded_at"] != recorded
                    or (pair["league"], pair["fixture_id"], pair["kickoff"]) != (league, fixture, kickoff)
                    or not store.instant(registered) <= store.instant(pair["input_cutoff"]) <= store.instant(pair["baseline_sealed"])
                    <= store.instant(recorded) <= store.instant(kickoff) - timedelta(hours=1)):
                raise ValueError("damaged paired observation")
            pairs[league][(fixture, kickoff)] = pair
    coverage, scored = {}, []
    for league, path in _source_paths(primary_db, domestic_root).items():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as src:
            src.row_factory = sqlite3.Row
            # Every eligible fixture/kickoff is one opportunity. A formal-only seal
            # is visible in the denominator, but only a registered technical seal can pair.
            sources = defaultdict(set)
            for digest, sealed, cutoff, base in _seals(src, league, registered, checked, elapsed=True):
                kickoff = store.instant(base["kickoff"])
                if (base["season"] == SEASON and base["model"] in ("B1", "B0") and kickoff < store.instant(END)
                        and store.instant(registered) <= store.instant(cutoff) <= store.instant(sealed)
                        <= kickoff - timedelta(hours=1)):
                    digests = sources[(base["fixture_id"], store.iso(kickoff))]
                    if base.get("mode") != "formal":
                        digests.add(digest)
            matched = [pair for key, pair in pairs[league].items()
                       if pair["source_sha256"] in sources.get(key, ())]
            coverage[league] = {"elapsed_native_seals": len(sources), "paired": len(matched),
                                "missing_pairs": len(sources) - len(matched)}
            if league not in NEW_LEAGUES:
                coverage[league]["formal_only"] = sum(not digests for digests in sources.values())
            if finished and matched:
                outcomes = _outcomes(src, league)
                for pair in matched:
                    goals = outcomes.get((pair["fixture_id"], pair["kickoff"]))
                    if goals is None:
                        continue
                    row = dict(pair, goals=goals)
                    for arm in ("baseline", "candidate"):
                        p = pair[arm]
                        score = football_model.score_probabilities(p, *goals)
                        row[arm] = {"probabilities": p, "losses": score["losses"], "composite": score["score"],
                                    "result_log_loss": score["log_losses"]["result"]}
                    scored.append(row)
            if finished:
                coverage[league]["with_current_result"] = sum(r["league"] == league for r in scored)
    return {"registered_at": registered, "checked_at": checked, "profile_sha256": pinned, "coverage": coverage,
            "status": "end_of_window" if finished else "observing",
            "matched_results": study.summarize(scored) if scored else None,
            "conditional_slope": forward_slope_test(scored) if finished else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("freeze")
    for name in ("history", "report", "pairs", "output"):
        build.add_argument(name, type=Path)
    tick = commands.add_parser("collect")
    for name in ("state", "primary_db", "domestic_root", "profile"):
        tick.add_argument(name, type=Path)
    tick.add_argument("--profile-sha256", required=True)
    status = commands.add_parser("review")
    for name in ("state", "primary_db", "domestic_root"):
        status.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.action == "freeze":
        result = freeze_profile(args.history, json.loads(args.report.read_bytes()), json.loads(args.pairs.read_bytes()))
        football._write_json(args.output, result)
        print(json.dumps({"profile_sha256": store.digest(result), **result}))
        return 0
    if args.action == "review":
        print(json.dumps(review(args.state, args.primary_db, args.domestic_root)))
        return 0
    result = collect(args.state, args.primary_db, args.domestic_root, json.loads(args.profile.read_bytes()), args.profile_sha256)
    print(json.dumps(result))
    return int(bool(result["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
