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


# Time the seven pairings were first verified against both archived originals.
# Earlier snapshots retain their prior binding decisions.
REGISTERED_AT = '2026-12-04T16:06:41.064636Z'


# (BSD league, BSD event ID, Gamma game ID). A registration is tied to this
# particular kickoff and both directed teams, including their source names.
FIXTURES = {
    ('ere', 210931, '90111664'): FixtureIdentity(
        1268, "2026-12-04T19:00:00.000000Z", "ere-tel-gro-2026-12-04",
        TeamIdentity(179, "SC Telstar", "115313", "Telstar 1963"),
        TeamIdentity(181, "FC Groningen", "115289", "FC Groningen"),
    ),
    ('jap', 212357, '90113112'): FixtureIdentity(
        1518, "2026-12-05T04:00:00.000000Z", "jap-jef-kas-2026-12-04",
        TeamIdentity(1934, "JEF United Chiba", "3283246", "JEF United Ichihara Chiba"),
        TeamIdentity(1937, "Kashima Antlers", "119040", "Kashima Antlers"),
    ),
    ('jap', 212355, '90113115'): FixtureIdentity(
        1518, "2026-12-05T06:00:00.000000Z", "jap-cer-hol-2026-12-05",
        TeamIdentity(1938, "Cerezo Osaka", "119036", "Cerezo Ōsaka"),
        TeamIdentity(1947, "Mito Hollyhock", "3283245", "FC Mito Holly Hock"),
    ),
    ('kor', 643060, '90123739'): FixtureIdentity(
        1288, "2026-12-05T05:00:00.000000Z", "kor-jej-bch-2026-12-05",
        TeamIdentity(1956, "Jeju SK", "177964", "Jeju SK FC"),
        TeamIdentity(1955, "Bucheon FC 1995", "229759", "Bucheon FC 1995"),
    ),
    ('scop', 211201, '90113944'): FixtureIdentity(
        1355, "2026-12-05T15:00:00.000000Z", "scop-abe-dun-2026-12-05",
        TeamIdentity(232, "Aberdeen", "218331", "Aberdeen FC"),
        TeamIdentity(227, "Dundee United", "218342", "Dundee United FC"),
    ),
    ('scop', 211202, '90113946'): FixtureIdentity(
        1355, "2026-12-05T15:00:00.000000Z", "scop-cel-joh-2026-12-05",
        TeamIdentity(132, "Celtic", "218330", "Celtic FC"),
        TeamIdentity(1362, "St. Johnstone", "218332", "St Johnstone FC"),
    ),
    ('scop', 211205, '90113945'): FixtureIdentity(
        1355, "2026-12-05T15:00:00.000000Z", "scop-mot-kil-2026-12-05",
        TeamIdentity(225, "Motherwell", "218337", "Motherwell FC"),
        TeamIdentity(223, "Kilmarnock", "218336", "Kilmarnock FC"),
    ),
}


def registered_fixture(code, game, market, at):
    """Accept only the archived, directed identities after their verification time."""
    binding = FIXTURES.get((code, game.get("event"), market.get("game_id")))
    if binding is None or instant(at) < instant(REGISTERED_AT):
        return False
    if (game.get("league") != code or game.get("season_id") != binding.season_id
            or game.get("status") not in ("notstarted", "scheduled", "upcoming") or game.get("replaced_by")
            or game.get("kickoff") != binding.kickoff or market.get("kickoff") != binding.kickoff
            or market.get("fixture") != binding.gamma_slug):
        return False
    return all(
        (game.get(side + "_id"), game.get(side), market.get(side + "_id"), market.get(side)) == team
        for side, team in (("home", binding.home), ("away", binding.away))
    )
