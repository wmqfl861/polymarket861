"""Narrow, dated identity registrations for the BSD/Gamma football research pilot."""

from typing import NamedTuple

from ..store import instant


class TeamIdentity(NamedTuple):
    bsd_id: int
    bsd_name: str
    gamma_id: str
    gamma_name: str


class FixtureIdentity(NamedTuple):
    season_id: int
    kickoff: str
    gamma_slug: str
    home: TeamIdentity
    away: TeamIdentity
    verified_at: str


# Time the seven pairings were first verified against both archived originals.
# Earlier snapshots retain their prior binding decisions.
REGISTERED_AT = '2026-12-04T16:06:41.064636Z'
FOLLOWUP_REGISTERED_AT = '2026-12-04T17:41:09.058915Z'


# (BSD league, BSD event ID, Gamma game ID). A registration is tied to this
# particular kickoff and both directed teams, including their source names.
FIXTURES = {
    ('ere', 210931, '90111664'): FixtureIdentity(
        1268, "2026-12-04T19:00:00.000000Z", "ere-tel-gro-2026-12-04",
        TeamIdentity(179, "SC Telstar", "115313", "Telstar 1963"),
        TeamIdentity(181, "FC Groningen", "115289", "FC Groningen"),
        REGISTERED_AT,
    ),
    ('jap', 212357, '90113112'): FixtureIdentity(
        1518, "2026-12-05T04:00:00.000000Z", "jap-jef-kas-2026-12-04",
        TeamIdentity(1934, "JEF United Chiba", "3283246", "JEF United Ichihara Chiba"),
        TeamIdentity(1937, "Kashima Antlers", "119040", "Kashima Antlers"),
        REGISTERED_AT,
    ),
    ('jap', 212355, '90113115'): FixtureIdentity(
        1518, "2026-12-05T06:00:00.000000Z", "jap-cer-hol-2026-12-05",
        TeamIdentity(1938, "Cerezo Osaka", "119036", "Cerezo Ōsaka"),
        TeamIdentity(1947, "Mito Hollyhock", "3283245", "FC Mito Holly Hock"),
        REGISTERED_AT,
    ),
    ('kor', 643060, '90123739'): FixtureIdentity(
        1288, "2026-12-05T05:00:00.000000Z", "kor-jej-bch-2026-12-05",
        TeamIdentity(1956, "Jeju SK", "177964", "Jeju SK FC"),
        TeamIdentity(1955, "Bucheon FC 1995", "229759", "Bucheon FC 1995"),
        REGISTERED_AT,
    ),
    ('scop', 211201, '90113944'): FixtureIdentity(
        1355, "2026-12-05T15:00:00.000000Z", "scop-abe-dun-2026-12-05",
        TeamIdentity(232, "Aberdeen", "218331", "Aberdeen FC"),
        TeamIdentity(227, "Dundee United", "218342", "Dundee United FC"),
        REGISTERED_AT,
    ),
    ('scop', 211202, '90113946'): FixtureIdentity(
        1355, "2026-12-05T15:00:00.000000Z", "scop-cel-joh-2026-12-05",
        TeamIdentity(132, "Celtic", "218330", "Celtic FC"),
        TeamIdentity(1362, "St. Johnstone", "218332", "St Johnstone FC"),
        REGISTERED_AT,
    ),
    ('scop', 211205, '90113945'): FixtureIdentity(
        1355, "2026-12-05T15:00:00.000000Z", "scop-mot-kil-2026-12-05",
        TeamIdentity(225, "Motherwell", "218337", "Motherwell FC"),
        TeamIdentity(223, "Kilmarnock", "218336", "Kilmarnock FC"),
        REGISTERED_AT,
    ),
    ('nor', 207139, '90107649'): FixtureIdentity(
        1230, "2026-12-05T17:00:00.000000Z", "nor-vif-rbk-2026-12-05",
        TeamIdentity(2084, "Vålerenga IF", "119121", "Vålerenga Fotball"),
        TeamIdentity(2078, "Rosenborg BK", "119112", "Rosenborg BK"),
        FOLLOWUP_REGISTERED_AT,
    ),
    ('den', 221571, '90110703'): FixtureIdentity(
        1612, "2026-12-05T16:00:00.000000Z", "den-agf-ran-2026-12-05",
        TeamIdentity(2372, "AGF", "119140", "Aarhus GF"),
        TeamIdentity(1373, "Randers FC", "119136", "Randers FC"),
        FOLLOWUP_REGISTERED_AT,
    ),
    ('ere', 210927, '90111657'): FixtureIdentity(
        1268, "2026-12-05T19:00:00.000000Z", "ere-az-psv-2026-12-05",
        TeamIdentity(180, "AZ Alkmaar", "115288", "AZ"),
        TeamIdentity(115, "PSV Eindhoven", "115286", "PSV"),
        FOLLOWUP_REGISTERED_AT,
    ),
    ('ere', 210932, '90111661'): FixtureIdentity(
        1268, "2026-12-05T17:45:00.000000Z", "ere-spa-nec-2026-12-05",
        TeamIdentity(176, "Sparta Rotterdam", "115305", "Sparta Rotterdam"),
        TeamIdentity(171, "NEC Nijmegen", "115294", "NEC"),
        FOLLOWUP_REGISTERED_AT,
    ),
    ('scop', 211206, '90113947'): FixtureIdentity(
        1355, "2026-12-05T17:30:00.000000Z", "scop-stm-hmi-2026-12-05",
        TeamIdentity(230, "St. Mirren", "218341", "St Mirren FC"),
        TeamIdentity(231, "Heart of Midlothian", "218333", "Heart of Midlothian FC"),
        FOLLOWUP_REGISTERED_AT,
    ),
}


def active_registrations(code, at):
    """Reserve every native identity of each fixture known at the requested cutoff."""
    active = {}
    clock = instant(at)
    for key, binding in FIXTURES.items():
        league, event, game = key
        if league == code and instant(binding.verified_at) <= clock:
            active["bsd", str(event)] = active["gamma", game] = active["slug", binding.gamma_slug] = key
    return active


def claimed_registrations(active, event, market):
    return (active.get(("bsd", str(event))), active.get(("gamma", str(market.get("game_id")))),
            active.get(("slug", str(market.get("fixture")))))


def registration_status(active, game, market):
    """Distinguish a verified pair, a conflicting native pair, and a reserved single side."""
    schedule, venue, slug = claimed_registrations(active, game.get("event"), market)
    if schedule is None and venue is None and slug is None:
        return None
    if schedule is None or schedule not in (venue, slug):
        return "reserved"
    binding = FIXTURES[schedule]
    directed = all((game.get(side + "_id"), game.get(side), market.get(side + "_id"), market.get(side)) == team
                   for side, team in (("home", binding.home), ("away", binding.away)))
    if ((game.get("league"), game.get("event"), market.get("game_id")) != schedule
            or schedule != venue or schedule != slug or game.get("season_id") != binding.season_id
            or game.get("status") not in ("notstarted", "scheduled", "upcoming") or game.get("replaced_by")
            or game.get("kickoff") != binding.kickoff or market.get("kickoff") != binding.kickoff or not directed):
        return "conflict"
    return "verified"


def registered_fixture(code, game, market, at):
    return registration_status(active_registrations(code, at), game, market) == "verified"
