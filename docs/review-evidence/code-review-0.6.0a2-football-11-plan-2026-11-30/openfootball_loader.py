"""Shared reader for the public-domain OpenFootball files used by the review probes.

Reads football.json season files and Football.TXT season files into one flat
record layout.  Only the standard library is used.  All inputs are treated as
untrusted data: nothing is evaluated, and paths are passed in by the caller.

A record is a dict with:
    league, season, source ("json" | "txt"), path, stage, round, date (ISO or None),
    home, away, has_score (bool), h90, a90 (regulation-time goals or None),
    display (the score exactly as the naive "outside the brackets" rule reads it),
    decided_by ("90" | "aet" | "pen" | None)
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

MONTHS = {m: i + 1 for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}

_DATE = re.compile(
    r"^\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+([A-Z][a-z]{2})\s+(\d{1,2})(?:\s+(\d{4}))?\s*$")
_HEADER_RANGE = re.compile(
    r"^#\s*Date\s+\w{3}\s+([A-Z][a-z]{2})\s+(\d{1,2})(?:\s+(\d{4}))?\s+-\s+\w{3}\s+([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{4})")
_STAGES = re.compile(r"^#\s*Stages\s+(.*)$")
_ROUND = re.compile(r"^\s*[▪»]\s*(.+?)\s*$")
_MATCH = re.compile(
    r"^\s*(?:(\d{1,2}[:.]\d{2})\s+)?(?P<home>\S.*?)\s+v\s+(?P<away>\S.*?)(?:\s{2,}(?P<rest>\S.*))?\s*$")
_SCORE = re.compile(r"(\d+)-(\d+)")


def _parse_txt_score(rest: str | None):
    """Return (has_score, h90, a90, display, decided_by) for the trailing score text."""
    if not rest:
        return False, None, None, None, None
    text = rest.strip()
    outside = re.sub(r"\([^)]*\)", " ", text)
    inside = re.findall(r"\(([^)]*)\)", text)
    outside_scores = _SCORE.findall(outside)
    if not outside_scores:
        return False, None, None, None, None
    display = tuple(int(x) for x in outside_scores[0])
    lowered = text.lower()
    has_pen = "pen" in lowered
    has_aet = "a.e.t" in lowered or "aet" in lowered
    if has_pen or has_aet:
        # "3-2 pen. 1-1 a.e.t. (1-1, 0-1)" / "1-2 a.e.t. (1-1, 0-0)" / "1-0 a.e.t. (0-0)"
        inner_scores = _SCORE.findall(inside[0]) if inside else []
        if inner_scores:
            h90, a90 = (int(x) for x in inner_scores[0])
        else:
            h90 = a90 = None
        return True, h90, a90, display, ("pen" if has_pen else "aet")
    return True, display[0], display[1], display, "90"


def read_txt(path: Path, league: str, season: str):
    records = []
    stage_names: list[str] = []
    start_year = end_year = start_month = None
    current_round = None
    current_date = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip("\n")
        if line.startswith("#"):
            m = _HEADER_RANGE.match(line)
            if m and end_year is None:
                end_year = int(m.group(6))
                start_year = int(m.group(3)) if m.group(3) else end_year
                start_month = MONTHS.get(m.group(1))
            s = _STAGES.match(line)
            if s:
                stage_names = [x.strip() for x in re.findall(r"([A-Za-z][A-Za-z .&/-]*?)\s*\(\d+\)", s.group(1))]
            continue
        if not line.strip() or line.startswith("="):
            continue
        r = _ROUND.match(line)
        if r:
            current_round = r.group(1)
            continue
        d = _DATE.match(line)
        if d:
            month = MONTHS.get(d.group(1))
            day = int(d.group(2))
            if d.group(3):
                year = int(d.group(3))
            elif start_year is not None and start_year != end_year:
                # Cross-year season: months from the opening month onwards belong to the first year.
                year = start_year if month >= start_month else end_year
            else:
                year = end_year
            try:
                current_date = dt.date(year, month, day).isoformat() if (year and month) else None
            except ValueError:
                current_date = None
            continue
        m = _MATCH.match(line)
        if not m:
            continue
        has, h90, a90, display, decided = _parse_txt_score(m.group("rest"))
        rnd = current_round or ""
        stage = "Regular Season"
        low = rnd.lower()
        for name in stage_names:
            if name.lower() != "regular season" and low.startswith(name.lower().split()[0]):
                stage = name
        if any(k in low for k in ("final", "playoff", "play-off", "relegation", "championship", "ecl", "qualif")):
            if stage == "Regular Season":
                stage = rnd.split(",")[0]
        records.append(dict(
            league=league, season=season, source="txt", path=str(path), stage=stage, round=rnd,
            date=current_date, home=m.group("home").strip(), away=m.group("away").strip(),
            has_score=has, h90=h90, a90=a90, display=display, decided_by=decided))
    return records


def read_json(path: Path, league: str, season: str):
    data = json.loads(path.read_text(encoding="utf-8"))
    records = []
    for item in data.get("matches", []):
        score = item.get("score")
        h90 = a90 = None
        has = False
        decided = None
        if isinstance(score, dict):
            ft = score.get("ft")
            if isinstance(ft, list) and len(ft) == 2 and all(isinstance(x, int) and x >= 0 for x in ft):
                h90, a90 = ft
                has = True
                decided = "pen" if score.get("p") else ("aet" if score.get("et") else "90")
        elif isinstance(score, list) and len(score) == 2 and all(isinstance(x, int) and x >= 0 for x in score):
            h90, a90 = score
            has = True
            decided = "90"
        elif isinstance(item.get("score1"), int) and isinstance(item.get("score2"), int):
            h90, a90 = item["score1"], item["score2"]
            has = True
            decided = "90"
        records.append(dict(
            league=league, season=season, source="json", path=str(path),
            stage=item.get("stage") or item.get("group") or "", round=item.get("round") or "",
            date=item.get("date"), home=item.get("team1"), away=item.get("team2"),
            has_score=has, h90=h90, a90=a90, display=(h90, a90) if has else None, decided_by=decided))
    return records
