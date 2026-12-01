"""Eligibility for the formal EPL paper account from native, point-in-time receipts."""

import sqlite3
from contextlib import nullcontext

from . import dbscope, pregame_evidence, store


def _native_context(data_dir, db, fixture_id, seal, at):
    from .football_pregame import epl_formal_context

    return epl_formal_context(data_dir, db, fixture_id, seal, at)


def _check(data_dir, db, intent, at):
    receipt = {"evaluated_at": store.iso(at), "context": None}
    try:
        # The existing write transaction provides the same fixture and evidence snapshot.
        scope = nullcontext() if dbscope.current(data_dir) else dbscope.bind(data_dir, db)
        with scope:
            fixture = store.fixture_at(data_dir, intent["match_id"], at=at, prospective=True)
            if store.instant(fixture["kickoff"]) != store.instant(intent["kickoff"]):
                raise ValueError("fixture_schedule_changed")
            context = _native_context(data_dir, db, fixture["fixture_id"], intent["forecast_digest"], store.iso(at))
    except (OSError, sqlite3.Error, ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
        return receipt | {"eligible": False, "evidence_sha256": None, "decision_sha256": None, "valid_until": None,
                          "reasons": ["native_match_evidence_unavailable: " + str(exc)]}
    receipt["context"] = context
    return receipt | pregame_evidence.evaluate(
        context, sport="football", game_id=fixture["fixture_id"], home=fixture["home"],
        away=fixture["away"], kickoff=fixture["kickoff"], seal=intent["forecast_digest"],
        now=at, stage="paper",
    )


def require(obj, data_dir, db, intent, at, *, execution=False):
    receipt = _check(data_dir, db, intent, at)
    previous = obj.get("decision_evidence") or {}
    if execution and receipt["eligible"]:
        reason = pregame_evidence.recheck(previous, receipt, at)
        if not reason:
            # A legacy intent only survives an exact full-envelope match. For
            # new intents recheck both archived identities and the original TTL.
            identity = {k: receipt["context"][k] for k in ("sport", "game_id", "home", "away", "kickoff", "seal")}
            frozen = pregame_evidence.evaluate(previous.get("context"), **identity, now=at, stage="paper")
            if frozen["evidence_sha256"] != previous.get("evidence_sha256") or (
                "decision_sha256" in previous and frozen["decision_sha256"] != previous["decision_sha256"]
            ):
                reason = "frozen_match_evidence_digest_mismatch"
            elif not frozen["eligible"]:
                reason = "frozen_match_evidence_expired"
        if reason:
            receipt.update(eligible=False, reasons=[reason])
    obj["execution_decision_evidence" if execution else "decision_evidence"] = receipt
    if not receipt["eligible"]:
        raise ValueError("pregame evidence: " + ", ".join(receipt["reasons"]))
