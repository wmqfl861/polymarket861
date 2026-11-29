"""Assemble regulation-time league matches for ten of the eleven leagues from OpenFootball.

Only files that exist at the commits pinned by docs/football-11-plan/EVIDENCE.md are read.
K League 1 has no file in those repositories.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import openfootball_loader as ofl

# league -> (kind, relative directory, file code, seasons)
SOURCES = {
    "pt": ("txt", "europe", "portugal", "pt1", ["2018-19", "2019-20", "2020-21", "2021-22", "2022-23", "2023-24", "2024-25", "2025-26"]),
    "nl": ("txt", "europe", "netherlands", "nl1", ["2018-19", "2019-20", "2020-21", "2021-22", "2022-23", "2023-24", "2024-25", "2025-26"]),
    "sco": ("txt", "europe", "scotland", "sco1", ["2018-19", "2019-20", "2020-21", "2023-24", "2024-25"]),
    "dk": ("txt", "europe", "denmark", "dk1", ["2023-24", "2024-25"]),
    "no": ("txt", "europe", "norway", "no1", ["2023", "2024", "2025"]),
    "jp": ("txt", "world", "asia/japan", "jp1", ["2019", "2020", "2021", "2022", "2023", "2024", "2025"]),
    "mls": ("txt", "world", "north-america/major-league-soccer", "mls", [str(y) for y in range(2015, 2026)]),
    "au": ("txt", "world", "pacific/australia", "au1", ["2018-19", "2019-20", "2020-21", "2021-22", "2022-23", "2023-24", "2024-25"]),
    "be": ("json", "football.json", "", "be.1", ["2018-19", "2019-20", "2020-21", "2024-25", "2025-26"]),
    "br": ("json", "football.json", "", "br.1", ["2019", "2020", "2025", "2026"]),
}
LEAGUE_NAMES = {"pt": "葡超", "nl": "荷甲", "sco": "苏超", "dk": "丹超", "no": "挪超", "jp": "日本 J1",
                "mls": "MLS", "au": "澳超", "be": "比甲", "br": "巴甲", "kr": "韩国 K1"}
KNOCKOUT_WORDS = ("final", "playoff", "play-off", "is back", "ecl", "qualif", "semi", "elimination")


def load(league: str, roots: dict[str, Path]):
    kind, repo, sub, code, seasons = SOURCES[league]
    rows = []
    for season in seasons:
        if kind == "txt":
            path = roots[repo] / sub / f"{season}_{code}.txt"
            recs = ofl.read_txt(path, league, season)
        else:
            path = roots[repo] / season / f"{code}.json"
            recs = ofl.read_json(path, league, season)
        for r in recs:
            if not r["has_score"] or r["h90"] is None or not r["date"]:
                continue
            label = f'{r["stage"]} {r["round"]}'.lower()
            knockout = any(w in label for w in KNOCKOUT_WORDS)
            if league in ("mls", "au") and (knockout or r["stage"] != "Regular Season"):
                continue
            if league == "dk" and "ecl" in label:
                continue
            if r["decided_by"] != "90":
                continue
            rows.append(dict(league=league, season=season, date=dt.date.fromisoformat(r["date"]),
                             stage=r["stage"], round=r["round"], home=r["home"], away=r["away"],
                             h=int(r["h90"]), a=int(r["a90"])))
    rows.sort(key=lambda m: (m["date"], m["home"]))
    return rows
