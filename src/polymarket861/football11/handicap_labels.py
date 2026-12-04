"""Independent ordinary 90-minute finals from registered English Wikipedia club-season match boxes."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo
import zlib

from .. import market_provider
from ..store import instant, iso
from . import fixture_forecasts, lineup_scores, storage

ORIGIN = "https://en.wikipedia.org"
API = "/w/api.php"
LICENSE = "CC BY-SA 4.0"
OPEN = re.compile(r"\{\{\s*football\s*box(?:\s+collapsible)?\s*(?=\|)", re.I)
DELIMITER = re.compile(r"\{\{|\}\}|\[\[|\]\]|\|")
HEADING = re.compile(r"^(={2,6})\s*(.*?)\s*\1\s*$", re.M)
SPECIAL = re.compile(r"\b(?:abandoned|awarded|postponed|cancelled|walkover|extra time|after penalties)\b", re.I)


@dataclass(frozen=True)
class Page:
    id: int
    title: str
    club: str
    aliases: tuple = ()


# Each page ID, title, competition section and local team label was checked on 2026-12-04.
# Only the registered, ordinary regular-season phase is eligible. No live search or guessed page.
PAGES = {
    "nor": (Page(82154158, "2026 Molde FK season", "Molde FK", ("Molde",)),
            Page(82381088, "2026 Viking FK season", "Viking FK", ("Viking",))),
    "por": (Page(83608930, "2026–27 Sporting CP season", "Sporting CP", ("Sporting Clube de Portugal",)),
            Page(83204444, "2026–27 S.L. Benfica season", "Benfica", ("S.L. Benfica", "Sport Lisboa e Benfica"))),
    "scop": (Page(84126152, "2026–27 St Mirren F.C. season", "St Mirren"),
             Page(83355918, "2026–27 Aberdeen F.C. season", "Aberdeen"),
             Page(82933243, "2026–27 Dundee F.C. season", "Dundee FC", ("Dundee",)),
             Page(83222970, "2026–27 Dundee United F.C. season", "Dundee United"),
             Page(83196736, "2026–27 Motherwell F.C. season", "Motherwell"),
             Page(83243458, "2026–27 Celtic F.C. season", "Celtic"),
             Page(83183359, "2026–27 Rangers F.C. season", "Rangers"),
             Page(83196922, "2026–27 Heart of Midlothian F.C. season", "Heart of Midlothian", ("Hearts",))),
}
SECTIONS = {"nor": {"eliteserien"}, "por": {"primeira liga"}, "scop": {"scottish premiership", "premiership"}}


def _club(name):
    return fixture_forecasts._club_key(str(name or "").replace(".", ""))


def _names(text):
    linked = re.fullmatch(r"\[\[([^\[\]|]+)(?:\|([^\[\]|]+))?\]\]", text.strip())
    if linked:
        return {_club(s) for s in linked.groups() if s}
    return {_club(text)} if re.fullmatch(r"[\w.'’ /&-]+", text.strip()) else set()


def _pages(p):
    model = p["model_seal"]
    selected = {_club(model[side]) for side in ("home", "away") if model.get(side)}
    return [pg for pg in PAGES.get(p["league"], ())
            if selected & {_club(n) for n in (pg.club, *pg.aliases)}]


def _params(pg):
    return {"action": "query", "format": "json", "formatversion": 2, "prop": "revisions", "pageids": pg.id,
            "rvprop": "ids|timestamp|content", "rvslots": "main", "rvlimit": 1, "maxage": 0, "smaxage": 0}


def _subject(pg):
    return "handicap-independent:enwiki:" + str(pg.id)


def observe(reader, p):
    """Refresh each relevant registered page at most hourly for a finished-or-due holding."""
    now = instant(reader.clock())
    if now < instant(p["kickoff"]) + timedelta(minutes=90):
        return
    slot = iso(now.replace(minute=0, second=0, microsecond=0))
    for pg in _pages(p):
        if storage.reserve_slot(reader.db, "handicap-independent", str(pg.id), slot):
            reader.get("wiki_score", _subject(pg), API, _params(pg))


def _section(content, league):
    clean = re.sub(r"<!--.*?-->", "", content, flags=re.S)
    headings = list(HEADING.finditer(clean))
    sections = []
    for i, header in enumerate(headings):
        if header[2].strip().casefold() in SECTIONS[league]:
            end = next((h.start() for h in headings[i+1:] if len(h[1]) <= len(header[1])), len(clean))
            sections.append(clean[header.end():end])
    return sections[0] if len(sections) == 1 else ""


def _boxes(section):
    # Split top-level template fields, including compact single-line boxes. Piped links
    # and nested goal/citation templates must never become team, score or round fields.
    for opening in OPEN.finditer(section):
        braces, links, fields, start = 1, 0, {}, opening.end()
        duplicate = False
        for token in DELIMITER.finditer(section, start):
            part = token[0]
            if braces == 1 and not links and part in ("|", "}}"):
                name, sep, value = section[start:token.start()].partition("=")
                if sep:
                    name = name.strip().casefold()
                    duplicate |= name in fields
                    fields[name] = value.strip()
                start = token.end()
            if part == "{{":
                braces += 1
            elif part == "}}":
                braces -= 1
                if not braces:
                    if not duplicate:
                        yield fields
                    break
            elif part == "[[":
                links += 1
            elif part == "]]":
                links -= 1
                if links < 0:
                    break


ZONE_NAMES = {
    "CET": "CET", "CENTRAL EUROPEAN TIME": "CET", "CEST": "CEST", "CENTRAL EUROPEAN SUMMER TIME": "CEST",
    "WET": "WET", "WESTERN EUROPEAN TIME": "WET", "WEST": "WEST", "WESTERN EUROPEAN SUMMER TIME": "WEST",
    "BST": "BST", "BRITISH SUMMER TIME": "BST",
}


def _zone_matches(text, stamp):
    # Both halves of a piped Wiki link can claim a timezone. Check every
    # explicit label in the suffix; unknown text never falls back to local time.
    clean = text.replace("[[", "|").replace("]]", "|").replace("(", "|").replace(")", "|")
    expected_minutes = int(stamp.utcoffset().total_seconds() // 60)
    for part in (s.strip().upper() for s in clean.split("|") if s.strip()):
        if part == stamp.tzinfo.key.upper() or (part in ZONE_NAMES and ZONE_NAMES[part] == stamp.tzname()):
            continue
        if part in ("UTC", "GMT", "Z", "COORDINATED UNIVERSAL TIME", "GREENWICH MEAN TIME"):
            if expected_minutes:
                return False
            continue
        offset = re.fullmatch(r"(?:UTC|GMT)?\s*([+−±-])\s*(?:(\d{2}):?(\d{2})|(\d{1,2}))", part)
        if not offset:
            return False
        hour, minute = int(offset[2] or offset[4]), int(offset[3] or 0)
        if hour > 14 or minute >= 60 or (offset[1] == "±" and (hour or minute)):
            return False
        minutes = (hour * 60 + minute) * (-1 if offset[1] in ("−", "-") else 1)
        if minutes != expected_minutes:
            return False
    return True


def _kickoff(fields, zone):
    clock = re.fullmatch(r"(\d{1,2}:\d{2})(.*)", fields.get("time", ""), re.S)
    if not clock:
        return None
    try:
        local = datetime.strptime(fields.get("date", "") + " " + clock[1], "%d %B %Y %H:%M")
    except ValueError:
        return None
    zone = ZoneInfo(zone)
    stamp = local.replace(tzinfo=zone)
    if stamp.utcoffset() != local.replace(tzinfo=zone, fold=1).utcoffset():
        return None
    return iso(stamp) if _zone_matches(clock[2], stamp) else None


def _report(code, text, rnd):
    links = re.findall(r"https://[^\s\]\[<>|]+", text)
    if len(links) != 1:
        return None
    url = urlsplit(links[0])
    if url.fragment or url.username or url.password:
        return None
    if code == "nor" and url.netloc == "www.nifs.no" and url.path == "/kampfakta.php":
        params = parse_qs(url.query, keep_blank_values=True)
        ident = params.get("matchId", [])
        if (len(ident) == 1 and re.fullmatch(r"[1-9][0-9]+", ident[0]) and params.get("countryId") == ["1"]
                and params.get("tournamentId") == ["5"] and params.get("stageId") == ["700911"]):
            return "nifs/" + ident[0]
    if code == "por" and url.netloc in ("www.ligaportugal.pt", "ligaportugal.pt") and not url.query:
        if re.fullmatch(r"/match/20262027/ligaportugalbetclic/" + str(rnd) + r"/[1-9][0-9]*/?", url.path):
            return "ligaportugal" + url.path.rstrip("/")
    if code == "scop" and not url.query:
        if url.netloc in ("www.bbc.co.uk", "www.bbc.com") and re.fullmatch(r"/sport/football/live/[a-z0-9]+/?", url.path):
            return "bbc" + url.path.rstrip("/")
        if url.netloc in ("spfl.co.uk", "www.spfl.co.uk") and re.fullmatch(r"/league/premiership/results/[0-9]+/?", url.path):
            return "spfl" + url.path.rstrip("/")
    return None


def _sides(pg, game, p):
    page_club = {_club(n) for n in (pg.club, *pg.aliases)}
    sides = {}
    own = []
    for side in ("home", "away"):
        names = {_club(n) for n in (game.get(side), p["model_seal"].get(side)) if n}
        if page_club & names:
            own.append(side)
            names.update(page_club)
        # Only expand alternate registered spellings from this competition.
        for other in PAGES[p["league"]]:
            known = {_club(n) for n in (other.club, *other.aliases)}
            if names & known:
                names.update(known)
        sides[side] = names
    return (sides, own[0]) if len(own) == 1 and not sides["home"] & sides["away"] else (None, None)


def _match(section, pg, p, game, zone):
    names, owner = _sides(pg, game, p)
    if not owner:
        return None
    games = [b for b in _boxes(section) if
             names["home"] & _names(b.get("team1", "")) and names["away"] & _names(b.get("team2", ""))]
    # The regular competition section may include a split or a return fixture. Select by
    # direction, provider round and actual local kickoff, rejecting an ambiguous match.
    matched = [b for b in games if b.get("round") == str(game["round"]) and _kickoff(b, zone) == p["kickoff"]]
    if len(matched) != 1:
        return None
    row = matched[0]
    report = _report(p["league"], row.get("report", ""), game["round"])
    score = re.fullmatch(r"([0-9]{1,2})\s*[-–]\s*([0-9]{1,2})", row.get("score", ""))
    if (not report or not score or row.get("status", "").casefold() not in {"", "ft", "finished", "played"}
            or any(row.get(k) for k in ("penalties", "penaltyscore", "aet", "extra time"))
            or SPECIAL.search(" ".join(row.values()))):
        return None
    home, away = int(score[1]), int(score[2])
    result = "D" if home == away else "W" if (home > away) == (owner == "home") else "L"
    if row.get("result", "").upper() != result:
        return None
    return [home, away], report


def _latest_page(db, pg, p, game, zone, earliest, at):
    from .http import ORIGINS

    matches = db.execute(
        "SELECT r.*,q.method,q.response_headers FROM receipts r "
        "LEFT JOIN receipt_requests q ON q.receipt=r.id WHERE r.source='wiki_score' AND r.subject=? "
        "AND r.received_at>=? AND r.received_at<=? ORDER BY r.received_at,r.id", (_subject(pg), earliest, iso(at)))
    previous, previous_outcome, seen_valid, last = None, None, False, None
    processed, fixture_ids = {}, {}
    for receipt in matches:
        if receipt["state"] != "ok":
            continue
        if (receipt["method"] != "GET" or receipt["http"] != 200
                or receipt["url"] != ORIGINS["wiki_score"] + API + "?" + urlencode(_params(pg))
                or not earliest <= receipt["requested_at"] <= receipt["received_at"]):
            raise ValueError("invalid_independent_score_receipt")
        headers = json.loads(receipt["response_headers"])
        if not market_provider.fresh_observation(market_provider.Reply(
                b"", receipt["requested_at"], receipt["received_at"], headers, receipt["url"])):
            continue
        sha = receipt["sha"]
        if sha not in processed:
            stored = db.execute("SELECT data FROM bodies WHERE sha=?", (sha,)).fetchone()
            if not stored:
                raise ValueError("missing_independent_score_original")
            body = zlib.decompress(stored[0])
            if hashlib.sha256(body).hexdigest() != sha:
                raise ValueError("independent_score_original_digest_mismatch")
            doc = json.loads(body)
            query = doc.get("query") if isinstance(doc, dict) else None
            pages = query.get("pages") if isinstance(query, dict) else None
            if (not isinstance(pages, list) or len(pages) != 1 or not isinstance(pages[0], dict)
                    or pages[0].get("pageid") != pg.id):
                raise ValueError("wrong_independent_page")
            page = pages[0]
            if page.get("missing") or page.get("invalid"):
                processed[sha] = None, None, receipt["received_at"]
            else:
                revisions = page.get("revisions", [])
                if (page.get("ns") != 0 or page.get("title") != pg.title or not isinstance(revisions, list)
                        or len(revisions) != 1 or not isinstance(revisions[0], dict)
                        or type(revisions[0].get("revid")) is not int or revisions[0]["revid"] < 1):
                    raise ValueError("unverified_independent_revision")
                rev = revisions[0]
                slot = rev["slots"]["main"]
                if (not isinstance(slot, dict) or slot.get("contentmodel") != "wikitext"
                        or not isinstance(slot.get("content"), str)):
                    raise ValueError("missing_independent_original")
                published = iso(rev["timestamp"])
                score = _match(_section(slot["content"], p["league"]), pg, p, game, zone) if published >= earliest else None
                processed[sha] = (published, rev["revid"]), score, receipt["received_at"]
        version, outcome, first_known = processed[sha]
        if (version and (version[0] > receipt["received_at"] or (previous and version < previous)
                        or (previous == version and previous_outcome != outcome))):
            raise ValueError("inconsistent_independent_revision")
        if version:
            previous, previous_outcome = version, outcome
        seen_valid |= outcome is not None
        last = None
        if outcome is not None:
            goals, ident = outcome
            if fixture_ids.setdefault(ident.split("/")[0], ident) != ident:
                raise ValueError("independent_source_fixture_id_changed")
            last = {"score90": goals, "source_fixture_id": ident, "sha256": sha, "known_at": first_known,
                    "last_verified_at": receipt["received_at"],
                    "source_published_at": version[0], "page_id": pg.id, "revision": version[1],
                    "title": pg.title, "attribution": "English Wikipedia contributors", "license": LICENSE,
                    "permalink": ORIGIN + "/w/index.php?oldid=" + str(version[1])}
    if last is None and seen_valid:
        raise ValueError("independent_score_withdrawn")
    return last


def witness(db, p, game, at):
    """Verify ordinary, regulation-only final against native peer revisions already received as of at."""
    code = p["league"]
    pages = _pages(p)
    if not pages:
        return None
    _, _, season_id, phase, zone = lineup_scores.LEAGUES[code]
    seal = p["model_seal"]
    earliest = iso(instant(p["kickoff"]) + timedelta(minutes=90))
    if (not zone or game["league"] != code or game["event"] != seal.get("bsd_event_id")
            or game["kickoff"] != p["kickoff"] or game["season_id"] != season_id or game["stage"] != phase
            or game["round"] is None or game["status"] != "finished" or game["replaced_by"] or game.get("group")
            or [str(game[k]) for k in ("home_id", "away_id")] != seal.get("bsd_team_ids")
            or game["extra_time"] is not None or game["shootout"] is not None or not game["score90_candidate"]
            or iso(at) < earliest):
        return None
    results = [r for pg in pages if (r := _latest_page(db, pg, p, game, zone, earliest, at))]
    if not results:
        return None
    by_source = {}
    for row in results:
        family = row["source_fixture_id"].split("/")[0]
        if (row["score90"] != game["score90_candidate"] or
                by_source.setdefault(family, row["source_fixture_id"]) != row["source_fixture_id"]):
            raise ValueError("independent_regulation_score_or_identity_disagrees")
    return {"score90": results[0]["score90"], "sha256": results[0]["sha256"],
            "original_sha256": [r["sha256"] for r in results], "known_at": max(r["known_at"] for r in results),
            "attribution": results}
