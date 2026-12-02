"""Shared schema and database opener for the season coordinator and its heartbeat check."""

from . import dbscope, market_archive as exchange

_SCHEMA = """
CREATE TABLE IF NOT EXISTS season_fixtures(
 fixture TEXT PRIMARY KEY,kickoff TEXT NOT NULL,plan TEXT NOT NULL,first_seen TEXT NOT NULL,updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS season_slots(
 key TEXT PRIMARY KEY,fixture TEXT NOT NULL,kickoff TEXT NOT NULL,target TEXT NOT NULL,deadline TEXT NOT NULL,
 role TEXT NOT NULL,stage TEXT NOT NULL,state TEXT NOT NULL,owner TEXT,until TEXT,detail TEXT);
CREATE INDEX IF NOT EXISTS season_slot_due ON season_slots(stage,state,target,deadline);
CREATE INDEX IF NOT EXISTS season_slot_open_deadline ON season_slots(deadline) WHERE state IN ('pending','running');
CREATE INDEX IF NOT EXISTS season_slot_revision ON season_slots(fixture,kickoff,state);
CREATE INDEX IF NOT EXISTS season_paper_detail ON season_slots(target DESC) WHERE stage='paper' AND detail IS NOT NULL;
CREATE INDEX IF NOT EXISTS season_main_kickoff ON ma_events(julianday(kickoff),slug,received_at) WHERE slug=fixture;
CREATE TABLE IF NOT EXISTS season_services(
 service TEXT PRIMARY KEY,next_at TEXT NOT NULL,owner TEXT,until TEXT,updated TEXT,result TEXT);
CREATE TABLE IF NOT EXISTS season_retries(slot TEXT PRIMARY KEY,attempts INTEGER NOT NULL,not_before TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS season_alerts(
 key TEXT PRIMARY KEY,fixture TEXT,role TEXT,occurred TEXT,reason TEXT);
CREATE INDEX IF NOT EXISTS season_alert_time ON season_alerts(occurred DESC);
CREATE TABLE IF NOT EXISTS season_alert_causes(
 cause TEXT PRIMARY KEY,key TEXT NOT NULL,occurred TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS season_alert_delivery(
 key TEXT PRIMARY KEY,available TEXT NOT NULL,attempts INTEGER NOT NULL,delivered TEXT,error TEXT);
CREATE INDEX IF NOT EXISTS season_alert_available ON season_alert_delivery(available) WHERE delivered IS NULL;
"""


def _db(root):
    db = exchange.database(root)
    dbscope.prepare(db, "season-coordinator", _SCHEMA)
    return db
