"""Identities for the independent eleven-league observation study."""

from dataclasses import dataclass


@dataclass(frozen=True)
class League:
    code: str
    name: str
    bsd: int
    series: str
    schedule_url: str


LEAGUES = {
    item.code: item
    for item in (
        League("por", "葡超", 2, "10330", "https://www.ligaportugal.pt/"),
        League("mls", "MLS", 18, "10189", "https://www.mlssoccer.com/schedule/"),
        League(
            "bra",
            "巴甲",
            9,
            "10359",
            "https://www.cbf.com.br/futebol-brasileiro/competicoes",
        ),
        League(
            "ere", "荷甲", 10, "10286", "https://eredivisie.com/competition/matches/"
        ),
        League(
            "scop",
            "苏超",
            13,
            "10674",
            "https://spfl.co.uk/league/premiership/fixtures",
        ),
        League("bel1", "比甲", 14, "12351", "https://www.proleague.be/"),
        League("nor", "挪超", 54, "10362", "https://www.eliteserien.no/terminliste/"),
        League("jap", "日本 J1", 49, "10360", "https://www.jleague.jp/match/"),
        League("den", "丹超", 84, "10363", "https://superliga.dk/"),
        League(
            "aus",
            "澳超男足",
            104,
            "10438",
            "https://aleagues.com.au/a-league-men/fixtures/",
        ),
        League("kor", "韩国 K1", 50, "10444", "https://www.kleague.com/schedule.do"),
    )
}

FAMILIES = ("moneyline", "total", "home_total", "away_total")
SLOTS = ("home_win", "draw", "away_win", "total", "home_total", "away_total")
