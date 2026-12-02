"""Replay real HIF inventory panels through Maa OCR and the production adapters."""
import sys
import copy
import json
import argparse
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tools'), str(ROOT / 'agent')]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixtures', required=True, type=Path)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    from types import SimpleNamespace

    from auto_gakumas_frames import MaaOCR
    from auto_gakumas_worker import load_upstream
    from auto_gakumas_snapshot import battle_snapshot
    from auto_gakumas_inventory import compact, exact_card, build_inventory
    ocr_reader = MaaOCR(ROOT / 'assets/resource/base')
    api = load_upstream(args.source)
    db = api.DB(str(args.source / 'gakumas_library.db'))
    from auto_gakumas_hand import _catalog, title_key, canonical_card_title
    catalog_names = [row['name'] for row in _catalog(db)]
    for name in catalog_names:
        canonical = canonical_card_title(name, catalog_names)
        assert canonical is not None and title_key(canonical) == title_key(name), name
    def paths(value):
        if isinstance(value, list):
            return [paths(r) for r in value]
        if isinstance(value, dict):
            return {k: str(args.fixtures / v) if k == 'frame_path' else paths(v) for k, v in value.items()}
        return value
    documents = {k: paths(json.loads((args.fixtures / (k+'.json')).read_text('utf-8')))
                 for k in ('inventory', 'profile', 'battle')}
    round2 = paths(json.loads((args.fixtures / 'round2.json').read_text('utf-8')))
    def pixels(path):
        return np.ascontiguousarray(np.array(Image.open(path).convert('RGB'))[:, :, ::-1])
    with patch('maa.agent.agent_server.AgentServer.custom_action', lambda _: lambda cls: cls), \
         patch('maa.agent.agent_server.AgentServer.custom_recognition', lambda _: lambda cls: cls):
        from custom.shop import ocr
        from custom.owned_deck import page_rows
    from maa.custom_action import CustomAction
    errors, checks = [], []
    class Replay(CustomAction):
        def run(self, context, argv):
            try:
                from custom.removal import selected_card_box_matches
                from custom.policy_reward import selected_detail
                reward_frames = [pixels(args.fixtures / f'reward-selection-{i}.png') for i in range(3)]
                reward_cards = [{'box': b} for b in [[158,823,123,123], [297,825,122,122], [437,825,122,122]]]
                for i, frame in enumerate(reward_frames):
                    assert [selected_card_box_matches(frame, c['box']) for c in reward_cards] == [j == i for j in range(3)]
                class RewardController:
                    def __init__(self, required_clicks=1, changed=False):
                        self.clicks, self.required_clicks = [], required_clicks
                        self.changed = changed
                    def post_screencap(self):
                        frame = pixels(args.fixtures / 'home-negative.png') if self.changed else reward_frames[
                            2 if len(self.clicks) >= self.required_clicks else 1]
                        return SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: frame))
                    def post_click(self, x, y):
                        self.clicks.append((x, y))
                        return SimpleNamespace(wait=lambda: None)
                for required in (0, 1, 2, 3):
                    controller = RewardController(required)
                    ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=controller),
                                          run_recognition=context.run_recognition)
                    with patch('custom.policy_reward.time.sleep'):
                        result = selected_detail(ctx, reward_frames[1], reward_cards, reward_cards[2])
                    assert (result is not None) == (required <= 2), required
                    assert len(controller.clicks) == min(required, 2), controller.clicks
                    if result is not None:
                        assert selected_card_box_matches(result, reward_cards[2]['box'])
                controller = RewardController(changed=True)
                ctx.tasker.controller = controller
                assert selected_detail(ctx, reward_frames[1], reward_cards, reward_cards[2]) is None
                assert controller.clicks == []
                checks.append('reward_selection_native_ocr_acknowledgement_and_changed_page')
                from custom.produce.rewards import ProduceChooseRewardAuto
                settled = pixels(args.fixtures / 'reward-foil-settled.png')
                glint = pixels(args.fixtures / 'reward-foil-glint.png')
                target = pixels(args.fixtures / 'reward-foil-target.png')
                foil_cards = [{'box': b} for b in [[158,822,124,124], [297,824,122,122], [437,825,122,122]]]
                assert not ProduceChooseRewardAuto._reward_frames_stable(
                    ProduceChooseRewardAuto._scene_signature(settled, foil_cards),
                    ProduceChooseRewardAuto._scene_signature(glint, foil_cards))
                frames = iter([glint, settled, glint, target, target])
                controller = RewardController()
                controller.post_screencap = lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: next(frames)))
                ctx.tasker.controller = controller
                with patch('custom.policy_reward.time.sleep'):
                    result = selected_detail(ctx, settled, foil_cards, foil_cards[1])
                assert result is target and controller.clicks == [(358, 885)]
                checks.append('foil_sparkle_waits_for_same_row_before_selecting_or_reading')
                from custom.hif import read_hif_selected_card_reward
                from custom.produce.rewards import ProduceChooseRewardAuto
                for frame in [*reward_frames, settled, glint, target]:
                    assert read_hif_selected_card_reward(context, frame) is not None
                    assert ProduceChooseRewardAuto._reward_kind(context, frame) == 'card'
                for name in ('home-negative.png', 'preparation-day6-action.png', 'notebook-closing.png'):
                    assert read_hif_selected_card_reward(context, pixels(args.fixtures / name)) is None, name
                checks.append('selected_supply_card_reenters_shared_reward_strategy_with_real_ocr')
                from custom.policy_inventory import PolicyInventoryReader, inventory_at_top
                top_pages = []
                for index in range(5):
                    frame = pixels(args.fixtures / f'inventory-top-animated-{index}.png')
                    rows = page_rows(context, frame, read_names=False, allow_sections=True)
                    assert inventory_at_top(frame, 22, rows) is (index < 4), index
                    top_pages.append((frame, 22, rows))
                for name in ('grid-first-row.png', 'tall-grid-anchor-0.png'):
                    frame = pixels(args.fixtures / name)
                    rows = page_rows(context, frame, read_names=False, allow_sections=True)
                    assert not inventory_at_top(frame, 22, rows), name
                reader = PolicyInventoryReader(context, args.output.parent / 'top-replay')
                with patch.object(reader, 'scroll') as scroll, patch.object(reader, 'stable', side_effect=top_pages[1:3]), \
                        patch.object(reader, 'resolve_unknowns', side_effect=StopIteration('read-after-confirmed-top')):
                    try:
                        reader.count_cards(top_pages[0], set())
                    except StopIteration as error:
                        assert str(error) == 'read-after-confirmed-top'
                    else:
                        raise AssertionError('Top confirmation did not reach the card reader')
                assert scroll.call_count == 2
                checks.append('animated_and_occluded_rows_use_observed_scrollbar_to_reach_top')
                from custom.hif import is_hif_change_source
                from custom.removal import read_selected_card
                from custom.policy_exchange import title_key, source_title
                for cid in (585, 713, 136):
                    frame = pixels(args.fixtures / f'exchange-source-{cid}.png')
                    assert is_hif_change_source(context, frame), ('exchange scene', cid)
                    actual = source_title(context, frame)
                    assert actual == title_key(db.get_card_by_id(cid)['name']), (cid, actual, db.get_card_by_id(cid)['name'])
                    assert read_selected_card(context, frame, change=True) is not None, ('selected title', cid)
                    checks.append(f'exchange_full_title_cost_separated_{cid}')
                for suffix in ('before', 'after'):
                    frame = pixels(args.fixtures / f'exchange-no-selection-{suffix}.png')
                    assert read_selected_card(context, frame, change=True) is None, ('negative identity', suffix)
                    assert source_title(context, frame) not in {title_key(db.get_card_by_id(cid)['name']) for cid in (585, 713, 136)}
                checks.append('unselected_and_target_pages_not_source_identities')
                def read(record, roi):
                    rows = ocr(context, pixels(record['frame_path']), roi, ['.*'])
                    return [{'text': r.text, 'box': list(r.box), 'score': r.score} for r in rows]
                for card in documents['inventory']['cards']:
                    rows = read(card, [180, 105, 440, 55])
                    title = ''.join(r['text'] for r in sorted(rows, key=lambda r: r['box'][0]))
                    assert compact(title) == compact(card['title']), (title, card['title'])
                    if card['title'] == 'びしっとキメ顔+':
                        from auto_gakumas_inventory import exact_card, customization_levels
                        live = {'source': 'owned_effect', 'frame_path': card['frame_path']}
                        for key, roi in (('lines', [185, 155, 510, 235]), ('count', [91, 210, 35, 35]),
                                         ('cost', [630, 105, 65, 50])):
                            live[key] = read(card, roi)
                        assert customization_levels(db, exact_card(db, card['title']), live)['levels'] == {'106': 1}, live
                    card['title'] = title
                    if 'customization' in card:
                        record = card['customization']
                        record['lines'] = read(record, [30, 530, 655, 460])
                for record in documents['inventory']['items']:
                    record['lines'] = read(record, [185, 105, 510, 895])
                profile = documents['profile']
                profile['profile']['lines'] = read(profile['profile'], [175, 250, 520, 255])
                profile['schedule']['lines'] = read(profile['schedule'], [20, 20, 680, 310])
                for record in profile['abilities']:
                    record['lines'] = read(record, [25, 40, 665, 990])
                battle = documents['battle']
                battle['turns']['lines'] = read(battle['turns'], [35, 120, 650, 990])
                for record in battle['effects']:
                    record['lines'] = read(record, [40, 25, 640, 715])
                for name, expected, grouped in [('grid-first-row.png', [4, 4, 2], False),
                                               ('battle-section-grid.png', [3, 4, 4], True),
                                               ('home-negative.png', [], True)]:
                    rows = page_rows(context, pixels(args.fixtures / name), read_names=False, allow_sections=grouped)
                    assert [len(r) for r in rows] == expected, (name, [len(r) for r in rows])
                    checks.append(name)
                checks.append('all_panels_reocr')
                from custom.policy_inventory import same_grid_layout
                grid_frames = [page_rows(context, pixels(args.fixtures / f'tall-grid-anchor-{i}.png'),
                                        read_names=False, allow_sections=True) for i in range(6)]
                assert all([len(row) for row in rows] == [4, 4, 2] for rows in grid_frames)
                assert all(same_grid_layout(grid_frames[0], rows) for rows in grid_frames[1:])
                checks.append('tall_model_anchor_keeps_real_four_edge_overlap_row_across_six_frames')

                from auto_gakumas_inventory import inventory_card
                from custom.policy_inventory import PolicyInventoryReader
                enhanced_path = args.fixtures / 'owned-support-cost-enhancement.png'
                enhanced_pixels = pixels(enhanced_path)
                reader = PolicyInventoryReader(context, args.output.parent / 'enhanced-replay')
                title_rows = ocr(context, enhanced_pixels, [180, 105, 440, 55], ['.*'])
                enhanced = {'title': ''.join(r.text for r in title_rows),
                            'current_effect': reader.read_owned_effect(enhanced_pixels, enhanced_path)}
                assert enhanced['title'] == '冒険心++', enhanced
                assert inventory_card(db, enhanced)['id'] == exact_card(db, '冒険心+')['id']
                assert enhanced['current_effect']['cost'][0]['text'] == '-1'
                discount_path = args.fixtures / 'owned-support-stamina-discount.png'
                discount_pixels = pixels(discount_path)
                discount = {'title': ''.join(r.text for r in ocr(context, discount_pixels, [180, 105, 440, 55], ['.*'])),
                            'current_effect': reader.read_owned_effect(discount_pixels, discount_path)}
                assert discount['title'] == '止められない想い++'
                discount_row = inventory_card(db, discount)
                assert discount_row['id'] == exact_card(db, '止められない想い+')['id']
                from auto_gakumas_inventory import joined, owned_effect_lines
                from auto_gakumas_effective_cards import reconcile_description
                parsed, edits = reconcile_description(discount_row, joined(owned_effect_lines(discount['current_effect'])))
                assert edits == [{'variable': 'cost:stamina', 'before': 4, 'after': 3}], (edits, discount)
                assert parsed['cost'][0]['actions'][0]['rhs']['value'] == 3
                heart_path = args.fixtures / 'owned-support-stamina-heart-icon.png'
                heart_effect = reader.read_owned_effect(pixels(heart_path), heart_path)
                assert any(r['text'] == 'C' for r in heart_effect['lines'])
                assert inventory_card(db, dict(discount, current_effect=heart_effect))['id'] == discount_row['id']
                wrong_badge = copy.deepcopy(discount)
                wrong_badge['current_effect']['cost'][0]['text'] = '-4'
                try:
                    inventory_card(db, wrong_badge)
                except ValueError:
                    pass
                else:
                    raise AssertionError('Contradictory observed cost accepted')
                checks.append('support_discount_preserves_owned_identity_and_requires_matching_expense_badge')
                name_frame = pixels(args.fixtures / 'owned-title-kimi-kanji.png')
                name_rows = ocr(context, name_frame, [180, 105, 440, 55], ['.*'])
                raw_title = ''.join(r.text for r in name_rows)
                assert raw_title == '輝くキ三へ+'
                assert inventory_card(db, {'title': raw_title})['id'] == exact_card(db, '輝くキミへ+')['id']
                name_reader = PolicyInventoryReader(context, args.output.parent / 'name-replay')
                with patch.object(name_reader, 'capture', return_value=name_frame), patch.object(name_reader, 'click'), \
                        patch('custom.policy_inventory.time.sleep'):
                    named = name_reader.resolve_unknowns(name_frame, [[{'box': [49, 408, 139, 141]}]])
                assert named[0][0]['name_key'] == '輝くキミへ+'
                from custom.policy_inventory import same_verified_row
                expected_name = {'name_key': '輝くキミへ+', 'policy_detail': {'title': '輝くキミへ+'}}
                assert same_verified_row(named[0], [expected_name])
                checks.append('full_title_native_ocr_fuzzy_catalog_match_preserves_upgrade_and_scroll_identity')
                icon_path = args.fixtures / 'owned-support-effect-icons.png'
                icons = reader.read_owned_effect(pixels(icon_path), icon_path)
                assert inventory_card(db, dict(enhanced, current_effect=icons))['id'] == inventory_card(db, enhanced)['id']
                for invalid in ({'title': '冒険心++'},
                                dict(enhanced, current_effect=reader.read_owned_effect(
                                    pixels(args.fixtures / 'home-negative.png'), enhanced_path))):
                    try:
                        inventory_card(db, invalid)
                    except ValueError:
                        pass
                    else:
                        raise AssertionError('Enhanced identity accepted without its observed effect')
                checks.append('real_support_enhanced_owned_identity_and_missing_effect_negatives')
                from auto_gakumas_inventory import exact_card, customization_levels
                row = exact_card(db, 'びしっとキメ顔+')
                for name in ('owned-custom106-icon-zero.png', 'custom106-turn-word.png', 'owned-custom106-cost-no-minus.png'):
                    owned_record = {'source': 'owned_effect', 'frame_path': str(args.fixtures / name)}
                    for key, roi in (('lines', [185, 155, 510, 235]), ('count', [91, 210, 35, 35]), ('cost', [630, 105, 65, 50])):
                        owned_record[key] = read(owned_record, roi)
                    assert customization_levels(db, row, owned_record)['levels'] == {'106': 1}
                wrong_count = copy.deepcopy(owned_record)
                wrong_count['count'][0]['text'] = '2'
                try:
                    customization_levels(db, row, wrong_count)
                except ValueError:
                    pass
                else:
                    raise AssertionError('Mismatched customization count was accepted')
                from custom.owned_deck import bag_box
                assert bag_box(context, pixels(args.fixtures / 'round2-first-turn.png')) is not None
                assert bag_box(context, pixels(args.fixtures / 'notebook-closing.png')) is None
                from custom.hif import read_hif_round_result
                assert read_hif_round_result(context, pixels(args.fixtures / 'round1-result.png')) is not None
                for name in ('home-negative.png', 'portrait-stage-light.png', 'custom106-current-effect.png'):
                    assert read_hif_round_result(context, pixels(args.fixtures / name)) is None, name
                checks.append('round_result_resume_positive_and_three_negative_pages')
                from custom.policy_experiment import ExperimentSession
                from custom.produce.policy_preparation import ProduceHIFPolicyRoundEnd, ProduceHIFPolicyNextRound
                calls, clicks = [], []
                def request(op, payload, stopped):
                    calls.append(op)
                    return {'ok': True, 'result': {}}
                session = ExperimentSession({'mode': 'apply', 'automatic_state': True},
                    args.output.parent / 'round-boundary', SimpleNamespace(request=request))
                holder = {}
                def click(x, y):
                    clicks.append((x, y))
                    return SimpleNamespace(wait=lambda: SimpleNamespace(succeeded=True))
                proxy = SimpleNamespace(run_recognition=context.run_recognition, tasker=SimpleNamespace(stopping=False,
                    controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(
                        wait=lambda: SimpleNamespace(get=lambda: holder['image'])), post_click=click)))
                with patch('custom.produce.policy_preparation.current', return_value=session):
                    for name in ('round1-result.png', 'round1-result-155420.png'):
                        holder['image'] = pixels(args.fixtures / name)
                        session.battle_prepared = True
                        assert ProduceHIFPolicyRoundEnd().analyze(proxy, SimpleNamespace(image=holder['image']))
                        assert ProduceHIFPolicyNextRound().run(proxy, None)
                        assert not session.battle_prepared and session.inventory_dirty
                    assert calls == ['reset_battle', 'reset_battle'] and len(clicks) == 2
                    for name in ('home-negative.png', 'portrait-stage-light.png', 'custom106-current-effect.png'):
                        holder['image'] = pixels(args.fixtures / name)
                        assert ProduceHIFPolicyRoundEnd().analyze(proxy, SimpleNamespace(image=holder['image'])) is None
                        assert not ProduceHIFPolicyNextRound().run(proxy, None)
                    assert len(calls) == len(clicks) == 2
                checks.append('observed_standings_reset_round_without_reward_page; negatives_do_not_reset_or_click')
                from custom.policy_profile import PolicyProfileReader
                opened = pixels(args.fixtures / 'first-battle-menu-open.png')
                closed = pixels(args.fixtures / 'first-battle-menu-closed.png')
                non_target = pixels(args.fixtures / 'home-negative.png')
                for frames, expected_clicks, succeeds in [
                        ([closed]*6 + [opened], 2, True), ([opened], 0, True),
                        ([pixels(args.fixtures / 'notebook-closing.png')]*5 + [closed]*5 + [opened], 1, True),
                        ([non_target]*40, 0, False)]:
                    sequence = iter(frames)
                    reader = PolicyProfileReader(proxy, args.output.parent / 'menu-replay')
                    reader.capture = lambda: next(sequence)
                    before_clicks = len(clicks)
                    with patch('custom.policy_profile.time.sleep'):
                        try:
                            reader.open_battle_menu()
                            assert succeeds
                        except InterruptedError:
                            assert not succeeds
                    assert len(clicks)-before_clicks == expected_clicks
                checks.append('battle_menu_real_frames_ignored_click_retry_open_panel_and_negative')
                from custom.owned_deck import RowCounts
                from custom.policy_inventory import merge_inventory_page
                grid = pixels(args.fixtures / 'inventory-toggle-occluded-row.png')
                rows = page_rows(context, grid, read_names=False, allow_sections=True)
                rows = [row for row in rows if max(c['box'][1]+c['box'][3] for c in row) <= 990]
                assert list(map(len, rows)) == [3, 4, 3]
                tracker, kept = merge_inventory_page(RowCounts(19, {'__complete_deck__'}), rows)
                assert tracker.valid and list(map(len, kept)) == [3, 4]
                assert min(c['box'][1] for c in kept[-1])-418 == 264
                checks.append('real_toggle_occlusion_defers_partial_row_and_keeps_full_overlap')
                from custom.owned_deck import same_row
                from custom.policy_inventory import same_grid_layout, same_verified_row
                settled = [page_rows(context, pixels(args.fixtures / f'foil-row-before-{i}.png'),
                                     read_names=False, allow_sections=True) for i in (0, 3)]
                moved = page_rows(context, pixels(args.fixtures / 'foil-row-after-0.png'),
                                  read_names=False, allow_sections=True)
                assert same_grid_layout(*settled), [[c['box'] for r in rows for c in r] for rows in settled]
                assert not same_grid_layout(settled[0], moved)
                assert not same_grid_layout([], [])
                overlap_rows = []
                for phase, row_index in [('before', 1), ('after', 0)]:
                    grid = pixels(args.fixtures / f'foil-overlap-{phase}.png')
                    row = page_rows(context, grid, read_names=False, allow_sections=True)[row_index]
                    for i, cell in enumerate(row):
                        frame = pixels(args.fixtures / f'foil-row-{phase}-{i}.png')
                        titles = ocr(context, frame, [180, 105, 440, 55], ['.*'])
                        title = ''.join(r.text for r in titles)
                        cell.update(name_key=title, policy_detail={'title': title})
                    overlap_rows.append(row)
                assert not same_row(*overlap_rows)  # Real foil pixels changed.
                assert same_verified_row(*overlap_rows)
                tracker = RowCounts(4, {'__complete_deck__'}, row_match=same_verified_row)
                tracker.add([overlap_rows[0]])
                tracker.add([overlap_rows[1]])
                assert tracker.valid and len(tracker.rows) == 1
                assert '__complete_deck__' in tracker.result()
                unknown = copy.deepcopy(overlap_rows[1]); unknown[0].pop('policy_detail')
                assert not same_verified_row(overlap_rows[0], unknown)
                different = copy.deepcopy(overlap_rows[1]); different[0]['name_key'] = '別のカード'
                assert not same_verified_row(overlap_rows[0], different)
                ambiguous = RowCounts(12, set(), row_match=same_verified_row)
                ambiguous.add([overlap_rows[0], overlap_rows[0]])
                ambiguous.add([overlap_rows[1], overlap_rows[1]])
                assert not ambiguous.valid
                checks.append('real_foil_overlap_uses_verified_titles_with_unknown_and_ambiguous_negatives')

                from auto_gakumas_inventory import profile_state, schedule_state
                joined_profile = {'frame_path': str(args.fixtures / 'profile-rank-number-joined.png')}
                joined_profile['lines'] = read(joined_profile, [175, 250, 520, 255])
                assert profile_state(db, joined_profile)[1] == {
                    'vocal': 2502, 'dance': 1085, 'visual': 1228, 'max_stamina': 42}
                preparation = {'frame_path': str(args.fixtures / 'preparation-day6-separator.png')}
                preparation['lines'] = read(preparation, [20, 20, 680, 310])
                assert schedule_state(preparation) == ({'vocal': 2502, 'dance': 1085, 'visual': 1228}, 1)
                final_day = {'frame_path': str(args.fixtures / 'preparation-day1-large-glyph.png')}
                final_day['lines'] = read(final_day, [20, 20, 680, 310])
                assert schedule_state(final_day) == ({'vocal': 3200, 'dance': 1229, 'visual': 1303}, 6)
                icon_stat = {'frame_path': str(args.fixtures / 'schedule-visual-icon-digits.png')}
                icon_stat['lines'] = read(icon_stat, [20, 20, 680, 310])
                assert any(r['text'] == '93' and r['box'][0] < 500 for r in icon_stat['lines'])
                assert schedule_state(icon_stat) == ({'vocal': 3200, 'dance': 1193, 'visual': 1377}, 9)
                missing_stat = copy.deepcopy(icon_stat)
                missing_stat['lines'] = [r for r in missing_stat['lines'] if r['text'] != '1377']
                try:
                    schedule_state(missing_stat)
                except ValueError:
                    pass
                else:
                    raise AssertionError('Attribute icon was accepted as a missing numeric stat')
                from custom.produce.policy_preparation import preparation_day
                assert preparation_day(context, pixels(args.fixtures / 'preparation-day6-action.png')) == 6
                assert preparation_day(context, pixels(args.fixtures / 'preparation-day6-separator.png')) is None
                from custom.policy_battle import PolicyBattleReader
                battle_reader = PolicyBattleReader(context, args.output.parent / 'battle-ready-replay')
                headings = list(args.fixtures.glob('battle-heading-miss-*.png'))
                assert len(headings) == 10
                for path in headings:
                    assert battle_reader.playable(pixels(path)), path.name
                for path in ('home-negative.png', 'preparation-day6-action.png', 'notebook-closing.png',
                             'battle-panels-4-effects-00.png', 'battle-panels-4-turns.png'):
                    assert not battle_reader.playable(pixels(args.fixtures / path)), path
                missing_day = copy.deepcopy(preparation)
                missing_day['lines'] = [r for r in missing_day['lines'] if compact(r['text']) != '6日']
                try:
                    schedule_state(missing_day)
                except ValueError:
                    pass
                else:
                    raise AssertionError('Missing day field was accepted')
                for card in round2['inventory']['cards']:
                    rows = read(card, [180, 105, 440, 55])
                    title = ''.join(r['text'] for r in sorted(rows, key=lambda r: r['box'][0]))
                    assert compact(title) == compact(card['title']), (title, card['title'])
                    if 'customization' in card:
                        record = card['customization']
                        for key, roi in (('lines', [185, 155, 510, 235]), ('count', [91, 210, 35, 35]),
                                         ('cost', [630, 105, 65, 50])):
                            record[key] = read(record, roi)
                for record in round2['inventory']['items']:
                    record['lines'] = read(record, [185, 105, 510, 895])
                profile = round2['profile']
                profile['profile']['lines'] = read(profile['profile'], [175, 250, 520, 255])
                profile['schedule']['lines'] = read(profile['schedule'], [20, 20, 680, 310])
                for record in profile['abilities']:
                    record['lines'] = read(record, [25, 40, 665, 990])
                battle = round2['battle']
                for record in [battle['turns'], *battle['turns'].get('pages', [])]:
                    record['lines'] = read(record, [35, 120, 650, 990])
                for record in battle['effects']:
                    record['lines'] = read(record, [40, 25, 640, 715])
                return True
            except Exception as error:
                import traceback
                traceback.print_exc()
                errors.append(repr(error))
                return False
    from custom.reco.hif import ProduceHIFSelectedCardReward
    ocr_reader.resource.register_custom_recognition('ProduceHIFSelectedCardReward', ProduceHIFSelectedCardReward())
    ocr_reader.resource.register_custom_action('ReplayPolicyInventory', Replay())
    job = ocr_reader.tasker.post_task('ReplayPolicyInventory', {'ReplayPolicyInventory': {
        'recognition': 'DirectHit', 'action': 'Custom', 'custom_action': 'ReplayPolicyInventory'}}).wait()
    assert job.succeeded and not errors and len(checks) == 21, errors or checks
    loadout = build_inventory(api, db, documents['inventory'], documents['profile'])
    worker = SimpleNamespace(db=db, loadout=loadout, _frame_reader=SimpleNamespace(ocr=ocr_reader))
    result = battle_snapshot(worker, loadout, documents['battle'])
    opening_snapshot = dict(documents['battle'])
    for phase in ('before', 'after'):
        opening_snapshot[phase] = {'frame_path': str(args.fixtures / 'opening-solid-stage-light.png')}
    opening_result = battle_snapshot(worker, loadout, opening_snapshot)
    assert opening_result['battle_start']['total_turns'] == 9
    checks.append('opening_solid_stage_light_keeps_single_player_score_frame')
    second = build_inventory(api, db, round2['inventory'], round2['profile'])
    second = battle_snapshot(worker, second, round2['battle'])
    assert len(second['deck_ids']) == 22 and second['week'] == 9
    assert len(second['stage']['turn_schedule']) == 12
    assert [r['attribute'] for r in second['stage']['turn_schedule']] == [
        'Vo', 'Da', 'Vo', 'Vo', 'Vo', 'Vi', 'Da', 'Vi', 'Da', 'Vi', 'Da', 'Vo']
    light_snapshot = dict(round2['battle'])
    for phase in ('before', 'after'):
        light_snapshot[phase] = {'frame_path': str(args.fixtures / f'round2-bonus-light-{phase}.png')}
    light_result = battle_snapshot(worker, second, light_snapshot)
    assert light_result['battle_start']['total_turns'] == 12
    for phase in ('before', 'after'):
        light_snapshot[phase] = {'frame_path': str(args.fixtures / f'round2-portrait-light-{phase}.png')}
    assert battle_snapshot(worker, second, light_snapshot)['battle_start']['total_turns'] == 12
    checks.append('round2_22_cards_customization_and_all_12_turns_reocr')
    from auto_gakumas_frames import recognize_frame
    from demo.vision.live_adb_recognizer import LiveScreenRecognizer
    battle_reader = LiveScreenRecognizer(db=db, plan='logic', scenario_id='hif_honsen', p_idol_id=125)
    battle_reader.ocr = battle_reader.en_ocr = ocr_reader
    skip_pixels = np.asarray(Image.open(args.fixtures / 'battle-skip-misclassification.png').convert('RGB'))
    assert battle_reader.recognize(skip_pixels).scene_type == 'skip'
    adapted = recognize_frame(battle_reader, skip_pixels)
    assert adapted.scene_type == 'battle_turn' and not adapted.buff_hud_occluded
    for name in ('home-negative.png', 'reward-foil-target.png', 'heart-motivation-icon-digits.png'):
        negative = np.asarray(Image.open(args.fixtures / name).convert('RGB'))
        original = battle_reader.recognize(negative)
        adapted = recognize_frame(battle_reader, negative)
        assert adapted.scene_type == original.scene_type
    checks.append('native_exam_hand_and_hud_disambiguate_skip_without_accepting_other_pages')
    from auto_gakumas_effective_cards import resolve_detail_frame
    pastel = exact_card(db, 'パステル気分+')
    pastel_pixels = np.asarray(Image.open(args.fixtures / 'pastel-motivation-icon-alphanumeric.png').convert('RGB'))
    resolved, overlay = resolve_detail_frame(db, [pastel['id']], ocr_reader, pastel_pixels, card_box=[49, 885, 188, 249])
    assert resolved['id'] == pastel['id'] and overlay is None
    soul = exact_card(db, 'アイドル魂+')
    soul_pixels = np.asarray(Image.open(args.fixtures / 'idol-soul-extra-use-order.png').convert('RGB'))
    resolved, overlay = resolve_detail_frame(db, [soul['id']], ocr_reader, soul_pixels, card_box=[49, 884, 187, 249])
    assert resolved['id'] == soul['id'] and overlay is None
    soul_pixels = np.asarray(Image.open(args.fixtures / 'idol-soul-kana-script.png').convert('RGB'))
    resolved, overlay = resolve_detail_frame(db, [soul['id']], ocr_reader, soul_pixels, card_box=[49, 884, 187, 249])
    assert resolved['id'] == soul['id'] and overlay is None
    star = exact_card(db, '星屑センセーション+')
    star_pixels = np.asarray(Image.open(args.fixtures / 'stardust-increase-variant.png').convert('RGB'))
    resolved, overlay = resolve_detail_frame(db, [star['id']], ocr_reader, star_pixels)
    assert resolved['id'] == star['id'] and overlay is None
    heart = exact_card(db, '心が跳ねるままに+')
    heart_pixels = np.asarray(Image.open(args.fixtures / 'heart-cost-spelling.png').convert('RGB'))
    resolved, overlay = resolve_detail_frame(db, [heart['id']], ocr_reader, heart_pixels)
    assert resolved['id'] == heart['id'] and overlay is None
    heart_pixels = np.asarray(Image.open(args.fixtures / 'heart-motivation-icon-digits.png').convert('RGB'))
    resolved, overlay = resolve_detail_frame(db, [heart['id']], ocr_reader, heart_pixels)
    assert resolved['id'] == heart['id'] and overlay is None
    checks.append('real_effect_cost_spelling_preserves_card_and_numbers')
    dream = exact_card(db, 'ゆめみごこち+')
    dream_pixels = np.asarray(Image.open(args.fixtures / 'dream-extra-use-icon.png').convert('RGB'))
    resolved, overlay = resolve_detail_frame(db, [dream['id']], ocr_reader, dream_pixels)
    assert resolved['id'] == dream['id'] and overlay is None
    checks.append('real_extra_use_icon_does_not_duplicate_effect_number')
    whimsical = exact_card(db, '気まぐれハート+')
    whimsical_pixels = np.asarray(Image.open(args.fixtures / 'whimsical-generation-icon.png').convert('RGB'))
    resolved, overlay = resolve_detail_frame(db, [whimsical['id']], ocr_reader, whimsical_pixels)
    assert resolved['id'] == whimsical['id'] and overlay is None
    checks.append('real_generation_effect_retained_without_ocr_star_glyph')
    detail_pixels = np.array(Image.open(args.fixtures / 'custom106-current-effect.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, result['deck_ids'], ocr_reader, detail_pixels, card_box=[50, 884, 187, 249])
    assert row['id'] == 778 and effect['observed_cost'] == 5
    from demo.sim.battle_simulator import _make_card_config
    owned = _make_card_config(db, 778, customizations={106: 1})
    assert effect['parsed_effects'] == owned.parsed_effects
    checks.append('custom106_visible_effect_matches_owned_configuration')
    assert len(result['deck_ids']) == 19 and result['p_idol_id'] == 125
    assert result['idol_stats'] == {'vocal': 3200, 'dance': 1138, 'visual': 1340}
    assert result['card_customizations']['778']['levels'] == {'106': 1}
    assert set(result['card_memory_hooks']) == {'897', '136'}
    assert [r['attribute'] for r in result['stage']['turn_schedule']] == ['Vo', 'Da', 'Vo', 'Vo', 'Vi', 'Da', 'Vi', 'Da', 'Vo']
    assert result['battle_start']['card_uses_remaining'] == 2
    assert [r['drink_id'] for r in result['battle_start']['drinks']] == [14, 12, 12, 14]
    incomplete = copy.deepcopy(documents['inventory']); incomplete['restored'] = False
    try:
        build_inventory(api, db, incomplete, documents['profile'])
    except ValueError:
        checks.append('incomplete_inspection_rejected')
    else:
        raise AssertionError('Unrestored inventory was accepted')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    from auto_gakumas_worker import PolicyWorker
    loadout_file = args.output.parent / 'observed-inventory-loadout.json'
    loadout_file.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    cache = tempfile.TemporaryDirectory(prefix='hif-inventory-replay-')
    policy = PolicyWorker(args.source, cache.name, ppo_episodes=1, ismcts_simulations=2)
    try:
        response = policy.handle({'op': 'frame_battle', 'loadout_path': str(loadout_file),
            'frame_path': str(args.fixtures / 'effect-toast-occlusion.png'), 'candidates': []})
        assert response['error']['code'] == 'transient_battle_frame', response
        assert not policy.battle_started and policy.pending is None
        checks.append('real_effect_toast_rejected_before_detail_input_and_model_mutation')
    finally:
        policy.close()
        cache.cleanup()
    from auto_gakumas_hand import read_hand
    from auto_gakumas_effective_cards import bind_hand_copies, resolve_detail_frame
    boxes = [[52, 885, 182, 247], [265, 884, 189, 249], [481, 884, 190, 249]]
    owned_ids = [136, 136, 137, 23]
    detail_frames = [np.asarray(Image.open(args.fixtures / f'mixed-upgrade-detail-{i}.png').convert('RGB')) for i in range(3)]
    selected_rows, effects = {}, {}
    for i, (frame, box) in enumerate(zip(detail_frames, boxes)):
        row, effect = resolve_detail_frame(db, owned_ids, ocr_reader, frame, card_box=box)
        selected_rows[i] = row
        if effect is not None:
            effects[i] = effect
    read_detail = lambda i, ids: resolve_detail_frame(db, ids, ocr_reader, detail_frames[i], card_box=boxes[i])
    bound, overlays = bind_hand_copies(db, owned_ids, selected_rows, effects, read_detail)
    assert [row['id'] for row in bound.values()] == [23, 137, 136]
    assert overlays[1]['observed_cost'] == 1
    hand = read_hand(ocr_reader, np.asarray(Image.open(args.fixtures / 'mixed-upgrade-hand.png').convert('RGB')),
                     db, 'logic', effective_rows=bound)
    assert [card.card_id for card in hand] == [23, 137, 136]
    checks.append('mixed_base_upgraded_support_plus_plus_conserve_hand')
    frame = np.asarray(Image.open(args.fixtures / 'selected-cost-square-glyph.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, [742], ocr_reader, frame, card_box=[387, 885, 191, 248])
    assert row['id'] == 742 and effect is None
    checks.append('square_latin_icon_does_not_change_cost_or_conditions')
    frame = np.asarray(Image.open(args.fixtures / 'selected-expense-no-minus.png').convert('RGB'))
    row, effect = resolve_detail_frame(db, [742], ocr_reader, frame, card_box=[264, 884, 188, 249])
    assert row['id'] == 742 and effect['observed_cost'] == 2
    checks.append('selected_expense_magnitude_with_missing_minus_and_full_effect')
    args.output.write_text(json.dumps({'passed': True, 'live_inputs': 0, 'checks': checks, 'loadout': result},
                                      ensure_ascii=False, indent=2), 'utf-8')
    print('Real Maa inventory and mixed base/upgraded/++ hand replay passed; inputs=0')
    db.close()


if __name__ == '__main__':
    main()
