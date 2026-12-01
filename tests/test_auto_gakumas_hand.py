"""Exact variant/occlusion rules; real Maa replay is a separate offline entry."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('experiment_hand', ROOT / 'tools/auto_gakumas_hand.py')
hand = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hand)


def line(text, right=110):
    return {'text': text, 'bbox': [20, 0, right, 24]}


CATALOG = [
    {'id': 152, 'name': '届いて！', 'upgraded_id': 153, 'upgraded': 0},
    {'id': 153, 'name': '届いて！+', 'upgraded_id': None, 'upgraded': 1},
    {'id': 23, 'name': '眠気', 'upgraded_id': None, 'upgraded': 0},
]


def test_plus_identity_is_preserved():
    row, possible = hand._resolve_title([line('届いて!＋')], CATALOG, 140)
    assert row['id'] == 153 and possible == []


def test_same_drawn_kana_preserves_upgrade_and_catalog_ambiguity():
    catalog = [{'id': 101, 'name': '輝くキミへ+', 'upgraded_id': None, 'upgraded': 1}]
    assert hand._resolve_title([line('輝くキミヘ+'),], catalog, 140)[0]['id'] == 101
    assert hand._resolve_title([line('輝くキミヘ')], catalog, 140)[0] is None
    catalog.append({'id': 102, 'name': '輝くキミヘ+', 'upgraded_id': None, 'upgraded': 1})
    assert hand._resolve_title([line('輝くキミヘ+')], catalog, 140) == (None, [101, 102])


def test_occluded_upgrade_is_unknown_even_if_base_name_matches():
    row, possible = hand._resolve_title([line('届いて！', right=136)], CATALOG, 140)
    assert row is None and possible == [152, 153]


def test_truncated_title_does_not_choose_base_variant():
    row, possible = hand._resolve_title([line('届いて')], CATALOG, 110)
    assert row is None and possible == [152, 153]


def test_uncertain_ocr_and_duplicate_catalog_names_do_not_guess():
    assert hand._resolve_title([line('睡気')], CATALOG, 140)[0] is None
    duplicate = [*CATALOG, {'id': 99, 'name': '眠気', 'upgraded_id': None}]
    assert hand._resolve_title([line('眠気')], duplicate, 140) == (None, [23, 99])


def test_cross_plan_catalog_is_retained_and_ids_are_deduplicated():
    db = SimpleNamespace(get_cards_for_plan=lambda plan: CATALOG if plan == 'logic' else [CATALOG[0]])
    assert {row['id'] for row in hand._catalog(db)} == {23, 152, 153}


@pytest.fixture(scope='module')
def actual_replay(tmp_path_factory):
    lab, source = os.environ.get('AUTOGAKUMAS_LAB'), os.environ.get('AUTOGAKUMAS_UPSTREAM')
    if not lab or not source:
        pytest.skip('set AUTOGAKUMAS_LAB and AUTOGAKUMAS_UPSTREAM for original ONNX/Maa image replay')
    output = tmp_path_factory.mktemp('actual-hand-replay') / 'results.json'
    # Product test collection imports AgentServer, which selects a different
    # native Maa library for that process. Keep real offline recognition in a
    # fresh process, and consume only its verified report here.
    run = subprocess.run([
        sys.executable, str(ROOT / 'tests/run_auto_gakumas_hand_replay.py'),
        '--source', str(Path(source).resolve()), '--fixtures', str(Path(lab).resolve() / 'fixtures'),
        '--output', str(output),
    ], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
    report = json.loads(output.read_text(encoding='utf-8'))
    assert report['passed'] and report['inputs_sent'] == 0
    return {Path(row['image']).name: row for row in report['records']}


@pytest.mark.parametrize('filename,expected', [
    ('20260813-000157-503-battle.png', [711, 98, 742]),
    ('20260813-013947-919-battle.png', [299, 399, 89]),
    ('20260813-013953-592-battle.png', [399, 89]),
    ('20260813-020212-150-battle.png', [427, 305, 181]),
    ('20260813-215954-231-battle.png', [4, 2, 742]),
])
def test_real_complete_hands_preserve_exact_upgraded_ids(actual_replay, filename, expected):
    result = actual_replay[filename]
    assert result['complete']
    cards = result['cards']
    assert [card['card_id'] for card in cards] == expected
    assert all(card['upgraded'] == hand.title_key(card['name']).endswith('+') for card in cards)
    assert all(0 <= card['bbox']['xmin'] < card['bbox']['xmax'] <= 720 for card in cards)


def test_real_full_five_slots_never_guess_covered_spotlight_upgrade(actual_replay):
    result = actual_replay['stuck-game.png']
    assert not result['complete']
    slots = result['slots']
    assert len(slots) == 5
    assert [slot['card_id'] for slot in slots] == [None, 715, 23, 153, 23]
    assert slots[0]['possible_ids'] == [294, 295]
    assert slots[0]['label'] == 'useless'


def test_real_unusable_card_is_kept_in_incomplete_hand_evidence(actual_replay):
    result = actual_replay['20260813-015059-717-battle.png']
    assert not result['complete']
    assert len(result['slots']) == 4
    assert result['slots'][0]['label'] == 'useless'
    assert result['slots'][0]['card_id'] == 427


def test_real_owned_deck_page_is_not_a_battle_hand(actual_replay):
    result = actual_replay['owned-drawer-24.png']
    assert not result['complete'] and result['slots'] == []
    assert '0 个槽位' in result['error']
def test_verified_detail_tolerates_one_small_title_typo_only_for_unique_long_family():
    catalog = [{'name': '手書きのメッセージ'}, {'name': '手書きのメッセージ+'}]
    assert hand.detail_title_agrees('手書きのメッセージャ', '手書きのメッセージ+', catalog)
    assert not hand.detail_title_agrees('手書きのメッセージャ', '手書きのメッセージ+',
                                      catalog + [{'name': '手書きのメッセージュ'}])
    assert not hand.detail_title_agrees('眠汽', '眠気', [{'name': '眠気'}])
    assert not hand.detail_title_agrees('手書きの別メッセージャ', '手書きのメッセージ+', catalog)
    assert hand.detail_title_agrees('手書きのメッセーシ', '手書きのメッセージ+', catalog, covered=True)
    assert not hand.detail_title_agrees('手書きのメッセーシ', '手書きのメッセージ+', catalog)


def test_selected_tooltip_crosschecks_kana_voicing_without_guessing_other_letters():
    catalog = [{'name': 'ゆめみごこち'}, {'name': 'ゆめみごこち+'}]
    assert hand.detail_title_agrees('ゆめみごご', 'ゆめみごこち+', catalog, covered=True)
    assert not hand.detail_title_agrees('ゆめみごご', 'ゆめみごこち+', catalog)
    assert not hand.detail_title_agrees('ゆめみごご', 'ゆめみごこち+', catalog + [{'name': 'ゆめみこころ'}], covered=True)
    assert not hand.detail_title_agrees('ゆめみあご', 'ゆめみごこち+', catalog, covered=True)
def test_fragmented_upgrade_suffix_stays_on_its_title_line():
    lines = [{'text':'虹色ドリーマ','bbox':[10,8,141,35]}, {'text':'+','bbox':[159,16,169,28]},
             {'text':'SELECT','bbox':[30,50,120,72]}]
    result = hand.join_title_fragments(lines)
    assert [row['text'] for row in result] == ['虹色ドリーマ+', 'SELECT']
    assert result[0]['bbox'] == [10,8,169,35]
    catalog = [{'name':'虹色ドリーマー'}, {'name':'虹色ドリーマー+'}]
    assert hand.detail_title_agrees('虹色ドリーマ十', '虹色ドリーマー+', catalog)
    assert hand._resolve_title([line('虹色ドリーマ十')], catalog, 720)[0] is None


def test_occluded_last_glyph_requires_edge_evidence_and_unique_intact_prefix():
    catalog = [{'name': 'オトメゴコロ'}, {'name': 'オトメゴコロ+'}]
    assert hand.detail_title_agrees('オトメゴニ', 'オトメゴコロ+', catalog, covered=True, clipped_right=True)
    assert not hand.detail_title_agrees('オトメゴニ', 'オトメゴコロ+', catalog, covered=True)
    assert not hand.detail_title_agrees('オトメゴニ', 'オトメゴコロ+', catalog, clipped_right=True)
    assert not hand.detail_title_agrees('オトメゴニ', 'オトメゴコロ+', catalog + [{'name': 'オトメゴハン'}],
                                      covered=True, clipped_right=True)
    assert not hand.detail_title_agrees('眠汽', '眠気', [{'name': '眠気'}], covered=True, clipped_right=True)
