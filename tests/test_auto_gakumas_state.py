"""Continuous bridge tests execute the pinned simulator, not a policy double."""
import os
import sys
import copy
import json
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from auto_gakumas_state import validate_stage, sync_observation, validate_customizations
from auto_gakumas_frames import _prepare_model
from auto_gakumas_worker import BUFF_KEYS, BridgeError, PolicyWorker

SOURCE = os.environ.get('AUTOGAKUMAS_SOURCE')
ROOT = Path(__file__).resolve().parents[1]


def stage(multiplier=1.25, turns=4):
    return {'scenario_id': 'hif_selection', 'kind': 'lesson', 'total_turns': turns,
            'schedule_source': 'observed',
            'turn_schedule': [{'attribute': 'Da', 'multiplier': multiplier} for _ in range(turns)]}


def test_exchange_scores_owned_variants_and_protects_customization(worker):
    reply = worker.handle({'op': 'rank_exchange_sources', 'target_id': 127})
    assert reply['ok'], reply
    ranking = reply['result']['ranking']
    assert ranking[0]['card_id'] == 23  # Generated trouble is removable first.
    assert {row['card_id'] for row in ranking} == set(worker.loadout['deck_ids'])
    customized = next(row for row in ranking if row['card_id'] == 305)
    assert customized['customized'] and customized['score'] == -18000
    worker.battle_started = True
    assert worker.handle({'op': 'rank_exchange_sources', 'target_id': 127})['error']['code'] == 'active_battle'


def test_exchange_same_card_keeps_a_deck_without_unwanted_cards(worker):
    worker.loadout['deck_ids'] = [123, 123, 171]
    worker.tracker.produce_deck = [123, 123, 171]
    reply = worker.handle({'op': 'rank_exchange_sources', 'target_id': 123})
    assert reply['ok'], reply
    assert reply['result']['ranking'][0]['card_id'] == 123
    assert reply['result']['ranking'][0]['score'] == 500


@pytest.mark.parametrize('change', [
    {'turn_schedule': []}, {'total_turns': True}, {'schedule_source': 'guess'},
    {'turn_schedule': [{'attribute': 'Da', 'multiplier': 0}] * 4},
    {'turn_schedule': [{'attribute': 'Da', 'multiplier': float('nan')}] * 4},
])
def test_explicit_stage_rejects_missing_or_invented_values(change):
    with pytest.raises(BridgeError):
        validate_stage({**stage(), **change})


@pytest.fixture
def worker():
    if not SOURCE:
        pytest.skip('AUTOGAKUMAS_SOURCE required for pinned simulator tests')
    with tempfile.TemporaryDirectory(dir=os.environ.get('TEMP') or '/tmp') as cache:
        instance = PolicyWorker(SOURCE, cache, ppo_episodes=1, ismcts_simulations=2)
        data = json.loads((ROOT / 'tests/fixtures/auto_gakumas/hif_hiro125_synthetic.json').read_text(encoding='utf-8'))
        data['loadout'].update(scenario_id='hif_selection', card_memory_hooks={}, p_items=[],
                               deck_ids=[158, 131, 305, 161, 129, 127, 137, 23],
                               card_customizations={'305': {'levels': {'46': 1}, 'evidence': 'official catalog test'}},
                               idol_stats={'vocal': 240, 'dance': 190, 'visual': 147})
        response = instance.handle({'op': 'init', 'loadout': data['loadout']})
        assert response['ok'], response
        instance._continuous_stage = stage()
        instance._battle_id = 'synthetic-selection-1'
        yield instance
        instance.close()


def observation(worker, *, drinks=()):
    cards = []
    for i, cid in enumerate([158, 131, 305]):
        row = worker.db.get_card_by_id(cid)
        cards.append({'card_id': cid, 'name': row['name'], 'bbox': {'xmin': 80+i*180, 'ymin': 850, 'xmax': 250+i*180, 'ymax': 1100},
                      'playable': True, 'visual_playable': True, 'upgraded': bool(row['upgraded']),
                      'customized': cid == 305, 'customization_count': int(cid == 305)})
    return {'scene_type': 'battle_turn', 'turn': 1, 'turns_remaining': 4, 'stamina': 7, 'max_stamina': 42,
            'genki': 13, 'score': 0, 'card_uses_remaining': 1, 'plan': 'logic', 'scenario_id': 'hif_selection',
            'week': 2, 'idol_stats': worker.loadout['idol_stats'], 'buffs': {**dict.fromkeys(BUFF_KEYS, 0),
            'goodImpressionTurns': 6, 'motivation': 12}, 'cards': cards, 'drinks': list(drinks),
            'p_item_remaining_counts': {}, 'raw_text': ''}


@pytest.mark.parametrize('week,remaining,attempts,expected', [
    (1, 4, 0, 'reroll'), (6, 1, 2, 'reroll'), (7, 4, 0, 'card'),
    (1, 0, 0, 'card'), (1, 4, 3, 'card'),
])
def test_upstream_reward_policy_respects_day_and_verified_budget(worker, week, remaining, attempts, expected):
    row = worker.db.get_card_by_id(68)  # 励まし: reusable mental card.
    candidate = {'candidate_id': 0, 'card_id': 68, 'title': row['name'], 'desc': row['description'],
                 'is_customized': False, 'bbox': {'xmin': 100, 'ymin': 800, 'xmax': 220, 'ymax': 920}}
    result = worker.reward_decision([candidate], {'week': week, 'reroll_remaining': remaining, 'reroll_attempts': attempts})
    assert result['reward_action'] == expected
    assert result['choice_id'] == (None if expected == 'reroll' else 0)


def actions(raw):
    return [{'choice_id': index, 'action_type': 'play_card', 'description': card['name'], 'bbox': card['bbox'],
             'payload': {'card_id': card['card_id'], 'hand_slot': index}} for index, card in enumerate(raw['cards'])]


def test_selection_can_rank_before_stage_is_known(worker):
    # Init already succeeded without a stage. A battle still cannot silently
    # receive honsen's synthetic 40x multiplier.
    worker._continuous_stage = None
    result = worker.handle({'op': 'rank_cards', 'candidates': [
        {'candidate_id': 1, 'card_id': 158, 'title': 'アイドル魂', 'desc': '', 'is_customized': False}]})
    assert result['ok'], result
    result = worker.handle({'op': 'battle', 'observation': observation(worker), 'legal_actions': actions(observation(worker))})
    assert result['error']['code'] == 'missing_stage'


def test_prepare_trains_without_choice_and_keeps_exact_stage(worker):
    raw = observation(worker)
    _prepare_model(worker, raw)
    planner = worker.agent.battle_planner
    assert worker.pending is None and worker.battle_started
    assert planner._net is not None and planner._ismcts is not None
    assert planner._ismcts.cfg.value_weight == 0.0
    assert planner._ismcts.cfg.rollout_depth == 0
    assert [entry.multiplier for entry in planner._battle_cfg.turn_schedule] == [1.25] * 4
    assert planner._battle_cfg.idol_stats == {'vocal': 240, 'dance': 190, 'visual': 147}
    assert planner._sim.stamina == 7 and planner._sim.genki == 13
    assert [card.cfg.card_id for card in planner._sim.hand] == [158, 131, 305]
    assert len({card.uid for pile in (planner._sim.hand, planner._sim.draw_pile, planner._sim.discard_pile,
                                    planner._sim.exhaust_pile) for card in pile}) == 8


def test_observed_support_trigger_is_direct_dance_once_and_clone_local(worker):
    from auto_gakumas_state import explicit_battle_model, validate_support_items
    items = [{'name': '寝心地は良好', 'evidence': 'Lab third-exam3-pitems-final.png'}]
    assert validate_support_items(items) == items
    worker.loadout['observed_support_items'] = items
    raw = observation(worker)
    _prepare_model(worker, raw)
    sim = worker.agent.battle_planner._sim
    sim.p_item_trigger_counts.pop('EX:寝心地は良好', None)
    sim.timed_gi_gain_buffs.clear()
    sim.timed_mot_gain_buffs.clear()
    with explicit_battle_model(worker, raw, worker._continuous_stage):
        sim._fire_phase('motivationIncreased', is_direct=False)
        assert not sim.timed_gi_gain_buffs
        clone = sim.clone()
        clone._fire_phase('motivationIncreased', is_direct=True)
        assert clone.total_gi_gain_buff() == clone.total_mot_gain_buff() == .5
        assert not sim.timed_gi_gain_buffs and not sim.p_item_trigger_counts.get('EX:寝心地は良好')
        sim._fire_phase('motivationIncreased', is_direct=True)
        sim._fire_phase('motivationIncreased', is_direct=True)
        assert sim.timed_gi_gain_buffs == sim.timed_mot_gain_buffs == [(.5, 2, True)]
        sim.p_item_trigger_counts.pop('EX:寝心地は良好')
        sim.timed_gi_gain_buffs.clear()
        sim.timed_mot_gain_buffs.clear()
        from demo.sim.battle_simulator import TurnMultiplierSpec
        sim.turn_schedule[0] = TurnMultiplierSpec('Vo', 1.25)
        sim._fire_phase('motivationIncreased', is_direct=True)
        assert not sim.timed_gi_gain_buffs


def test_confirmed_card_uses_same_support_trigger_as_search(worker):
    worker.loadout['observed_support_items']=[{'name':'寝心地は良好','evidence':'actual Lab frame'}]
    raw=observation(worker)
    _prepare_model(worker,raw)
    sim=worker.agent.battle_planner._sim
    from auto_gakumas_state import commit_action
    action=worker.api.Action(**actions(raw)[1])  # 本番前夜+, a direct motivation increase.
    result=commit_action(worker,action)
    assert result['advanced']
    assert sim.p_item_trigger_counts['EX:寝心地は良好']==1
    assert sim.total_gi_gain_buff()==sim.total_mot_gain_buff()==.5


def test_vocal_supports_check_health_attribute_and_consume_once_per_clone(worker):
    from auto_gakumas_state import explicit_battle_model
    from demo.sim.battle_simulator import TurnMultiplierSpec

    items = [{'name': name, 'evidence': 'observed HIF P-item details'}
             for name in ('迷子のゆくえ', '天川ラーメン巡り')]
    worker.loadout['observed_support_items'] = items
    raw = observation(worker)
    _prepare_model(worker, raw)
    sim = worker.agent.battle_planner._sim
    before = (sim.buffs['motivation'], sim.card_uses_remaining)
    with explicit_battle_model(worker, raw, worker._continuous_stage):
        sim._fire_phase('startOfTurn')  # Dance does not trigger either item.
        assert (sim.buffs['motivation'], sim.card_uses_remaining) == before
        sim.turn_schedule[0] = TurnMultiplierSpec('Vo', 1.25)
        sim.stamina = sim.max_stamina
        sim._fire_phase('startOfTurn')
        assert sim.card_uses_remaining == before[1] + 1
        assert sim.buffs['motivation'] == before[0]
        assert not sim.p_item_trigger_counts.get('EX:迷子のゆくえ')
        clone = sim.clone()
        clone.stamina = clone.max_stamina // 2
        clone._fire_phase('startOfTurn')
        clone._fire_phase('startOfTurn')
        assert clone.buffs['motivation'] == before[0] + 2
        assert clone.buffs['halfCostTurns'] == 2
        assert clone.card_uses_remaining == before[1] + 1
        assert not sim.p_item_trigger_counts.get('EX:迷子のゆくえ')
        assert sim.buffs['motivation'] == before[0]


@pytest.mark.parametrize('items', [None, [{}], [{'name':'unknown','evidence':'frame'}],
    [{'name':'寝心地は良好','evidence':''}], [{'name':'寝心地は良好','evidence':'frame'}]*2])
def test_support_effect_needs_unique_supported_name_and_evidence(items):
    from auto_gakumas_state import validate_support_items
    with pytest.raises(BridgeError):
        validate_support_items(items)


def test_reward_ranking_after_confirmed_terminal_turn_retains_history(worker):
    _prepare_model(worker, observation(worker))
    request = {'op': 'rank_cards', 'candidates': [
        {'candidate_id': 1, 'card_id': 158, 'title': 'アイドル魂', 'desc': '', 'is_customized': False}]}
    assert worker.handle(request)['error']['code'] == 'invalid_scene'
    for _ in range(4):
        result = worker.handle({'op': 'action_receipt', 'kind': 'skip', 'confirmed': True})
        assert result['ok'], result
    assert worker.battle_finished()
    sim = worker.agent.battle_planner._sim
    assert worker.handle(request)['ok']
    assert worker.agent.battle_planner._sim is sim and worker._confirmed_action_count == 4
    worker.pending = ('unconfirmed', None)
    assert not worker.battle_finished()
    assert worker.handle(request)['error']['code'] == 'invalid_scene'


def test_real_customization_changes_persistent_trigger(worker):
    _prepare_model(worker, observation(worker))
    card = next(card.cfg for card in worker.agent.battle_planner._sim.hand if card.cfg.card_id == 305)
    assert card.customizations == {46: 1}
    patch = next(entry for entry in card.parsed_effects['actions'] if entry.get('anchor') == 'trigger')
    assert {'type': 'assignment', 'lhs': 'goodImpressionTurns', 'op': '+=',
            'rhs': {'type': 'number', 'value': 1}} in patch['actions']
    sim = worker.agent.battle_planner._sim
    before = sim.buffs['goodImpressionTurns']
    sim.play_card(2)
    # The card installs its "from now on" trigger after its own cardUsed phase.
    # Check the next card, rather than granting its new effect retroactively.
    assert sim.buffs['goodImpressionTurns'] == before
    sim.play_card(0)
    assert sim.buffs['goodImpressionTurns'] == before + 1
    with pytest.raises(BridgeError):
        validate_customizations(worker.db, {'305': {'levels': {'55': 1}}})


def test_failed_receipt_does_not_advance_then_confirmed_action_does(worker):
    raw = observation(worker)
    _prepare_model(worker, raw)
    result = worker.handle({'op': 'battle', 'observation': raw, 'legal_actions': actions(raw)})
    assert result['ok'], result
    decision = result['result']
    sim = worker.agent.battle_planner._sim
    before = (sim.turn, sim.stamina, [card.uid for card in sim.hand])
    response = worker.handle({'op': 'submitted', 'decision_id': decision['decision_id'],
                              'index': decision['choice_id'], 'confirmed': False})
    assert response['ok'] and not response['result']['advanced']
    assert before == (sim.turn, sim.stamina, [card.uid for card in sim.hand])
    result = worker.handle({'op': 'battle', 'observation': raw, 'legal_actions': actions(raw)})
    assert result['ok'], result
    decision = result['result']
    response = worker.handle({'op': 'submitted', 'decision_id': decision['decision_id'],
                              'index': decision['choice_id'], 'confirmed': True})
    assert response['ok'] and response['result']['advanced'], response
    assert worker._confirmed_action_count == 1
    assert before != (sim.turn, sim.stamina, [card.uid for card in sim.hand])


def test_visible_zero_and_buff_decrease_override_prediction(worker):
    raw = observation(worker)
    _prepare_model(worker, raw)
    changed = copy.deepcopy(raw)
    changed.update(stamina=0, genki=0, score=0)
    changed['buffs']['motivation'] = 0
    sim = worker.agent.battle_planner._sim
    sim.score = 100
    sync_observation(worker, worker.agent.battle_planner, worker.api.Observation(**changed), [])
    assert sim.stamina == sim.genki == sim.score == sim.buffs['motivation'] == 0
    assert worker._state_corrections['score'] == {'predicted': 100, 'observed': 0}


def test_external_drink_advances_once_and_unknown_name_rejects(worker):
    row = worker.db.get_drink_by_id(13)
    drink = {'drink_id': 13, 'name': row['name'], 'playable': True,
             'bbox': {'xmin': 20, 'ymin': 1160, 'xmax': 80, 'ymax': 1220}}
    _prepare_model(worker, observation(worker, drinks=[drink]))
    result = worker.handle({'op': 'action_receipt', 'kind': 'drink', 'name': row['name'], 'confirmed': True})
    assert result['ok'] and result['result']['advanced'], result
    assert not worker.agent.battle_planner._sim.available_drinks
    again = worker.handle({'op': 'action_receipt', 'kind': 'drink', 'name': row['name'], 'confirmed': True})
    assert again['error']['code'] == 'unknown_drink'


def test_unconfirmed_skip_and_unseen_turn_are_not_history(worker):
    raw = observation(worker)
    _prepare_model(worker, raw)
    response = worker.handle({'op': 'action_receipt', 'kind': 'skip', 'confirmed': False})
    assert response['ok'] and not response['result']['advanced']
    raw.update(turn=2, turns_remaining=3)
    with pytest.raises(BridgeError, match='predicts turn 1'):
        sync_observation(worker, worker.agent.battle_planner, worker.api.Observation(**raw), [])
    response = worker.handle({'op': 'action_receipt', 'kind': 'skip', 'confirmed': True})
    assert response['ok'] and response['result']['predicted_remaining'] == 3, response


def test_temporary_effect_expires_in_rollout_without_mutating_live_hand(worker):
    from auto_gakumas_state import explicit_battle_model
    raw = observation(worker)
    _prepare_model(worker, raw)
    planner = worker.agent.battle_planner
    row = worker.db.get_card_by_id(158)
    worker._observed_effects = {0: {'template_id': 158, 'name': row['name'] + ' [current hand]',
                                   'parsed_effects': json.loads(row['parsed_effects_json']), 'observed_cost': 0}}
    sync_observation(worker, planner, worker.api.Observation(**raw), [])
    live = planner._sim
    current = live.hand[0]
    assert hasattr(current.cfg, '_ex_owned_config')
    assert live._effective_cost(current.cfg)[1] == 0
    assert live._effective_cost(current.cfg._ex_owned_config)[1] > 0
    clone = live.clone()
    with explicit_battle_model(worker, raw, stage()):
        clone.step('end_turn', -1)
    assert clone.turn == live.turn + 1
    assert all(not hasattr(card.cfg, '_ex_owned_config') for card in clone._all_instances.values())
    assert hasattr(current.cfg, '_ex_owned_config')
    worker._observed_effects = {}
    sync_observation(worker, planner, worker.api.Observation(**raw), [])
    assert live.hand[0].cfg.name == row['name']
    assert live.hand[0].uid == current.uid


@pytest.mark.parametrize('bonus', [200, 270])
def test_observed_customized_card_is_not_applied_twice(worker, bonus):
    from auto_gakumas_effective_cards import reconcile_description
    loadout = copy.deepcopy(worker.loadout)
    loadout['deck_ids'][0] = 778
    loadout['card_customizations']['778'] = {'levels': {'106': 1}, 'evidence': 'official option 106'}
    worker._init({'loadout': loadout})
    worker._continuous_stage = stage()
    raw = observation(worker)
    row = worker.db.get_card_by_id(778)
    raw['cards'][0].update(card_id=778, name=row['name'], upgraded=True, customized=True, customization_count=1)
    _prepare_model(worker, raw)
    parsed, _ = reconcile_description(row, row['description'].replace('100%', '130%').replace('200%', f'{bonus}%'))
    worker._observed_effects = {0: {'template_id': 778, 'name': row['name'], 'parsed_effects': parsed, 'observed_cost': 5}}
    planner = worker.agent.battle_planner
    sync_observation(worker, planner, worker.api.Observation(**raw), [])
    cfg = planner._sim.hand[0].cfg
    assert cfg.customizations == {106: 1}
    assert cfg.parsed_effects['actions'][1]['actions'][0]['rhs']['right']['value'] == 1.3
    assert cfg.parsed_effects['actions'][0]['actions'][0]['args'][0]['value'] == bonus / 100
    assert hasattr(cfg, '_ex_owned_config') == (bonus != 200)
    worker._observed_effects = {}
    sync_observation(worker, planner, worker.api.Observation(**raw), [])
    restored = planner._sim.hand[0].cfg
    assert restored.parsed_effects['actions'][0]['actions'][0]['args'][0]['value'] == 2
    assert restored.parsed_effects['actions'][1]['actions'][0]['rhs']['right']['value'] == 1.3


@pytest.mark.parametrize('half,double,expected', [(1, 0, 1), (0, 1, 4), (1, 1, 2)])
def test_tooltip_base_cost_is_scaled_once(worker, half, double, expected):
    raw = observation(worker)
    raw['buffs'].update(halfCostTurns=half, doubleCostTurns=double)
    _prepare_model(worker, raw)
    row = worker.db.get_card_by_id(158)
    worker._observed_effects = {0: {'template_id': 158, 'name': row['name'],
                                   'parsed_effects': json.loads(row['parsed_effects_json']), 'observed_cost': 2}}
    sync_observation(worker, worker.agent.battle_planner, worker.api.Observation(**raw), [])
    sim = worker.agent.battle_planner._sim
    assert sim._effective_cost(sim.hand[0].cfg)[1] == expected
    assert sim.hand[0].cfg.parsed_effects['cost'][0]['actions'][0]['rhs']['value'] == 2


def test_confirmed_draw_upgrade_tracks_actual_draw_and_preserves_deck_size(worker):
    from auto_gakumas_state import commit_action, current_owned_ids
    loadout = copy.deepcopy(worker.loadout)
    loadout.update(deck_ids=[253, 650, 672, 674, 676], card_customizations={})
    worker._init({'loadout': loadout})
    worker._continuous_stage = stage()
    raw = observation(worker)
    for card, cid in zip(raw['cards'], [253, 650, 672]):
        row = worker.db.get_card_by_id(cid)
        card.update(card_id=cid, name=row['name'], upgraded=bool(row['upgraded']),
                    customized=False, customization_count=0)
    _prepare_model(worker, raw)
    sim = worker.agent.battle_planner._sim
    uid = next(card.uid for card in sim.hand if card.cfg.card_id == 650)
    action = worker.api.Action(**actions(raw)[0])
    commit_action(worker, action)
    assert sim._all_instances[uid].cfg.card_id == worker.db.get_card_by_id(650)['upgraded_id']
    assert worker._drawn_upgrade_count == 1
    # Pick the opposite of the simulator's unobserved random draw.
    simulated_draw = next(card.cfg.card_id for card in sim.hand if card.cfg.card_id in (674, 676))
    actual_draw = 676 if simulated_draw == 674 else 674
    observed_ids = [worker.db.get_card_by_id(cid)['upgraded_id'] for cid in (650, 672, actual_draw)]
    assert all(cid in current_owned_ids(worker) for cid in observed_ids)
    for card, cid in zip(raw['cards'], observed_ids):
        row = worker.db.get_card_by_id(cid)
        card.update(card_id=cid, name=row['name'], upgraded=True)
    sync_observation(worker, worker.agent.battle_planner, worker.api.Observation(**raw), [])
    assert [card.cfg.card_id for card in sim.hand] == observed_ids
    assert worker._drawn_upgrade_count == 0
    assert len(sim._all_instances) == 5
    assert sum(len(pile) for pile in (sim.hand, sim.draw_pile, sim.discard_pile, sim.exhaust_pile)) == 5
    assert sim._all_instances[uid].cfg.card_id == observed_ids[0]


def test_generated_trouble_requires_confirmed_card_action(worker):
    from auto_gakumas_state import commit_action, current_owned_ids
    loadout = copy.deepcopy(worker.loadout)
    loadout.update(deck_ids=[713, 650, 672, 674, 676], card_customizations={})
    worker._init({'loadout': loadout})
    worker._continuous_stage = stage()
    raw = observation(worker)
    for card, cid in zip(raw['cards'], [713, 650, 672]):
        row = worker.db.get_card_by_id(cid)
        card.update(card_id=cid, name=row['name'], upgraded=bool(row['upgraded']),
                    customized=False, customization_count=0)
    _prepare_model(worker, raw)
    assert 23 not in current_owned_ids(worker)
    altered = copy.deepcopy(raw)
    altered['cards'][0].update(card_id=23, name=worker.db.get_card_by_id(23)['name'])
    with pytest.raises(BridgeError, match='no owned instance'):
        sync_observation(worker, worker.agent.battle_planner, worker.api.Observation(**altered), [])
    commit_action(worker, worker.api.Action(**actions(raw)[0]))
    assert 23 in current_owned_ids(worker)
    assert len(worker.agent.battle_planner._sim._all_instances) == 6


def test_green_juice_reconciles_actual_generated_card_once(worker):
    from auto_gakumas_state import current_owned_ids
    row = worker.db.get_drink_by_id(19)
    drink = {'drink_id': 19, 'name': row['name'], 'playable': True,
             'bbox': {'xmin': 20, 'ymin': 1160, 'xmax': 80, 'ymax': 1220}}
    raw = observation(worker, drinks=[drink])
    _prepare_model(worker, raw)
    sim = worker.agent.battle_planner._sim
    assert 177 not in current_owned_ids(worker)
    reply = worker.handle({'op': 'action_receipt', 'kind': 'drink', 'name': row['name'], 'confirmed': True})
    assert reply['ok'], reply
    assert 177 in current_owned_ids(worker)
    assert len(sim._all_instances) == 8  # Actual identity is not guessed.
    raw['drinks'] = []
    extra = copy.deepcopy(raw['cards'][0])
    extra.update(card_id=68, name=worker.db.get_card_by_id(68)['name'], customized=False, customization_count=0)
    raw['cards'].append(extra)
    with pytest.raises(BridgeError, match='SSR'):
        sync_observation(worker, worker.agent.battle_planner, worker.api.Observation(**raw), [])
    assert len(sim._all_instances) == 8
    extra.update(card_id=177, name=worker.db.get_card_by_id(177)['name'], upgraded=True)
    sync_observation(worker, worker.agent.battle_planner, worker.api.Observation(**raw), [])
    assert [card.cfg.card_id for card in sim.hand] == [158, 131, 305, 177]
    assert len(sim._all_instances) == 9
    assert worker._generated_ssr_pending is None
    sync_observation(worker, worker.agent.battle_planner, worker.api.Observation(**raw), [])
    assert len(sim._all_instances) == 9
