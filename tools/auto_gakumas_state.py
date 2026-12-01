"""Explicit stage models and observation-authoritative continuous battle state."""
from __future__ import annotations

import json
import math
import hashlib
import dataclasses
from types import MethodType
from contextlib import contextmanager


def validate_stage(value):
    from auto_gakumas_worker import BridgeError, require_int, require_object
    stage = require_object(value, 'stage', ('scenario_id', 'kind', 'total_turns', 'turn_schedule', 'schedule_source'))
    if stage['scenario_id'] not in ('hif_selection', 'hif_honsen', 'hif') or stage['kind'] not in ('lesson', 'exam'):
        raise BridgeError('unsupported_stage', 'stage must identify HIF selection/honsen and lesson/exam')
    require_int(stage['total_turns'], 'stage.total_turns', 1, 99)
    if stage['schedule_source'] not in ('observed', 'explicit_model'):
        raise BridgeError('missing_provenance', 'stage schedule_source must be observed or explicit_model')
    schedule = stage['turn_schedule']
    if not isinstance(schedule, list) or len(schedule) != stage['total_turns']:
        raise BridgeError('invalid_stage', 'Supply one explicit multiplier for each modeled turn')
    for entry in schedule:
        require_object(entry, 'stage.turn_schedule[]', ('attribute', 'multiplier'))
        if entry['attribute'] not in ('Vo', 'Da', 'Vi'):
            raise BridgeError('invalid_stage', 'Unknown turn attribute')
        value = entry['multiplier']
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= 200:
            raise BridgeError('invalid_stage', 'Turn multiplier must be a positive finite factor, e.g. 125%=1.25')
    return stage


def validate_customizations(db, configurations):
    """Resolve only the official per-card options; unknown IDs must not become no-ops."""
    from auto_gakumas_worker import BridgeError, require_int, require_object
    result = {}
    for raw_id, metadata in configurations.items():
        if not str(raw_id).isdigit() or not (row := db.get_card_by_id(int(raw_id))):
            raise BridgeError('unknown_card', 'Customization card ID is not in the pinned catalog')
        metadata = require_object(metadata, 'card_customizations[]')
        if set(metadata) - {'levels', 'evidence'} or not metadata.get('levels'):
            raise BridgeError('unverified_customization', 'Use official customization levels plus optional recognition evidence')
        levels = require_object(metadata['levels'], 'customization.levels')
        available = json.loads(row.get('available_customization_ids_json') or '[]')
        clean = {}
        for key, level in levels.items():
            if not str(key).isdigit() or int(key) not in available:
                raise BridgeError('invalid_customization', f'Customization {key} is not available on card {raw_id}')
            spec = db.get_customization_by_id(int(key))
            if not spec:
                raise BridgeError('invalid_customization', 'Customization definition is missing')
            require_int(level, f'customization.{key}', 1, int(spec['max_level']))
            clean[int(key)] = level
        result[int(raw_id)] = {'levels': clean, **({'evidence': metadata['evidence']} if 'evidence' in metadata else {})}
    return result


def validate_support_items(items):
    """Explicitly observed support effects absent from the pinned library."""
    from auto_gakumas_worker import BridgeError
    if not isinstance(items, list):
        raise BridgeError('invalid_support_items', 'observed_support_items must be a list')
    names = set()
    for item in items:
        if (not isinstance(item, dict) or set(item) != {'name', 'evidence'}
                or item['name'] not in ('寝心地は良好', '迷子のゆくえ', '天川ラーメン巡り')
                or not isinstance(item['evidence'], str) or not item['evidence'].strip()
                or item['name'] in names):
            raise BridgeError('unmodeled_support_item', 'Supply a unique supported item name and observed effect evidence')
        names.add(item['name'])
    return items


def apply_support_phase(sim, items, phase, direct):
    attribute = sim.current_turn_spec().attribute
    for item in items:
        # Reuse the simulator's cloned, per-battle trigger counters. A support
        # trigger in a search branch must not consume the live battle's use.
        key = 'EX:' + item['name']
        if sim.p_item_trigger_counts.get(key, 0):
            continue
        if item['name'] == '寝心地は良好':
            if phase != 'motivationIncreased' or not direct or attribute != 'Da':
                continue
            sim.p_item_trigger_counts[key] = 1
            fresh = not sim.in_unfresh_phase
            sim.timed_gi_gain_buffs.append((.5, 2, fresh))
            sim.timed_mot_gain_buffs.append((.5, 2, fresh))
            continue
        if phase != 'startOfTurn' or attribute != 'Vo':
            continue
        if item['name'] == '迷子のゆくえ' and sim.stamina*2 > sim.max_stamina:
            continue
        sim.p_item_trigger_counts[key] = 1
        effects = (('motivation', 2), ('halfCostTurns', 2)) if item['name'] == '迷子のゆくえ' else (('cardUsesRemaining', 1),)
        previous_phase = sim.phase
        try:
            sim.phase = 'startOfTurn'
            for variable, value in effects:
                sim._exec_single_action({'type': 'assignment', 'lhs': variable, 'op': '+=',
                                         'rhs': {'type': 'number', 'value': value}})
        finally:
            sim.phase = previous_phase


@contextmanager
def support_model(items):
    """Use identical support semantics in search and confirmed-action replay."""
    if not items:
        yield
        return
    from demo.sim.battle_simulator import DIRECT_CHANGE_PHASES, HeadlessBattleSimulator
    original = HeadlessBattleSimulator._fire_phase
    def phase_with_support(sim, phase, **kwargs):
        direct = kwargs.get('is_direct')
        if direct is None:
            direct = sim.phase in DIRECT_CHANGE_PHASES or sim._active_reservation_is_card
        result = original(sim, phase, **kwargs)
        apply_support_phase(sim, items, phase, direct)
        return result
    HeadlessBattleSimulator._fire_phase = phase_with_support
    try:
        yield
    finally:
        HeadlessBattleSimulator._fire_phase = original


def exact_config(worker, raw, stage, original, **arguments):
    """Keep upstream card/P-item DSL, replace its synthetic stage/initial-stat defaults."""
    cfg = original(**arguments)
    from demo.sim.battle_simulator import TurnMultiplierSpec
    schedule = [TurnMultiplierSpec(item['attribute'], float(item['multiplier'])) for item in stage['turn_schedule']]
    buffs = raw['buffs']
    return dataclasses.replace(
        cfg, scenario_id=stage['scenario_id'], stage_name=f"{stage['scenario_id']} {stage['kind']}",
        idol_stats=dict(raw['idol_stats']), initial_stamina=raw['stamina'], max_stamina=raw['max_stamina'],
        initial_genki=raw['genki'], initial_good_impression=buffs['goodImpressionTurns'],
        initial_motivation=buffs['motivation'], initial_good_condition=buffs['goodConditionTurns'],
        initial_perfect_condition=buffs['perfectConditionTurns'], initial_concentration=buffs['concentration'],
        total_turns=stage['total_turns'], turn_schedule=schedule, randomize_turn_schedule=False,
        extra_notes=[*cfg.extra_notes, 'EX explicit stage schedule; current state reconciled from observation'],
    )


def sync_observation(worker, planner, obs, legal_actions):
    """Reconcile visible state without upstream's floors, max(), or OCR-counter guesses."""
    from auto_gakumas_worker import BridgeError
    from demo.sim.battle_simulator import _make_drink_config
    sim = planner._sim
    if sim is None:
        raise BridgeError('uninitialized_battle', 'Simulator is not initialized')
    # The pinned search uses million-point honsen scaling.
    # Selection replay overestimated low-score leaves; use its full terminal
    # rollouts for selection, retaining PPO priors and the same ISMCTS search.
    search = getattr(planner, '_ismcts', None)
    if worker._continuous_stage['scenario_id'] == 'hif_selection' and search is not None:
        search.cfg = dataclasses.replace(search.cfg, value_weight=0.0, rollout_depth=0)
    expected_turn = int(obs.turn)
    if worker.battle_started and expected_turn != sim.turn:
        raise BridgeError('history_transition_mismatch', f'Confirmed action predicts turn {sim.turn}, observed turn is {expected_turn}')
    corrections = {}
    for key in ('turn', 'turns_remaining', 'stamina', 'max_stamina', 'genki', 'score', 'card_uses_remaining'):
        actual = int(getattr(obs, key))
        prior = getattr(sim, key)
        if prior != actual:
            corrections[key] = {'predicted': prior, 'observed': actual}
        setattr(sim, key, actual)
    sim.turns_elapsed = max(0, expected_turn - 1)
    for key, value in obs.buffs.items():
        if sim.buffs.get(key, 0) != value:
            corrections[key] = {'predicted': sim.buffs.get(key, 0), 'observed': value}
        sim.buffs[key] = value
    planner._pending_step_feedback = None
    planner._last_turns_remaining = planner._last_raw_obs_turns_remaining = obs.turns_remaining
    planner._last_trusted_obs_score = obs.score
    # UIDs and one-shot memory/P-item triggers survive successful receipts.
    for instance in sim._all_instances.values():
        if hasattr(instance.cfg, '_ex_owned_config'):
            instance.cfg = instance.cfg._ex_owned_config
    reconcile_drawn_upgrades(worker, obs.cards)
    taken, hand = set(), []
    for index, card in enumerate(obs.cards):
        instance = planner._find_or_create_card_instance(card, taken)
        effect = getattr(worker, '_observed_effects', {}).get(index)
        if effect is not None:
            from demo.sim.battle_simulator import _make_card_config
            from auto_gakumas_effective_cards import effective_config
            original = instance.cfg
            template = _make_card_config(worker.db, effect['template_id'])
            instance.cfg = effective_config(original, template, effect['parsed_effects'], effect['name'])
            observed_cost = effect.get('observed_cost')
            if observed_cost is not None:
                import copy
                costs = effect['parsed_effects'].get('cost', [])
                if (len(costs) != 1 or len(costs[0].get('actions', [])) != 1
                        or costs[0]['actions'][0].get('op') != '-='
                        or costs[0]['actions'][0].get('rhs', {}).get('type') != 'number'):
                    raise BridgeError('unsupported_effect_cost', '临时费用不是可核对的单项消耗')
                # The tooltip shows the card's base cost. Its footer shows
                # the payable cost after half/double-cost buffs. Apply the
                # observed base once and let the simulator apply those buffs;
                # inverse-searching the payable cost double-counts discounts.
                parsed = copy.deepcopy(effect['parsed_effects'])
                parsed['cost'][0]['actions'][0]['rhs']['value'] = observed_cost
                instance.cfg = effective_config(original, template, parsed, effect['name'])
            # Detail OCR describes the complete effective card, including its
            # permanent customization. Do not apply customization patches a
            # second time, or classify an unchanged customized card as a
            # temporary upgrade. Keep the owned metadata for future draws.
            if instance.cfg.parsed_effects == original.parsed_effects and template.card_id == original.card_id:
                instance.cfg = original
            else:
                instance.cfg._ex_owned_config = original
        taken.add(instance.uid)
        hand.append(instance)
    # Simulated draws are determinizations. A predicted but unseen card stays
    # in the unknown draw pool, never becomes a fabricated observed discard.
    sim.draw_pile.extend(card for card in sim.hand if card.uid not in taken)
    sim.hand = hand
    sim.available_drinks = [_make_drink_config(worker.db, drink.drink_id) for drink in obs.drinks]
    for item_id, remaining in obs.p_item_remaining_counts.items():
        item = next((item for item in sim.config.p_items if item.item_id == int(item_id)), None)
        if item is None or item.max_triggers is None or not 0 <= remaining <= item.max_triggers:
            raise BridgeError('unsupported_item_counter', 'Counters must identify a modeled finite-use P-item by its catalog ID')
        sim.p_item_trigger_counts[item.item_id] = item.max_triggers - remaining
    worker._state_corrections = corrections
    worker._drawn_upgrade_count = 0
    worker._upgrade_hand_observation = False


@contextmanager
def explicit_battle_model(worker, raw, stage):
    """Scope adapter hooks to this single synchronous planner call; source files remain pinned."""
    module = worker.api.planner_module
    planner = worker.agent.battle_planner
    original_build = module.build_live_battle_config
    original_sync = planner._sync_sim_to_observation
    from demo.sim.battle_simulator import HeadlessBattleSimulator
    original_step = HeadlessBattleSimulator.step
    support_items = worker.loadout.get('observed_support_items', [])
    def step_with_current_effects(sim, *args, **kwargs):
        previous_turn = sim.turn
        result = original_step(sim, *args, **kwargs)
        expire_current_effects(sim, previous_turn)
        return result
    digest = hashlib.sha256(json.dumps({'stage': stage, 'support_items': support_items}, sort_keys=True).encode()).hexdigest()
    if getattr(worker, '_stage_model_digest', None) != digest:
        if worker.battle_started:
            from auto_gakumas_worker import BridgeError
            raise BridgeError('changed_stage', 'Stage schedule changed during a battle')
        planner._trained_policy_cache.clear()
        planner._week_policy_cache.clear()
        planner.cfg.policy_cache_dir = str(worker.cache / digest)
        worker._stage_model_digest = digest
    module.build_live_battle_config = lambda **arguments: exact_config(worker, raw, stage, original_build, **arguments)
    planner._sync_sim_to_observation = MethodType(lambda self, obs, actions: sync_observation(worker, self, obs, actions), planner)
    HeadlessBattleSimulator.step = step_with_current_effects
    try:
        with support_model(support_items):
            yield
    finally:
        module.build_live_battle_config = original_build
        planner._sync_sim_to_observation = original_sync
        HeadlessBattleSimulator.step = original_step


def expire_current_effects(sim, previous_turn):
    """Previewed support effects apply to this hand, not future random draws."""
    held = {instance.uid for instance in sim.hand} if sim.turn == previous_turn else set()
    for instance in sim._all_instances.values():
        if instance.uid not in held and hasattr(instance.cfg, '_ex_owned_config'):
            instance.cfg = instance.cfg._ex_owned_config


def current_owned_ids(worker):
    """Card identities after confirmed actions, including generated cards."""
    if not worker.battle_started:
        return list(worker.loadout['deck_ids'])
    sim = worker.agent.battle_planner._sim
    configs = [getattr(card.cfg, '_ex_owned_config', card.cfg) for card in sim._all_instances.values()]
    if getattr(worker, '_upgrade_hand_observation', False):
        # A confirmed upgradeHand applies to every card still in this hand,
        # including the real draw whose identity the simulator could not know.
        return [cfg.upgraded_id if not cfg.upgraded and cfg.upgraded_id else cfg.card_id for cfg in configs]
    ids = [cfg.card_id for cfg in configs]
    if getattr(worker, '_drawn_upgrade_count', 0):
        ids.extend(cfg.upgraded_id for cfg in configs if not cfg.upgraded and cfg.upgraded_id)
    if getattr(worker, '_generated_ssr_pending', None) is not None:
        ids.extend(generated_ssr_ids(worker))
    return ids


def generated_ssr_ids(worker):
    return {row['id'] for row in worker.db.connection.execute(
        "SELECT id FROM cards WHERE rarity='SSR' AND upgraded=1 AND plan IN (?, 'free') AND source_type='produce'",
        (worker.loadout['plan'],))}


def reconcile_generated_ssr(worker, cards):
    """Resolve a confirmed random generation from the next complete hand."""
    from collections import Counter

    from auto_gakumas_worker import BridgeError
    pending = getattr(worker, '_generated_ssr_pending', None)
    if pending is None:
        return
    seen = Counter(card.card_id for card in cards)
    prior = Counter(pending)
    added = list((seen-prior).elements())
    if prior-seen or len(added) != 1 or added[0] not in generated_ssr_ids(worker):
        raise BridgeError('unconfirmed_generation', '青汁使用后的完整手牌未确认一张新生成的强化 SSR')
    from demo.sim.battle_simulator import _make_card_config
    sim = worker.agent.battle_planner._sim
    sim.draw_pile.append(sim._new_instance(_make_card_config(worker.db, added[0])))
    worker._generated_ssr_pending = None


def reconcile_drawn_upgrades(worker, cards):
    """Assign confirmed draw-then-upgrade effects to observed draws, not RNG guesses."""
    from collections import Counter

    from auto_gakumas_worker import BridgeError
    sim = worker.agent.battle_planner._sim
    reconcile_generated_ssr(worker, cards)
    remaining = getattr(worker, '_drawn_upgrade_count', 0)
    available = Counter(card.cfg.card_id for card in sim._all_instances.values())
    changes = []
    used = set()
    for card in cards:
        cid = card.card_id
        if available[cid]:
            available[cid] -= 1
            continue
        candidates = [instance for instance in sim._all_instances.values()
                      if instance.uid not in used and not instance.cfg.upgraded
                      and instance.cfg.upgraded_id == cid and available[instance.cfg.card_id]]
        if remaining <= 0 or not candidates:
            raise BridgeError('unconfirmed_card_change', 'Observed card has no owned instance or confirmed generation/upgrade')
        instance = candidates[0]
        changes.append((instance, cid))
        used.add(instance.uid)
        available[instance.cfg.card_id] -= 1
        remaining -= 1
    for instance, cid in changes:
        cfg = instance.cfg
        instance.cfg = sim._get_card_config_cached(
            cid, force_initial_hand_override=cfg.force_initial_hand,
            exiles_trouble_on_play=cfg.exiles_trouble_on_play,
            free_extra_use_first_play=cfg.free_extra_use_first_play,
            memory_extra_use_limit=cfg.memory_extra_use_limit,
            memory_draw_on_play=cfg.memory_draw_on_play,
            customizations=cfg.customizations, custom_modifiers=cfg.custom_modifiers)
    worker._drawn_upgrade_count = remaining


def commit_action(worker, action):
    """Advance exactly one confirmed action; do not use upstream's swallowed-exception notifier."""
    from auto_gakumas_worker import BridgeError
    planner = worker.agent.battle_planner
    sim = planner._sim
    if sim is None or sim.turns_remaining <= 0:
        raise BridgeError('missing_battle_state', 'Cannot record an action without an active modeled battle')
    payload = action.payload or {}
    kind = action.action_type
    if kind == 'play_card':
        indices = [i for i, card in enumerate(sim.hand) if card.cfg.card_id == payload.get('card_id')]
        slot = payload.get('hand_slot')
        index = slot if slot in indices else (indices[0] if len(indices) == 1 else None)
        if index is None or not sim.can_play_card(sim.hand[index]):
            raise BridgeError('receipt_model_mismatch', 'Confirmed card is not uniquely playable in the synchronized hand')
        operation = 'card'
    elif kind == 'use_drink':
        indices = [i for i, drink in enumerate(sim.available_drinks) if drink.drink_id == payload.get('drink_id')]
        if not indices or not sim.can_use_drink(sim.available_drinks[indices[0]]):
            raise BridgeError('receipt_model_mismatch', 'Confirmed drink is unavailable in the synchronized inventory')
        index, operation = indices[0], 'drink'
    elif kind == 'end_turn':
        index, operation = -1, 'end_turn'
    else:
        raise BridgeError('invalid_receipt', 'Unsupported confirmed action')
    backup = sim.clone(keep_logs=True)
    try:
        known_hand = {card.uid for card in sim.hand}
        hand_upgrade = kind == 'play_card' and any(
            act.get('type') == 'identifier' and act.get('name') == 'upgradeHand'
            for block in sim.hand[index].cfg.parsed_effects.get('actions', [])
            if not block.get('condition') and not block.get('conditions')
            for act in block.get('actions', []))
        previous_turn = sim.turn
        with support_model(worker.loadout.get('observed_support_items', [])):
            sim.step(operation, index)
        expire_current_effects(sim, previous_turn)
        if kind == 'use_drink' and payload.get('drink_id') == 19:
            # The pinned simulator has no implementation of this drink's
            # random generation. The next complete hand supplies its result.
            if (getattr(worker, '_generated_ssr_pending', None) is not None
                    or len(known_hand) >= sim.MAX_HAND_SIZE
                    or set(sim._all_instances) != set(backup._all_instances)):
                raise BridgeError('generation_model_mismatch', '青汁生成与当前手牌或固定引擎实现不一致')
            worker._generated_ssr_pending = [card.cfg.card_id for card in backup.hand]
        # The simulator randomizes unknown draws. Their identities are not
        # observed history; retain the effect count until the next hand read.
        for uid, instance in sim._all_instances.items():
            prior = backup._all_instances.get(uid)
            if prior is None or uid in known_hand:
                continue
            cfg = getattr(prior.cfg, '_ex_owned_config', prior.cfg)
            if not cfg.upgraded and cfg.upgraded_id == instance.cfg.card_id:
                instance.cfg = cfg
        if hand_upgrade and sim.turn == previous_turn:
            worker._upgrade_hand_observation = True
            worker._drawn_upgrade_count = sum(card.uid not in known_hand for card in sim.hand)
    except Exception:
        planner._sim = backup
        raise
    planner._pending_step_feedback = None
    worker._confirmed_action_count = getattr(worker, '_confirmed_action_count', 0) + 1
    return {'advanced': True, 'engine': 'auto_gakumas', 'confirmed_actions': worker._confirmed_action_count,
            'predicted_turn': sim.turn, 'predicted_remaining': sim.turns_remaining}
