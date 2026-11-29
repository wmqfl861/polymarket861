"""Recount the OpenFootball figures quoted in docs/football-11-plan/EVIDENCE.md section 3.

Usage:
    python3 -I probe_openfootball_recount.py FOOTBALL_JSON_DIR WORLD_DIR EUROPE_DIR > outputs/probe-openfootball-recount.json

The three directories are clones of openfootball/football.json, openfootball/world and
openfootball/europe checked out at the commits the plan pins.  The script also lists what
else those same commits hold for the eleven leagues, and how many matches carry a score
"outside the brackets" that is not the regulation-time score.
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import openfootball_loader as ofl  # noqa: E402


def head(path: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    except Exception:  # pragma: no cover - evidence only
        return "unknown"


def summarise(records):
    scored = [r for r in records if r["has_score"]]
    teams = sorted({r["home"] for r in records} | {r["away"] for r in records})
    stages = Counter(r["stage"] for r in records)
    not_regulation = [r for r in scored if r["decided_by"] in ("aet", "pen")]
    wrong_if_naive = [r for r in not_regulation if r["display"] != (r["h90"], r["a90"])]
    return dict(
        listed=len(records), with_score=len(scored), teams=len(teams),
        stages=dict(stages),
        decided_after_90=len(not_regulation),
        naive_outside_bracket_score_is_not_90min=len(wrong_if_naive),
        examples=[f'{r["date"]} {r["home"]} v {r["away"]}: outside={r["display"]} regulation={(r["h90"], r["a90"])} {r["decided_by"]}'
                  for r in wrong_if_naive[:6]],
        team_names=teams if len(teams) <= 32 else None,
    )


def main(fj: Path, world: Path, europe: Path):
    out = {"commits": {"football.json": head(fj), "world": head(world), "europe": head(europe)}, "plan_quoted": {}, "also_present_at_same_commits": {}}

    quoted_json = {
        "2025-26": {"pt.1": "306/306", "nl.1": "305/306", "sco.1": "63/198", "be.1": "104/240"},
        "2024-25": {"pt.1": "306/306", "nl.1": "306/306", "sco.1": "228/228", "be.1": "313/313"},
        "2025": {"br.1": "380/380", "jp.1": "136/380", "mls": "164/510"},
    }
    for season, leagues in quoted_json.items():
        for code, quoted in leagues.items():
            path = fj / season / f"{code}.json"
            s = summarise(ofl.read_json(path, code, season))
            s["plan_says"] = quoted
            s["recount"] = f'{s["with_score"]}/{s["listed"]}'
            s["agrees"] = s["recount"] == quoted
            out["plan_quoted"][f"football.json {season} {code}"] = s

    quoted_txt = [
        (world / "pacific/australia", "au1", ["2018-19", "2019-20", "2020-21", "2021-22", "2022-23", "2023-24", "2024-25"],
         ["140/140", "148/148", "161/161", "163/163", "163/163", "169/169", "169/176"]),
        (europe / "denmark", "dk1", ["2023-24", "2024-25"], ["193/193", "192/193"]),
        (europe / "norway", "no1", ["2023", "2024", "2025"], ["240/240", "240/240", "44/240"]),
    ]
    for base, code, seasons, quoted in quoted_txt:
        for season, q in zip(seasons, quoted):
            path = base / f"{season}_{code}.txt"
            s = summarise(ofl.read_txt(path, code, season))
            s["plan_says"] = q
            s["recount"] = f'{s["with_score"]}/{s["listed"]}'
            s["agrees"] = s["recount"] == q
            out["plan_quoted"][f"txt {code} {season}"] = s

    # What else is in the very same commits for the eleven leagues.
    extra = {
        "jp1 (world/asia/japan)": (world / "asia/japan", "jp1"),
        "mls (world/north-america/major-league-soccer)": (world / "north-america/major-league-soccer", "mls"),
        "nl1 (europe/netherlands)": (europe / "netherlands", "nl1"),
        "pt1 (europe/portugal)": (europe / "portugal", "pt1"),
        "sco1 (europe/scotland)": (europe / "scotland", "sco1"),
    }
    for label, (base, code) in extra.items():
        rows = {}
        for path in sorted(base.glob(f"*_{code}.txt")):
            season = path.name.split("_")[0]
            s = summarise(ofl.read_txt(path, code, season))
            rows[season] = dict(recount=f'{s["with_score"]}/{s["listed"]}', teams=s["teams"], stages=s["stages"],
                                decided_after_90=s["decided_after_90"],
                                naive_outside_bracket_score_is_not_90min=s["naive_outside_bracket_score_is_not_90min"],
                                examples=s["examples"][:3])
        out["also_present_at_same_commits"][label] = rows
    for code in ["pt.1", "nl.1", "sco.1", "be.1", "br.1", "jp.1", "mls", "au.1"]:
        rows = {}
        for path in sorted(fj.glob(f"*/{code}.json")):
            season = path.parent.name
            s = summarise(ofl.read_json(path, code, season))
            rows[season] = f'{s["with_score"]}/{s["listed"]} teams={s["teams"]}'
        out["also_present_at_same_commits"][f"football.json {code}"] = rows
    json.dump(out, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
