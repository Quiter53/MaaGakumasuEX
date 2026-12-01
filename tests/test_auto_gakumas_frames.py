"""Geometry/variant mapping regression for the experimental adapter."""
import importlib.util
import copy
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
from PIL import Image

import pytest

SPEC = importlib.util.spec_from_file_location('experiment_frames', Path(__file__).resolve().parents[1] / 'tools/auto_gakumas_frames.py')
frames = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(frames)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from auto_gakumas_worker import BUFF_KEYS, BridgeError


def card(name, x=10, cid=2):
    return NS(name=name, card_id=cid, bbox=NS(xmin=x, ymin=20, xmax=x+100, ymax=220, width=100, height=200))


def test_variant_is_preserved_and_not_replaced_by_base_name():
    plus = card('テスト＋', cid=3)
    result = frames.map_candidates([{'index': 7, 'name': 'テスト', 'box': [10, 20, 100, 200]}], [plus])
    assert result[7] is plus and result[7].card_id == 3


def test_same_name_cards_use_geometry():
    rows = [{'index': i, 'name': 'テスト', 'box': [10+i*200, 20, 100, 200]} for i in range(2)]
    result = frames.map_candidates(rows, [card('テスト+', 210, 3), card('テスト', 10, 2)])
    assert [result[i].card_id for i in range(2)] == [2, 3]


def test_verified_hand_fills_only_missing_exact_slot_identity():
    candidate = {'index': 2, 'name': '', 'box': [10, 20, 100, 200]}
    verified = card('ファンサの基本')
    assert frames.map_candidates([candidate], [verified], allow_unread_names=True)[2] is verified
    for others in ([card('ファンサの基本', 30)], [verified, verified]):
        with pytest.raises(ValueError):
            frames.map_candidates([candidate], others, allow_unread_names=True)
    candidate['name'] = '別のカード'
    with pytest.raises(ValueError):
        frames.map_candidates([candidate], [verified], allow_unread_names=True)


@pytest.mark.parametrize('cards', [[], [card('別のカード')], [card('テスト'), card('テスト+')]])
def test_unknown_or_ambiguous_mapping_rejects(cards):
    with pytest.raises(ValueError):
        frames.map_candidates([{'index': 0, 'name': 'テスト', 'box': [10, 20, 100, 200]}], cards)


def state():
    document = {
        'deck_ids': [2, 3, 3], 'card_customizations': {},
        'idol_stats': {'vocal': 1500, 'dance': 2000, 'visual': 2500},
        'plan': 'logic', 'scenario_id': 'hif_honsen', 'p_idol_id': 125,
        'battle_start': {
            'week': 7, 'total_turns': 9, 'max_stamina': 44, 'card_uses_remaining': 1,
            'buffs': dict.fromkeys(BUFF_KEYS, 0), 'p_item_remaining_counts': {}, 'drinks': [],
            'provenance': {'source': 'verified_pre_action_first_turn', 'reference': 'fixture first turn'},
        },
    }
    c = card('テスト', cid=2)
    c.bbox.model_dump = lambda: {key: getattr(c.bbox, key) for key in ('xmin', 'ymin', 'xmax', 'ymax')}
    c.customized, c.customization_count, c.upgraded = False, 0, False
    c.playable, c.visual_playable, c.dsl_summary = True, True, ''
    obs = NS(scene_type='battle_turn', week=7, turns_remaining=9, stamina=9, genki=7, score=0,
             buffs={}, p_item_remaining_counts={}, cards=[c], drinks=[], hand_slot_count=1,
             buff_hud_occluded=False, card_uses_remaining=1, plan='logic', scenario_id='hif_honsen')
    obs.model_dump = lambda: {k: v for k, v in vars(obs).items() if k != 'model_dump'}
    worker = NS(db=NS(get_drink_by_id=lambda did: {'name': f'drink{did}', 'description': ''} if did == 13 else None))
    return worker, document, obs


@pytest.mark.parametrize('field', ['total_turns', 'max_stamina', 'buffs', 'week', 'card_uses_remaining',
                                  'p_item_remaining_counts', 'drinks', 'provenance'])
def test_every_initial_state_field_is_explicit(field):
    worker, document, obs = state()
    del document['battle_start'][field]
    with pytest.raises(BridgeError, match='missing'):
        frames.initial_state(worker, document, obs)


def test_no_simulator_predictions_fill_missing_state():
    worker, document, obs = state()
    worker.agent = NS(battle_planner=NS(_sim=NS(buffs={'motivation': 999}, card_uses_remaining=8)))
    raw, evidence = frames.initial_state(worker, document, obs)
    assert raw['buffs'] == dict.fromkeys(BUFF_KEYS, 0)
    assert raw['card_uses_remaining'] == 1
    assert evidence['source'] == 'verified_pre_action_first_turn'


@pytest.mark.parametrize('field', ['motivation', 'halfCostTurns'])
def test_observed_buff_disagreement_rejects(field):
    worker, document, obs = state()
    obs.buffs[field] = 2
    with pytest.raises(BridgeError) as caught:
        frames.initial_state(worker, document, obs)
    assert caught.value.code == 'initial_state_mismatch'


def test_first_turn_only_and_no_zero_hp_floor():
    worker, document, obs = state()
    obs.turns_remaining = 8
    with pytest.raises(BridgeError) as caught:
        frames.initial_state(worker, document, obs)
    assert caught.value.code == 'missing_history'
    obs.turns_remaining, obs.stamina = 9, 0
    with pytest.raises(BridgeError) as caught:
        frames.initial_state(worker, document, obs)
    assert caught.value.code == 'unsupported_initial_state'


def test_complete_deck_must_include_exact_hand_multiplicity():
    worker, document, obs = state()
    obs.cards.append(copy.copy(obs.cards[0]))
    with pytest.raises(BridgeError) as caught:
        frames.initial_state(worker, document, obs)
    assert caught.value.code == 'hand_loadout_mismatch'
    document['deck_ids'].append(2)
    frames.initial_state(worker, document, obs)
    obs.cards[0].card_id = 4
    with pytest.raises(BridgeError):
        frames.initial_state(worker, document, obs)


@pytest.mark.parametrize('declared,visible', [(True, False), (False, True)])
def test_customized_card_never_silently_becomes_base(declared, visible):
    worker, document, obs = state()
    if declared:
        document['card_customizations'] = {'2': {'cost': 1}}
    obs.cards[0].customized = visible
    with pytest.raises(BridgeError) as caught:
        frames.initial_state(worker, document, obs)
    assert caught.value.code == 'unverified_customization'


def test_explicit_drinks_survive_absent_upstream_templates():
    worker, document, obs = state()
    document['battle_start']['drinks'] = [{'slot': 1, 'drink_id': 13, 'playable': True}]
    raw, _ = frames.initial_state(worker, document, obs)
    assert raw['drinks'][0]['drink_id'] == 13
    assert raw['drinks'][0]['bbox']['xmin'] == 112
    assert not obs.drinks


def test_observed_drink_cannot_be_omitted_from_supplied_inventory():
    worker, document, obs = state()
    obs.drinks = [NS(drink_id=13)]
    with pytest.raises(BridgeError) as caught:
        frames.initial_state(worker, document, obs)
    assert caught.value.code == 'drink_loadout_mismatch'


@pytest.mark.parametrize('field,value', [('stamina', 10), ('genki', 1), ('score', 0), ('card_uses_remaining', 2)])
def test_upstream_numeric_substitutions_are_rejected(field, value):
    worker, document, obs = state()
    raw, _ = frames.initial_state(worker, document, obs)
    raw['score'] = 299677
    sim = NS(**{key: raw[key] for key in ('stamina', 'genki', 'score', 'max_stamina', 'card_uses_remaining', 'turns_remaining')},
             buffs=dict(raw['buffs']))
    setattr(sim, field, value)
    worker.agent = NS(battle_planner=NS(_sim=sim))
    with pytest.raises(BridgeError) as caught:
        frames.verify_model_state(worker, raw)
    assert caught.value.code == 'model_state_mismatch'


def test_direct_frame_call_cannot_continue_after_reset(tmp_path, monkeypatch):
    worker, document, obs = state()
    path = tmp_path / 'loadout.json'
    path.write_text(json.dumps(document), encoding='utf-8')
    image = tmp_path / 'frame.png'
    Image.fromarray(np.zeros((1280, 720, 3), np.uint8)).save(image)
    worker.agent = NS(battle_planner=NS(_sim=None))
    worker.battle_started, worker.pending, worker.loadout = False, None, document
    worker._loadout_digest = hashlib.sha256(path.read_bytes()).hexdigest()
    worker._executed = Mock()

    def battle(request):
        raw = request['observation']
        worker.agent.battle_planner._sim = NS(**{key: raw[key] for key in (
            'stamina', 'genki', 'score', 'max_stamina', 'card_uses_remaining', 'turns_remaining', 'buffs')})
        worker.battle_started = True
        return {'choice_id': 0, 'decision_id': 'first'}

    worker._battle = Mock(side_effect=battle)
    monkeypatch.setattr(frames, 'reader_for', lambda _: NS(recognize=lambda _: obs, ocr=object()))
    monkeypatch.setitem(sys.modules, 'auto_gakumas_hand', NS(HandReadError=ValueError, read_hand=lambda *args: obs.cards))
    monkeypatch.setitem(sys.modules, 'auto_gakumas_hud', NS(read_hif_hud=lambda *args: {
        'stamina': 9, 'genki': 7, 'score': 0, 'evidence': {'test': True}}))
    request = {'op': 'frame_battle', 'frame_path': str(image), 'loadout_path': str(path), 'remaining': 9,
               'candidates': [{'index': 0, 'name': 'テスト', 'box': [10, 20, 100, 200]}]}
    result = frames.handle_frame(worker, request)
    assert result['scope'] == 'first_battle_decision'
    worker.battle_started = False  # reset_battle does not erase frame attempt keys
    with pytest.raises(BridgeError) as caught:
        frames.handle_frame(worker, request)
    assert caught.value.code == 'first_decision_only'
    assert worker._battle.call_count == 1
