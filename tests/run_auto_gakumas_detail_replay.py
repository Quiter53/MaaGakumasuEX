"""Replay real selected-card effects and five overlapping cards without inputs."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from auto_gakumas_effective_cards import resolve_detail_frame
from auto_gakumas_frames import MaaOCR, map_candidates
from auto_gakumas_hand import read_hand
from auto_gakumas_worker import BUFF_KEYS, PolicyWorker, load_upstream


def replay_third_exam_start(source, fixtures, output):
    loadout = json.loads((ROOT / 'tests/fixtures/auto_gakumas/hif_hiro125_synthetic.json').read_text('utf-8'))['loadout']
    multipliers = {'Vo':32.94, 'Da':18.36, 'Vi':18.05}
    loadout.update(scenario_id='hif_selection', battle_id='third-exam-opening-replay',
        deck_ids=[585,181,130,778,742,171,520,174,178,136,136,122,296,139,127,299,713,711],
        idol_stats={'vocal':2095,'dance':896,'visual':1046}, card_customizations={},
        card_memory_hooks={str(cid):{'free_extra_use_first_play':True,'extra_use_limit':1,'draw_on_play':1} for cid in (897,136)},
        p_items=[{'item_id':386}], observed_support_items=[{'name':'寝心地は良好','evidence':'selection3-exam3-pitems-final.png'}],
        stage={'scenario_id':'hif_selection','kind':'exam','total_turns':12,'schedule_source':'observed',
               'turn_schedule':[{'attribute':attr,'multiplier':multipliers[attr]} for attr in ['Vo','Vo','Da','Da','Vo','Vo','Da','Vi','Vi','Vi','Da','Vo']]},
        battle_start={'total_turns':12,'max_stamina':42,'week':20,'card_uses_remaining':2,
            'buffs':{**dict.fromkeys(BUFF_KEYS,0),'goodImpressionTurns':6,'motivation':12,'halfCostTurns':2},
            'p_item_remaining_counts':{},'drinks':[{'slot':i,'drink_id':cid,'playable':True} for i,cid in enumerate([18,12,25,12])],
            'provenance':{'source':'verified_pre_action_first_turn','reference':'selection3-exam3-ready.png'}})
    path=output.parent/'third-exam-loadout.json'
    path.write_text(json.dumps(loadout),encoding='utf-8')
    with tempfile.TemporaryDirectory() as cache:
        worker=PolicyWorker(source,cache,ppo_episodes=1,ismcts_simulations=2)
        try:
            request={'op':'frame_observe','loadout_path':str(path),'frame_path':str(fixtures/'selection3-exam3-ready.png'),
                'hand_details':[{'index':i,'box':box,'frame_path':str(fixtures/f'selection3-exam3-hand{i}.png')}
                    for i,box in enumerate([[48,883,188,249],[264,883,189,249],[481,883,189,249]])]}
            reply=worker.handle(request);assert reply['ok'],reply
            sim=worker.agent.battle_planner._sim
            assert [card.cfg.card_id for card in sim.hand]==[130,181,585]
            assert (sim.score,sim.stamina,sim.genki,sim.buffs['goodImpressionTurns'],sim.buffs['motivation'])==(0,9,13,6,12)
            assert len(sim.available_drinks)==4
            # Reuse a fully verified same-hand snapshot for a real calculation.
            request.update(op='frame_battle',candidates=[{'index':i,'name':name,'box':box} for i,(name,box) in enumerate(zip(
                ['本番前夜','虹色ドリーマー','夏夜に咲く思い出'],[d['box'] for d in request['hand_details']]))])
            request.pop('hand_details')
            reply=worker.handle(request);assert reply['ok'],reply
            assert reply['result']['index'] in (0,1,2)
            return {'hand':[130,181,585],'same_hand_cache_decision':True,'actual_opening':True}
        finally:
            worker.close()


def replay_generation(source, fixtures, output):
    loadout = json.loads((ROOT / 'tests/fixtures/auto_gakumas/hif_hiro125_synthetic.json').read_text('utf-8'))['loadout']
    multipliers = {'Vo': 16.2, 'Da': 11.52, 'Vi': 9.72}
    loadout.update(scenario_id='hif_selection', battle_id='generation-replay',
                   deck_ids=[650, 747, 673, 742, 650, 133, 297, 139, 126, 713, 748, 747, 672, 672, 675, 253],
                   idol_stats={'vocal': 775, 'dance': 464, 'visual': 414},
                   card_memory_hooks={}, card_customizations={}, p_items=[{'item_id': 386}],
                   stage={'scenario_id': 'hif_selection', 'kind': 'exam', 'total_turns': 10, 'schedule_source': 'observed',
                          'turn_schedule': [{'attribute': attr, 'multiplier': multipliers[attr]}
                                            for attr in ['Vo', 'Vi', 'Da', 'Vo', 'Vo', 'Da', 'Vo', 'Vi', 'Da', 'Vo']]},
                   battle_start={'total_turns': 10, 'max_stamina': 42, 'week': 7, 'card_uses_remaining': 1,
                                 'buffs': {**dict.fromkeys(BUFF_KEYS, 0), 'motivation': 4}, 'p_item_remaining_counts': {},
                                 'drinks': [{'slot': 0, 'drink_id': 19, 'playable': True},
                                            {'slot': 1, 'drink_id': 14, 'playable': True}],
                                 'provenance': {'source': 'verified_pre_action_first_turn', 'reference': 'generation-before.png'}})
    path = output.parent / 'generation-loadout.json'
    path.write_text(json.dumps(loadout), encoding='utf-8')
    with tempfile.TemporaryDirectory() as cache:
        worker = PolicyWorker(source, cache, ppo_episodes=1, ismcts_simulations=2)
        try:
            request = {'op': 'frame_observe', 'loadout_path': str(path), 'frame_path': str(fixtures / 'generation-before.png')}
            result = worker.handle(request)
            assert result['ok'], result
            # Known titles alone do not authorize a calculation using stale
            # catalog effects. The runtime will collect these real details.
            pending = worker.handle(dict(request, op='frame_battle'))
            assert pending['error']['code'] == 'hand_details_required', pending
            assert pending['error']['details']['slots'], pending
            result = worker.handle({'op': 'action_receipt', 'kind': 'drink', 'name': '初星スペシャル青汁', 'confirmed': True})
            assert result['ok'], result
            boxes = [[19, 884, 186, 248], [183, 885, 189, 247], [346, 884, 192, 248], [510, 884, 190, 248]]
            request.update(frame_path=str(fixtures / 'generation-after.png'), hand_details=[
                {'index': i, 'box': box, 'frame_path': str(fixtures / f'generation-detail-{i}.png')}
                for i, box in enumerate(boxes)])
            result = worker.handle(request)
            assert result['ok'], result
            sim = worker.agent.battle_planner._sim
            assert [card.cfg.card_id for card in sim.hand] == [650, 673, 747, 177]
            assert len(sim._all_instances) == 17
            assert worker._confirmed_action_count == 1
            reward = reward_request(fixtures, path)
            assert worker.handle(reward)['error']['code'] == 'active_battle'
            while sim.turns_remaining:
                result = worker.handle({'op': 'action_receipt', 'kind': 'skip', 'confirmed': True})
                assert result['ok'], result
            count = worker._confirmed_action_count
            result = worker.handle(reward)
            assert result['ok'], result
            assert worker._confirmed_action_count == count and worker.agent.battle_planner._sim is sim
            return {'hand': [650, 673, 747, 177], 'owned_instances': 17, 'confirmed_drinks': 1,
                    'terminal_reward_ranked_without_reset': True}
        finally:
            worker.close()


def reward_request(fixtures, path):
    rows = [{'index': i, 'name': name, 'box': box} for i, (name, box) in enumerate([
        ('未知', [159, 822, 124, 124]), ('キラメキ', [297, 824, 122, 122]), ('励まし', [436, 824, 122, 122])])]
    return {'op': 'frame_reward', 'frame_path': str(fixtures / 'reward-unknown.png'),
               'loadout_path': str(path), 'candidates': rows,
               'reward_details': [{'index': i, 'box': row['box'],
                                  'frame_path': str(fixtures / f'reward-unknown-detail-{i}.png')}
                                 for i, row in enumerate(rows)]}


def replay_reward(source, fixtures, output):
    """A missing small-card title is resolved by the selected full title."""
    loadout = json.loads((ROOT / 'tests/fixtures/auto_gakumas/hif_hiro125_synthetic.json').read_text('utf-8'))['loadout']
    loadout.update(scenario_id='hif_selection', battle_id='reward-replay',
                   card_memory_hooks={}, card_customizations={}, p_items=[])
    path = output.parent / 'synthetic-reward-loadout.json'
    path.write_text(json.dumps(loadout), encoding='utf-8')
    request = reward_request(fixtures, path)
    rows = request['candidates']
    with tempfile.TemporaryDirectory() as cache:
        worker = PolicyWorker(source, cache, ppo_episodes=1, ismcts_simulations=2)
        try:
            result = worker.handle(request)
            assert result['ok'], result
            assert [card['card_id'] for card in result['result']['mapping']] == [133, 94, 68]
            request['reward_controls'] = {'week': 1, 'reroll_remaining': 4, 'reroll_attempts': 0}
            reroll = worker.handle(request)
            # ひなたぼっこ+ exhausts once: the upstream early-reroll rule keeps
            # it. A visible reroll button alone must not cause a reroll.
            assert reroll['ok'] and reroll['result']['reward_action'] == 'card', reroll
            request['reward_controls']['reroll_attempts'] = 3
            capped = worker.handle(request)
            assert capped['ok'] and capped['result']['reward_action'] == 'card', capped
            request['reward_controls'].update(reroll_attempts=0, reroll_remaining=0)
            exhausted = worker.handle(request)
            assert exhausted['ok'] and exhausted['result']['reward_action'] == 'card', exhausted
            request.pop('reward_controls')
            rows[0]['name'] = '励まし'
            assert worker.handle(request)['error']['code'] == 'reward_identity_mismatch'
            rows[0]['name'] = '未知'
            request['reward_details'][0]['box'] = rows[2]['box']
            assert worker.handle(request)['error']['code'] == 'reward_identity_mismatch'
            boxes = [[159, 823, 123, 123], [297, 824, 122, 122], [436, 824, 122, 122]]
            live_request = {'op': 'frame_reward', 'loadout_path': str(path),
                'frame_path': str(fixtures / 'selection3-day1-reward.png'),
                'reward_controls': {'week': 1, 'reroll_remaining': 4, 'reroll_attempts': 0},
                'candidates': [{'index': i, 'name': name, 'box': boxes[i]} for i, name in
                               enumerate(['やる気は満点', 'ふれあい', '止められない想い'])],
                'reward_details': [{'index': i, 'box': boxes[i],
                                    'frame_path': str(fixtures / f'selection3-day1-reward-detail-{i}.png')}
                                   for i in range(3)]}
            live = worker.handle(live_request)
            assert live['ok'] and live['result']['reward_action'] == 'card' and live['result']['index'] == 0, live
            assert [item['card_id'] for item in live['result']['mapping']] == [136, 123, 296]
            return result['result']
        finally:
            worker.close()


def replay_change(source, fixtures, output):
    loadout = json.loads((ROOT / 'tests/fixtures/auto_gakumas/hif_hiro125_synthetic.json').read_text('utf-8'))['loadout']
    loadout.update(scenario_id='hif_selection', battle_id='change-replay', card_memory_hooks={}, card_customizations={}, p_items=[])
    path = output.parent / 'synthetic-change-loadout.json'
    path.write_text(json.dumps(loadout), encoding='utf-8')
    boxes = [[159, 837, 124, 124], [298, 840, 121, 121], [436, 838, 124, 124]]
    request = {'op': 'frame_reward', 'reward_layout': 'change', 'loadout_path': str(path),
               'frame_path': str(fixtures / 'change-unselected.png'),
               'candidates': [{'index': i, 'name': '', 'box': box} for i, box in enumerate(boxes)],
               'reward_details': [{'index': i, 'box': box, 'frame_path': str(fixtures / f'change-detail-{i}.png')}
                                  for i, box in enumerate(boxes)]}
    with tempfile.TemporaryDirectory() as cache:
        worker = PolicyWorker(source, cache, ppo_episodes=1, ismcts_simulations=2)
        try:
            result = worker.handle(request)
            assert result['ok'], result
            assert [row['card_id'] for row in result['result']['mapping']] == [40, 134, 130]
            assert result['result']['index'] == 2
            request['frame_path'] = str(fixtures / 'pouch-yellow.png')
            assert worker.handle(request)['error']['code'] == 'invalid_scene'
            return result['result']
        finally:
            worker.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    api = load_upstream(args.source)
    db = api.DB(str(args.source / 'gakumas_library.db'))
    ocr = MaaOCR(ROOT / 'assets/resource/base')
    owned = [676, 128, 67, 742, 650, 650, 585, 136, 299, 68, 672, 672, 672, 674]
    records, rows = [], {}
    for index, cid in enumerate([742, 67, 650, 68, 585]):
        name = f'five-hand-detail-{index}.png'
        rgb = np.asarray(Image.open(args.fixtures / name).convert('RGB'))
        row, effect = resolve_detail_frame(db, owned, ocr, rgb)
        assert row['id'] == cid and effect is None, (name, row, effect)
        rows[index] = row
        records.append({'image': name, 'card_id': cid})
    rgb = np.asarray(Image.open(args.fixtures / 'exam1-five-hand.png').convert('RGB'))
    cards = read_hand(ocr, rgb, db, 'logic', effective_rows=rows)
    assert [card.card_id for card in cards] == [742, 67, 650, 68, 585]
    candidates = [{'index': i, 'name': '' if i == 2 else card.name.rstrip('+'),
                   'box': [card.bbox.xmin, card.bbox.ymin, card.bbox.width, card.bbox.height]}
                  for i, card in enumerate(cards)]
    mapped = map_candidates(candidates, cards, allow_unread_names=True)
    assert mapped[2].card_id == 650
    for name, cid, cost, edits in [('support-preview-motivation.png', 68, 4, []),
            ('support-preview-icon-overlap.png', 68, 4, []),
            ('support-preview-summer.png', 585, 3, []),
            ('support-preview-otome.png', 299, 3, [
            {'variable': 'goodImpressionTurns', 'before': 5, 'after': 6}])]:
        rgb = np.asarray(Image.open(args.fixtures / name).convert('RGB'))
        row, effect = resolve_detail_frame(db, owned, ocr, rgb)
        assert row['id'] == cid and effect['edits'] == edits, (name, row, effect)
        assert effect['observed_cost'] == cost
        if cid == 68:
            assert effect['template_id'] == 69
            assert [block['actions'][0]['rhs']['value'] for block in effect['parsed_effects']['actions']] == [4, 5]
        records.append({'image': name, 'card_id': cid, 'effect': effect})
    rgb = np.asarray(Image.open(args.fixtures / 'support-preview-added-genki.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, [748], ocr, rgb)
    assert row['id'] == 748 and effect['observed_cost'] == 1
    assert effect['edits'] == [{'variable': 'genki', 'before': 0, 'after': 1, 'kind': 'added'}]
    assert effect['parsed_effects']['actions'][0]['actions'][0]['lhs'] == 'genki'
    records.append({'image': 'support-preview-added-genki.png', 'card_id': 748, 'effect': effect})
    rgb = np.asarray(Image.open(args.fixtures / 'support-preview-signature-ratio.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, [742], ocr, rgb)
    assert row['id'] == 742 and effect['observed_cost'] == 2
    assert effect['edits'] == [{'variable': 'scoreRatio:goodImpressionTurns', 'before': 3.2, 'after': 3.6}]
    records.append({'image': 'support-preview-signature-ratio.png', 'card_id': 742, 'effect': effect})
    rgb = np.asarray(Image.open(args.fixtures / 'exam2-initial-hand-detail.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, [131, 253, 742], ocr, rgb)
    assert row['id'] == 131 and effect['observed_cost'] == 4 and effect['edits'] == []
    records.append({'image': 'exam2-initial-hand-detail.png', 'card_id': 131, 'effect': effect})
    rgb = np.asarray(Image.open(args.fixtures / 'exam2-wrapped-trigger.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, [128], ocr, rgb)
    assert row['id'] == 128 and effect['template_id'] == 129 and effect['observed_cost'] == 3
    assert effect['edits'] == []
    records.append({'image': 'exam2-wrapped-trigger.png', 'card_id': 128, 'effect': effect})
    rgb = np.asarray(Image.open(args.fixtures / 'exam2-base-cost-with-discount.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, [650], ocr, rgb)
    assert row['id'] == 650 and effect['template_id'] == 651 and effect['observed_cost'] == 2
    records.append({'image': 'exam2-base-cost-with-discount.png', 'card_id': 650, 'effect': effect})
    rgb = np.asarray(Image.open(args.fixtures / 'selection3-exam2-timed-percent.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, [778, 742, 171], ocr, rgb)
    assert row['id'] == 778 and effect['observed_cost'] == 5
    assert effect['edits'] == [
        {'variable': 'goodImpressionEffectRatio', 'before': 2.0, 'after': 2.7},
        {'variable': 'scoreRatio:goodImpressionTurns', 'before': 1.0, 'after': 1.3}]
    actions = effect['parsed_effects']['actions']
    assert actions[0]['actions'][0]['args'][1]['value'] == 4
    assert actions[1]['ttl'] == 4
    records.append({'image': 'selection3-exam2-timed-percent.png', 'card_id': 778, 'effect': effect})
    rgb = np.asarray(Image.open(args.fixtures / 'selection3-exam2-same-title-ratio.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, [778], ocr, rgb)
    assert row['id'] == 778 and effect['observed_cost'] == 5
    assert effect['edits'] == [{'variable': 'scoreRatio:goodImpressionTurns', 'before': 1.0, 'after': 1.3}]
    records.append({'image': 'selection3-exam2-same-title-ratio.png', 'card_id': 778, 'effect': effect})
    rgb = np.asarray(Image.open(args.fixtures / 'selection3-exam2-zero-cost.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, [674], ocr, rgb, card_box=[482, 884, 188, 248])
    assert row['id'] == 674 and effect['observed_cost'] == 0
    assert effect['template_id'] == 675 and effect['edits'] == []
    records.append({'image': 'selection3-exam2-zero-cost.png', 'card_id': 674, 'effect': effect})
    from auto_gakumas_effective_cards import EffectiveCardError
    try:
        resolve_detail_frame(db, [674], ocr, rgb)
    except EffectiveCardError:
        pass
    else:
        raise AssertionError('An empty header without a verified card footer is not a zero cost')
    covered_rows = {}
    for index, cid in enumerate([742, 675, 177, 650]):
        rgb = np.asarray(Image.open(args.fixtures / f'covered-generated-detail-{index}.png').convert('RGB'))
        row, _ = resolve_detail_frame(db, [742, 675, 177, 650], ocr, rgb)
        assert row['id'] == cid
        covered_rows[index] = row
    rgb = np.asarray(Image.open(args.fixtures / 'covered-generated-hand.png').convert('RGB'))
    cards = read_hand(ocr, rgb, db, 'logic', effective_rows=covered_rows)
    assert [card.card_id for card in cards] == [742, 675, 177, 650]
    final_rows = {}
    for index, cid in enumerate([650, 23, 675, 139, 742]):
        rgb = np.asarray(Image.open(args.fixtures / f'final-turn-detail-{index}.png').convert('RGB'))
        row, _ = resolve_detail_frame(db, [650, 23, 675, 139, 742], ocr, rgb)
        assert row['id'] == cid
        final_rows[index] = row
    rgb = np.asarray(Image.open(args.fixtures / 'final-turn-hand.png').convert('RGB'))
    cards = read_hand(ocr, rgb, db, 'logic', effective_rows=final_rows)
    assert [card.card_id for card in cards] == [650, 23, 675, 139, 742]
    from auto_gakumas_effective_cards import bind_hand_copies, EffectiveCardError
    copy_owned = [748, 748, 747, 747, 650, 650, 139]
    copy_frames = [np.asarray(Image.open(args.fixtures / f'exam2-copies-detail-{i}.png').convert('RGB')) for i in range(5)]
    copy_rows, copy_effects = {}, {}
    for i, pixels in enumerate(copy_frames):
        row, effect = resolve_detail_frame(db, copy_owned, ocr, pixels)
        copy_rows[i] = row
        if effect is not None:
            copy_effects[i] = effect
    read_copy = lambda index, ids: resolve_detail_frame(db, ids, ocr, copy_frames[index])
    bound, overlays = bind_hand_copies(db, copy_owned, copy_rows, copy_effects, read_copy)
    assert [row['id'] for row in bound.values()] == [748, 650, 748, 139, 747]
    assert overlays[4]['owned_id'] == 747 and overlays[4]['template_id'] == 748
    assert overlays[4]['edits'] == [] and overlays[4]['observed_cost'] == 1
    rgb = np.asarray(Image.open(args.fixtures / 'exam2-copies-hand.png').convert('RGB'))
    cards = read_hand(ocr, rgb, db, 'logic', effective_rows=bound)
    assert [c.card_id for c in cards] == [748, 650, 748, 139, 747]
    try:
        bind_hand_copies(db, [748, 748, 650, 650, 139], copy_rows, copy_effects, read_copy)
    except EffectiveCardError:
        pass
    else:
        raise AssertionError('A third copy must not be invented without an owned base card')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    reward = replay_reward(args.source, args.fixtures, args.output)
    generation = replay_generation(args.source, args.fixtures, args.output)
    change = replay_change(args.source, args.fixtures, args.output)
    third_exam = replay_third_exam_start(args.source, args.fixtures, args.output)
    clipped_rows = {}
    for i, cid in enumerate([299, 122, 23, 139, 778]):
        rgb = np.asarray(Image.open(args.fixtures / f'selection3-exam3-clipped-detail-{i}.png').convert('RGB'))
        row, _ = resolve_detail_frame(db, [299, 122, 23, 139, 778], ocr, rgb)
        assert row['id'] == cid
        clipped_rows[i] = row
    rgb = np.asarray(Image.open(args.fixtures / 'selection3-exam3-clipped-title.png').convert('RGB'))
    cards = read_hand(ocr, rgb, db, 'logic', effective_rows=clipped_rows)
    assert [card.card_id for card in cards] == [299, 122, 23, 139, 778]
    rgb = np.asarray(Image.open(args.fixtures / 'selection3-exam3-split-plus.png').convert('RGB'))
    cards = read_hand(ocr, rgb, db, 'logic', effective_rows={i:db.get_card_by_id(cid) for i,cid in enumerate([130,181,585])})
    assert [card.card_id for card in cards] == [130,181,585]
    from auto_gakumas_hand import selected_marker_count
    rgb = np.asarray(Image.open(args.fixtures / 'selection3-exam3-select-tail.png').convert('RGB'))
    assert selected_marker_count(ocr,rgb,[157,884,189,248]) == 1
    assert selected_marker_count(ocr,rgb,[373,884,188,248]) == 0
    rgb = np.asarray(Image.open(args.fixtures / 'selection3-exam3-pitems-final.png').convert('RGB'))
    from auto_gakumas_effective_cards import compact
    text = compact(ocr.recognize_array(rgb[400:710,185:690])['text']).replace('增加', '増加')
    for expected in ['寝心地は良好','ダンスターン','直接効果','好印象増加量増加','やる気増加量増加','50%','2ターン','1回']:
        assert expected in text, (expected,text)
    args.output.write_text(json.dumps({'passed': True, 'inputs_sent': 0, 'records': records, 'reward': reward,
                                     'generation': generation, 'change': change, 'third_exam': third_exam},
                                     ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'{len(records)} selected-card frames + complete five-card hand + reward identity + generated SSR passed; inputs=0')


if __name__ == '__main__':
    main()
