"""Frozen historical personnel controls for source identity, minutes, clocks and xG."""

import copy
import hashlib
import json
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from polymarket861.football11 import historical_personnel as history
from polymarket861.football11 import storage


GAME = {'event': 51, 'home_id': 7, 'away_id': 8}


def complete_bodies():
    lineups, minutes = {}, []
    for side, start in (('home', 10), ('away', 40)):
        team = GAME[side + '_id']
        lineups[side] = {'team_id': team, 'players': [{'id': i} for i in range(start, start + 11)],
                         'substitutes': [{'id': start + 11}]}
        for player in range(start, start + 12):
            amount = 90 if player < start + 11 else 0
            minutes.append({'player_id': player, 'event_id': 51, 'team_id': team, 'minutes_played': amount})
    return {'lineups': {'event_id': 51, 'lineup_status': 'confirmed', 'beta': False, 'lineups': lineups},
            'player-stats': {'event_id': 51, 'count': len(minutes), 'player_stats': minutes},
            'incidents': {'event_id': 51, 'incidents': [{'type': 'period', 'text': 'HT', 'minute': 45},
                                                        {'type': 'period', 'text': 'FT', 'minute': 90}]},
            'stats': {'event_id': 51, 'xg_estimated': True, 'stats': {
                'home': {'xg': {'actual': 0, 'estimated': False}}, 'away': {'xg': {'actual': 1.1, 'estimated': False}}}}}


def official_game():
    return {'official_id': 'native-1', 'home': 'Ajax', 'away': 'AZ', 'home_id': 'h', 'away_id': 'a', 'round': 1,
            'kickoff': '2025-08-16T18:45:00+02:00', 'home_score': 1, 'away_score': 0}


def source_game():
    return {'id': 51, 'stage': 'league-phase', 'status': 'finished', 'round_number': 1, 'home_team': 'AFC Ajax',
            'away_team': 'AZ Alkmaar', 'home_team_id': 7, 'away_team_id': 8, 'event_date': '2025-08-16T16:45:00Z',
            'home_score': 1, 'away_score': 0}


class HistoricalIdentity(unittest.TestCase):
    def test_default_cutoff_and_database_snapshot_are_fixed_before_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            attachment = root / 'sample.json'
            attachment.write_bytes(b'{}')
            state = root / 'study'
            with storage.database(state, write=True):
                pass
            frozen_proof = Path(__file__).resolve().parents[1] / 'docs/football-11-plan/evidence/eredivisie-historical-samples-20261205.json'
            args = SimpleNamespace(official=attachment, calendar_proof=frozen_proof, data_dir=state, as_of=None, detail=False)
            clock = '2026-12-05T09:00:00.000000Z'
            with (patch.object(history, 'INPUT_SHA', hashlib.sha256(attachment.read_bytes()).hexdigest()),
                  patch.object(history, 'now_utc', return_value=clock),
                  patch.object(history, 'report', side_effect=lambda db, data, at, **kwargs: (db.in_transaction, data, at))):
                self.assertEqual(history.command(args), (True, json.loads(attachment.read_bytes()), clock))
            self.assertEqual(history.official_stage_sizes(frozen_proof.read_bytes()), {'2024-25': 306, '2025-26': 306})
            with self.assertRaisesRegex(ValueError, 'stage verification receipt'):
                history.official_stage_sizes(frozen_proof.read_bytes() + b' ')

    def test_exact_directed_stage_round_time_and_score(self):
        original, source = official_game(), source_game()
        result, = history.match_calendar([original], [source]); self.assertEqual(result['match_state'], 'matched')
        changed = dict(source, round_number=2, event_date='2025-08-16T16:55:00Z', home_score=None)
        result, = history.match_calendar([original], [changed])
        self.assertEqual(set(result['issues']), {'official_round_conflict','official_kickoff_conflict','official_regulation_score_conflict'})
        for wrong in [dict(source, stage='semifinals'), dict(source, home_team='AZ Alkmaar', away_team='AFC Ajax')]:
            result, = history.match_calendar([original], [wrong]); self.assertEqual(result['match_state'], 'unmatched')
        result, = history.match_calendar([original], [source, dict(source, id=52)])
        self.assertIn('duplicate_directed_regular_fixture', result['issues'])

    def test_each_source_club_requires_one_id_and_each_sample_one_fixture(self):
        row=source_game();other=dict(row, id=52, away_team='Other', away_team_id=9, home_team_id=91)
        result,=history.match_calendar([official_game()], [row, other]);self.assertIn('unmatched_or_ambiguous_club',result['issues'])
        other = dict(row, id=53, home_team='Different', away_team='Other', away_team_id=9)
        result, = history.match_calendar([official_game()], [row, other])
        self.assertIn('ambiguous_source_club_id', result['issues'])
        with self.assertRaisesRegex(ValueError,'more than one'):
            history.match_calendar([official_game(),dict(official_game(),official_id='x')],[row])

    def test_actual_source_receipt_cutoff_and_integrity(self):
        with tempfile.TemporaryDirectory() as directory, storage.database(Path(directory)/'research',write=True) as db:
            url=history.SOURCE+'51/stats/';date='2026-12-05T09:00:00.000000Z'
            blob=b'{"event_id":51}';storage.receipt(db,'bsd','historical',url,date,date,200,'ok',None,blob)
            body,proof=history.read_receipt(db,url,'2026-12-05T08:59:59.000000Z');self.assertIsNone(body);self.assertEqual(proof['state'],'not_requested')
            self.assertEqual(history.read_receipt(db,url,date)[0],{'event_id':51})
            db.execute('UPDATE bodies SET data=? WHERE sha=?',(zlib.compress(b'{}'),hashlib.sha256(blob).hexdigest()))
            with self.assertRaisesRegex(ValueError,'digest mismatch'):
                history.read_receipt(db,url)


class HistoricalCoverage(unittest.TestCase):
    def test_confirmed_zero_substitutions_needs_full_periods_and_minutes(self):
        source=complete_bodies();row=history.fields(GAME, source);self.assertTrue(all(row[k] for k in history.METRICS))
        no_end=copy.deepcopy(source);no_end['incidents']['incidents'].pop()
        self.assertEqual(history.fields(GAME, no_end)['minutes_status'],'missing_full_period_coverage')
        no_minutes=copy.deepcopy(source);no_minutes['player-stats']['player_stats'].pop()
        self.assertEqual(history.fields(GAME, no_minutes)['minutes_status'],'incomplete_minutes_page')
        source['lineups']['lineup_status']='predicted';row=history.fields(GAME,source)
        self.assertFalse(row['confirmed_both_xi']);self.assertFalse(row['complete_substitutions_and_minutes'])
        self.assertTrue(row['any_xg'])

    def test_event_matched_independently_per_endpoint(self):
        source=complete_bodies();source['player-stats']['event_id']=999;source['stats']['event_id']=False
        row=history.fields(GAME,source);self.assertTrue(row['confirmed_both_xi']);self.assertFalse(row['complete_substitutions_and_minutes'])
        self.assertFalse(row['any_xg']);self.assertEqual(row['wrong_event_resources'],['player-stats','stats'])
        source=complete_bodies();source['lineups']['lineups']['away']['team_id']=7
        self.assertFalse(history.fields(GAME,source)['confirmed_both_xi'])
        source=complete_bodies();source['lineups']['lineups']['away']['players'][0]['id']=10
        self.assertFalse(history.fields(GAME,source)['confirmed_both_xi'])

    def test_substitutions_validate_identity_team_and_played_minutes(self):
        source=complete_bodies();sub={'type':'substitution','minute':90,'added_time':4,'is_home':True,'player_in_id':21,'player_out_id':10}
        source['incidents']['incidents'].append(sub)
        self.assertEqual(history.fields(GAME,source)['minutes_status'],'complete')
        source['player-stats']['player_stats'][-1]['minutes_played']=10
        self.assertEqual(history.fields(GAME,source)['minutes_status'],'positive_minutes_without_entry')
        sub['is_home']=False
        self.assertEqual(history.fields(GAME,source)['minutes_status'],'substitutions_disagree_with_squads')
        sub.pop('player_in_id');self.assertEqual(history.fields(GAME,source)['minutes_status'],'incomplete_substitution_identity_or_clock')

    def test_xg_requires_explicit_side_flags_and_treats_zero_as_present(self):
        stats=complete_bodies()['stats'];self.assertEqual(history.xg_fields(stats),(True,True,'upstream_team_xg_both'))
        self.assertEqual(history.fields(GAME,complete_bodies())['shot_xg_status'],'supplier_estimates_present')
        stats['stats']['away']['xg']['estimated']=None
        self.assertEqual(history.xg_fields(stats),(True,False,'missing_or_unqualified_team_aggregate'))
        stats['stats']['home']['xg']['estimated']=True
        self.assertEqual(history.xg_fields(stats),(True,False,'supplier_estimate_on_team_aggregate'))
        stats['stats']={};stats['shotmap']=[{'xg':0,'sit':'shootout'}];self.assertFalse(history.xg_fields(stats)[0])
        stats['shotmap']=[{'xg':0}];self.assertEqual(history.xg_fields(stats)[:2],(True,False))
