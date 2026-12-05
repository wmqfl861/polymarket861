"""Match NBA team news leads from the GDELT GKG metadata index (no article downloads)."""
import base64
from collections import defaultdict
from datetime import UTC, datetime, timedelta
import hashlib
import io
import json
import re
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile

from polymarket861 import context_feeds, league_press, market_provider as api, store

# A claim in a news index only requests review. It never establishes an injury or clears a player.
TOPICS = {
    "availability": re.compile(r"\b(?:injur\w*|ruled out|out indefinitely|withdraw\w*|scratch(?:ed)?|"
                                r"suspend\w*|suspension|questionable|doubtful|ineligible)\b"),
    "player_form": re.compile(r"\b(?:minutes? (?:restriction|limit)|limited minutes|return to play|"
                              r"returned to practice|rotation|starting (?:five|five man|lineup))\b"),
    "team_news": re.compile(r"\b(?:interim (?:head )?coach|head coach|coaching (?:change|duties)|trade[ds]?|"
                            r"waiv(?:ed|er)|recalled|sign(?:ed|s)? (?:free agent|rookie)|"
                            r"flight delay|travel (?:delay|disruption)|postponed|relocated)\b"),
}
OTHER_SCOPE = re.compile(r"\b(?:wnba|ncaa|g league|danc(?:e|ers)|summer league|high school|throwback|redraft)\b")
GKG_BUCKET = "https://storage.googleapis.com/data.gdeltproject.org/gdeltv2/"
GKG_METADATA = "https://storage.googleapis.com/storage/v1/b/data.gdeltproject.org/o/gdeltv2%2F"


def leads(raw, edition, clubs):
    names = {re.sub(r"[^a-z0-9]+", " ", name.casefold()).strip(): abbr for name, abbr in clubs.items()}
    if "LAC" in names.values():
        names.update({"la clippers": "LAC", "los angeles clippers": "LAC"})
    matched, seen = {}, 0
    with ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if len(members) != 1 or members[0].filename != edition + ".gkg.csv" or members[0].file_size > 128 * 1024 * 1024:
            raise ValueError("unverified GKG archive member")
        with archive.open(members[0]) as stream:
            for line in stream:
                if len(line) > 1_048_576:
                    continue
                fields = line.decode("utf-8", errors="replace").rstrip("\r\n").split("\t")
                if len(fields) < 15 or fields[2] != "1" or fields[1] != edition:
                    continue
                seen += 1
                try:
                    url = context_feeds._article_url(fields[4])
                except ValueError:
                    continue
                if len(url) > 2048:
                    continue
                parts = urlsplit(url)
                title = league_press._title(fields) or ""
                text = re.sub(r"[^a-z0-9]+", " ", (unquote(parts.path) + " " + title).casefold())
                if OTHER_SCOPE.search(text):
                    continue
                topics = [k for k, pattern in TOPICS.items() if pattern.search(text)]
                if not topics:
                    continue
                entities = {o.strip().casefold() for o in fields[13].split(";")}
                for label, team in names.items():
                    if (" " + label + " " not in " " + text + " "
                            and not (label in entities and (" nba " in text or " basketball " in text))):
                        continue
                    # A revision to the indexed title or topics needs its own review even at the same URL.
                    key = hashlib.sha256(store.canonical([url, title, topics]).encode()).hexdigest()
                    matched[team, key] = {"url": url, "topics": topics}
    return seen, matched


def latest_available(get, clock):
    latest, size, expected = league_press._manifest(get)
    now = clock()
    if latest > now:
        # A manifest can advertise the next quarter early. Select the preceding edition using its own bucket receipt.
        latest -= timedelta(minutes=15)
        filename = latest.strftime("%Y%m%d%H%M%S") + ".gkg.csv.zip"
        meta = json.loads(get(GKG_METADATA + filename + "?fields=name,size,md5Hash", timeout=10).body)
        if (not isinstance(meta, dict) or meta.get("name") != "gdeltv2/" + filename
                or not re.fullmatch(r"[0-9]{1,8}", str(meta.get("size", "")))
                or not isinstance(meta.get("md5Hash"), str)):
            raise ValueError("invalid GDELT object metadata")
        size = int(meta["size"])
        expected = base64.b64decode(meta["md5Hash"], validate=True).hex()
        if not 0 < size <= 20*1024*1024 or len(expected) != 32:
            raise ValueError("invalid GDELT object checksum or size")
    if not timedelta(0) <= now - latest <= timedelta(minutes=90):
        raise ValueError("current GKG edition is not fresh")
    return latest, size, expected


def update(db, clubs, *, get=api.get, clock=lambda: datetime.now(UTC)):
    """Fetch at most one shared current edition; never infer exhaustive news coverage from silence."""
    db.executescript("""
        CREATE TABLE IF NOT EXISTS nba_news_editions(
          edition TEXT, teams TEXT, sha TEXT NOT NULL, received TEXT NOT NULL, rows INTEGER NOT NULL,
          PRIMARY KEY(edition,teams));
        CREATE TABLE IF NOT EXISTS nba_news_leads(
          edition TEXT, team TEXT, key TEXT, received TEXT NOT NULL, sha TEXT NOT NULL, item TEXT NOT NULL,
          PRIMARY KEY(edition,team,key));
        CREATE TABLE IF NOT EXISTS nba_news_run(id INTEGER PRIMARY KEY CHECK(id=1), checked TEXT, result TEXT);
    """)
    if not clubs:
        return {"state": "no_fixtures", "credit": league_press.CREDIT}
    now = clock()
    prior = db.execute("SELECT checked,result FROM nba_news_run WHERE id=1").fetchone()
    names_sha = hashlib.sha256(store.canonical(clubs).encode()).hexdigest()
    previous = {}
    if prior:
        previous = json.loads(prior[1])
        if (previous.get("teams_sha256") == names_sha
                and timedelta(0) <= now - store.instant(prior[0]) < timedelta(minutes=5)):
            return previous
    result = {"state": "unavailable", "teams_sha256": names_sha, "credit": league_press.CREDIT}
    try:
        latest, size, advertised = latest_available(get, clock)
        edition = latest.strftime("%Y%m%d%H%M%S")
        old = db.execute("SELECT sha,received,rows FROM nba_news_editions WHERE edition=? AND teams=?",
                         (edition, names_sha)).fetchone()
        if old and previous.get("edition") == edition and previous.get("advertised_md5") == advertised and previous.get("sha256") == old[0]:
            digest, received, count = old
        else:
            filename = edition + ".gkg.csv.zip"
            try:
                reply = get(league_press.BASE + filename, timeout=10)
            except OSError:
                # The GDELT public bucket often has the edition before its front-end cache.
                reply = get(GKG_BUCKET + filename, timeout=14)
            received = store.iso(reply.received_at)
            if (len(reply.body) != size or hashlib.md5(reply.body, usedforsecurity=False).hexdigest() != advertised
                    or not latest <= store.instant(received) <= clock()):
                raise ValueError("GKG edition receipt or checksum mismatch")
            digest = hashlib.sha256(reply.body).hexdigest()
            count, rows = leads(reply.body, edition, clubs)
            with db:
                db.execute("INSERT OR REPLACE INTO nba_news_editions VALUES(?,?,?,?,?)",
                           (edition, names_sha, digest, received, count))
                db.executemany("INSERT OR IGNORE INTO nba_news_leads VALUES(?,?,?,?,?,?)",
                               [(edition, team, key, received, digest, store.canonical(item))
                                for (team, key), item in rows.items()])
        result.update(state="ok", edition=edition, advertised_md5=advertised, sha256=digest, observed_at=received, rows=count)
    except (OSError, ValueError, BadZipFile) as exc:
        result.update(reason=type(exc).__name__ + ": " + str(exc)[:120])
    with db:
        db.execute("INSERT OR REPLACE INTO nba_news_run VALUES(1,?,?)", (store.iso(clock()), store.canonical(result)))
    return result


def visible(db, cutoff):
    by_team = defaultdict(dict)
    start = store.iso(cutoff - timedelta(days=3))
    for key, team, at, sha, raw in db.execute(
        """SELECT key,team,received,sha,item FROM (
             SELECT key,team,received,sha,item,row_number() OVER (
               PARTITION BY team,key ORDER BY received,sha,item) AS first_receipt
             FROM nba_news_leads WHERE received<=?)
           WHERE first_receipt=1 AND received>=? ORDER BY received,team,key""", (store.iso(cutoff), start),
    ):
        by_team[team].setdefault(key, dict(json.loads(raw), key=key, observed_at=at, sha256=sha))
    return {team: list(items.values()) for team, items in by_team.items()}


def fixture_summary(by_team, game, cutoff, archive_available):
    """Summarize the registered metadata leads. Each team and index revision counts once."""
    sides, keys = {}, {}
    for side in ("home", "away"):
        team = game.get(side + "_abbr")
        entries = {r["key"]: r for r in by_team.get(team, ())}
        keys[side] = set(entries)
        if not team or not archive_available:
            sides[side] = {"state": "team_identity_unknown" if not team else "archive_unavailable"}
            continue
        topics = {k: sum(k in r["topics"] for r in entries.values()) for k in TOPICS}
        receipts = sorted((key, r["observed_at"], r["sha256"]) for key, r in entries.items())
        clocks = sorted(r["observed_at"] for r in entries.values())
        sides[side] = {"state": "leads_observed" if entries else "no_indexed_team_leads",
                       "unique_leads": len(entries), "by_topic": topics,
                       "first_received_at": clocks[0] if clocks else None,
                       "last_received_at": clocks[-1] if clocks else None,
                       "receipts_sha256": store.digest(receipts)}
    return {"schema": "nba-team-news-index-v1", "as_of": store.iso(cutoff), "window_hours": 72,
            "teams": sides, "unique_team_leads":len(keys["home"] | keys["away"]) if archive_available else None,
            "leads_indexed_for_both_teams":len(keys["home"] & keys["away"]) if archive_available else None,
            "article_publication_times_verified": False, "player_facts_applied": 0}
