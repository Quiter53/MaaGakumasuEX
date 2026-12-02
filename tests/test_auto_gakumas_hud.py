"""Numeric HUD regressions. AUTOGAKUMAS_LAB enables real Maa image replay."""

import os
import sys
import json
import subprocess
import importlib.util
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("auto_gakumas_hud_under_test", ROOT / "tools/auto_gakumas_hud.py")
hud = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hud)


def ocr_result(*texts):
    return {"lines": [{"text": text} for text in texts]}


@pytest.mark.parametrize("text,expected", [("０", 0), ("299,677", 299677), (" 1071 ", 1071),
                                          ("29,9677", None), ("1 2", None), ("HP1", None),
                                          ("1/40", None), ("-1", None), ("10000000", None),
                                          ("0.", 0), ("9,", 9), ("９，", 9), ("21,950,", 21950),
                                          ("9,,", None), ("1.2", None), ("1,2", None)])
def test_number_preserves_one_value(text, expected):
    assert hud.integer_line(ocr_result(text), 9999999) == expected


def test_never_merge_rival_scores():
    assert hud.integer_line(ocr_result("600235", "457623", "299677"), 99999999) is None
    assert hud.integer_line(ocr_result(), 99999999) is None


def test_animated_background_text_does_not_hide_a_numeric_field():
    assert hud.integer_line(ocr_result('13', 'FRReODoO'), 99999) == 13
    assert hud.integer_line(ocr_result('eeeeeeeeeeod', '13'), 99999) == 13
    assert hud.integer_line(ocr_result('O'), 99999999) == 0
    assert hud.integer_line(ocr_result('0', '交'), 99999999) == 0
    assert hud.integer_line(ocr_result('❤７'), 99) == 7
    assert hud.integer_line(ocr_result('13', '12', 'noise'), 99999) is None


def test_located_line_recognition_supplies_the_number():
    ocr = Mock()
    ocr.recognize_array.return_value = ocr_result('27')
    value, evidence = hud.read_number(ocr, np.zeros((1280, 720, 3), np.uint8), hud.HP_ROI, 99)
    assert value == 27
    assert evidence['line_recognition']['lines'][0]['text'] == '27'
    assert ocr.recognize_array.call_args.kwargs == {'only_rec': True}
    assert ocr.recognize_array.call_count == 1


def test_missing_frame_never_calls_ocr():
    ocr = Mock()
    result = hud.read_hif_hud(np.zeros((1280, 720, 3), np.uint8), ocr)
    assert (result["stamina"], result["genki"], result["score"]) == (None, None, None)
    ocr.recognize_array.assert_not_called()


def test_desktop_layout_is_rejected():
    with pytest.raises(ValueError, match="720x1280"):
        hud.read_hif_hud(np.zeros((1080, 1920, 3), np.uint8), Mock())


def test_portrait_separator_does_not_shift_score_crop():
    frame = np.zeros((1280, 720, 3), np.uint8)
    frame[7:165, 295:298] = 255  # separator outside the player portrait
    frame[7:165, 307:310] = 255
    frame[7:165, 427:430] = 255
    frame[163:165, 407:430] = 255  # score obscures the rest of the bottom edge
    assert hud.player_score_roi(frame) == (306, 120, 126, 48)


LAB = os.environ.get("AUTOGAKUMAS_LAB")


@pytest.fixture(scope="module")
def actual_replay(tmp_path_factory):
    if not LAB:
        pytest.skip("set AUTOGAKUMAS_LAB for real Maa5.13 image replay")
    output = tmp_path_factory.mktemp('actual-hud-replay') / 'results.json'
    # Other product tests register AgentServer at collection time, which swaps
    # Maa's native library globally. Real offline OCR needs its own process.
    run = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(LAB), str(output)],
                         capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
    return json.loads(output.read_text('utf-8'))


@pytest.mark.parametrize("relative,expected", [
    ("fixtures/card_rules/stuck-game.png", (1, 1071, 299677)),
    ("fixtures/hand/20260813-215954-231-battle.png", (2, 22, 204)),
    ("fixtures/hif-selection-route/exam1-turn1.png", (9, 7, 0)),
    ("fixtures/hif-selection-route/exam1-turn2.png", (9, 18, 78)),
    ("fixtures/hif-selection-route/exam1-turn3.png", (9, 26, 157)),
    ("fixtures/hif-selection-route/exam1-turn4-memory.png", (18, 34, 397)),
    ("fixtures/hif-selection-route/exam1-turn6.png", (16, 39, 1241)),
    ("fixtures/hif-selection-route/exam2-five-digit-score.png", (40, 0, 15547)),
    ("fixtures/hif-selection-route/selection3-exam1-final-ready.png", (9, 7, 0)),
    ("fixtures/hif-policy-frame/hiro125-first-turn.png", (7, 13, 0)),
    ("fixtures/hif-main-inventory/stamina-stage-glyph.png", (9, 13, 0)),
    ("fixtures/hif-main-inventory/rank-three-score-overlap.png", (42, 64, 13527)),
    ("fixtures/hif-main-inventory/turn-nine-ocr-comma.png", (23, 72, 21950)),
    ("fixtures/hif-main-inventory/score-glyph-false-border.png", (41, 106, 44983)),
    ("fixtures/hif-main-inventory/last-turn-score-419277.png", (42, 66, 419277)),
    ("fixtures/hif-main-inventory/score-portrait-specks-7474.png", (42, 73, 7474)),
    ("fixtures/hif-selection-route/exam2-copies-detail-0.png", (18, 1, 710)),
])
def test_actual_exam_numbers(actual_replay, relative, expected):
    result = actual_replay[relative]
    assert (result["stamina"], result["genki"], result["score"]) == expected


@pytest.mark.parametrize('turn', (1, 2))
def test_selection_remaining_turns_are_observed(actual_replay, turn):
    assert actual_replay[f'fixtures/hif-selection-route/exam1-turn{turn}.png']['remaining'] == 11-turn


@pytest.mark.parametrize('relative,expected', [
    ('fixtures/hif-selection-route/final-turn-detail-4.png', 7380),
    ('fixtures/hif-main-details/detail-018.png', 22231),
    ('fixtures/hif-main-details/detail-132.png', 59891),
    ('fixtures/hif-main-details/detail-136.png', 70361),
    ('fixtures/hif-main-details/detail-139.png', 71514),
])
def test_portrait_and_border_fragments_do_not_become_score_punctuation(actual_replay, relative, expected):
    assert actual_replay[relative]['score'] == expected


def test_added_turn_pill_is_included(actual_replay):
    result = actual_replay['fixtures/hif-selection-route/exam2-extra-turn.png']
    assert result['remaining'] == 11
    assert result['evidence']['remaining']['base'] == 10
    assert result['evidence']['remaining']['bonus'] == 1


@pytest.mark.parametrize('phase', ['before', 'after'])
def test_stage_beams_do_not_create_extra_turn_label(actual_replay, phase):
    result = actual_replay[f'fixtures/hif-main-inventory/round2-bonus-light-{phase}.png']
    assert (result['stamina'], result['genki'], result['score'], result['remaining']) == (9, 13, 0, 12)
    assert result['evidence']['remaining']['bonus'] == 0


def test_bonus_label_remains_valid_when_touching_white_stage_light(actual_replay):
    result = actual_replay['fixtures/hif-main-inventory/bonus-pill-merged-stage-light.png']
    assert (result['stamina'], result['genki'], result['score'], result['remaining']) == (40, 147, 23432, 4)
    assert result['evidence']['remaining']['bonus'] == 1


def test_turn_digit_with_trailing_ocr_punctuation(actual_replay):
    result = actual_replay['fixtures/hif-main-inventory/turn-nine-ocr-comma.png']
    assert result['remaining'] == 9
    assert result['evidence']['remaining']['line_recognition']['text'] == '9,'


@pytest.mark.parametrize('name', ['turn8-rim-pointer.png', 'portrait-stage-light.png'])
def test_main_round_pointer_and_stage_light(actual_replay, name):
    result = actual_replay['fixtures/hif-main-inventory/' + name]
    assert result['remaining'] == 9
    assert (result['stamina'], result['genki'], result['score']) == (18, 7, 708)


@pytest.mark.parametrize('relative,expected', [
    ('fixtures/hif-selection-route/selection3-exam1-final-ready.png', {'motivation': 6}),
    ('fixtures/hif-selection-route/selection3-exam1-after-tea.png', {'motivation': 6}),
    ('fixtures/hif-selection-route/selection3-exam1-after-smile.png', {'motivation': 6, 'goodImpressionTurns': 2}),
    ('fixtures/hif-policy-frame/hiro125-first-turn.png', {'motivation': 12, 'goodImpressionTurns': 6}),
    ('fixtures/hif-main-inventory/logic-counter-bright-hand.png', {'motivation': 12, 'goodImpressionTurns': 6}),
    ('fixtures/hif-main-inventory/logic-counter-15-19.png', {'motivation': 19, 'goodImpressionTurns': 15}),
    ('fixtures/hif-main-inventory/last-turn-score-419277.png', {'motivation': 53, 'goodImpressionTurns': 199}),
    ('fixtures/hif-main-inventory/score-portrait-specks-7474.png', {'motivation': 25, 'goodImpressionTurns': 44}),
])
def test_logic_status_counters_use_720p_slots(actual_replay, relative, expected):
    assert actual_replay[relative]['logic_buffs'] == expected


@pytest.mark.parametrize("index", range(8))
def test_actual_non_exam_pages(actual_replay, index):
    result = actual_replay[f"fixtures/support-hud/case-{index}.png"]
    assert (result["stamina"], result["genki"], result["score"]) == (None, None, None)


def test_compressed_video_never_uses_merged_score(actual_replay):
    result = actual_replay["datasets/video-eval-20261025/VRT-g5GMTyk/055.png"]
    # Its active portrait border is compressed away. Unsupported input is
    # reported instead of treating three concatenated player scores as one.
    assert result["score"] in (None, 1206384)


if __name__ == '__main__':
    sys.path.insert(0, str(ROOT / 'tools'))
    from auto_gakumas_frames import MaaOCR
    reader = MaaOCR(ROOT / 'assets/resource/base')
    cases = ['fixtures/card_rules/stuck-game.png', 'fixtures/hand/20260813-215954-231-battle.png',
             'fixtures/hif-policy-frame/hiro125-first-turn.png',
             'datasets/video-eval-20261025/VRT-g5GMTyk/055.png']
    cases.extend(f'fixtures/support-hud/case-{index}.png' for index in range(8))
    cases.extend(f'fixtures/hif-selection-route/exam1-turn{turn}.png' for turn in (1, 2))
    cases.extend('fixtures/hif-selection-route/' + name for name in
                 ('exam1-turn3.png', 'exam1-turn4-memory.png', 'exam1-turn6.png'))
    cases.append('fixtures/hif-selection-route/exam2-extra-turn.png')
    cases.append('fixtures/hif-selection-route/exam2-five-digit-score.png')
    cases.extend('fixtures/hif-main-inventory/' + name for name in
                 ('turn8-rim-pointer.png', 'portrait-stage-light.png', 'stamina-stage-glyph.png',
                  'rank-three-score-overlap.png', 'turn-nine-ocr-comma.png', 'score-glyph-false-border.png',
                  'last-turn-score-419277.png'))
    cases.append('fixtures/hif-main-inventory/logic-counter-bright-hand.png')
    cases.append('fixtures/hif-main-inventory/logic-counter-15-19.png')
    cases.append('fixtures/hif-main-inventory/score-portrait-specks-7474.png')
    cases.extend(f'fixtures/hif-main-inventory/round2-bonus-light-{phase}.png' for phase in ('before', 'after'))
    cases.append('fixtures/hif-main-inventory/bonus-pill-merged-stage-light.png')
    cases.append('fixtures/hif-main-inventory/opening-solid-stage-light.png')
    cases.extend(f'fixtures/hif-main-inventory/battle-profile-2-abilities-{index:02}.png' for index in range(2, 6))
    cases.extend(f'fixtures/hif-main-inventory/round2-portrait-light-{phase}.png' for phase in ('before', 'after'))
    cases.extend('fixtures/hif-selection-route/' + name for name in
                 ('exam2-copies-detail-0.png', 'final-turn-detail-4.png'))
    cases.extend(f'fixtures/hif-main-details/detail-{index:03}.png' for index in (18, 132, 136, 139))
    cases.append('fixtures/hif-selection-route/selection3-exam1-final-ready.png')
    cases.extend('fixtures/hif-selection-route/' + name for name in
                 ('selection3-exam1-after-tea.png', 'selection3-exam1-after-smile.png'))
    results = {relative: hud.read_hif_hud(np.asarray(Image.open(Path(sys.argv[1]) / relative).convert('RGB')), reader)
               for relative in cases}
    for relative in cases:
        pixels = np.asarray(Image.open(Path(sys.argv[1]) / relative).convert('RGB'))
        results[relative]['logic_buffs'] = hud.read_logic_buffs(pixels, reader)[0]
    Path(sys.argv[2]).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')


def test_solid_stage_light_is_not_a_second_player_frame(actual_replay):
    result = actual_replay['fixtures/hif-main-inventory/opening-solid-stage-light.png']
    assert (result['stamina'], result['genki'], result['score'], result['remaining']) == (9, 13, 0, 9)


@pytest.mark.parametrize('phase', ['before', 'after'])
def test_stage_light_bottom_surface_is_not_a_portrait_border(actual_replay, phase):
    result = actual_replay[f'fixtures/hif-main-inventory/round2-portrait-light-{phase}.png']
    assert (result['stamina'], result['genki'], result['score'], result['remaining']) == (9, 13, 0, 12)


@pytest.mark.parametrize('index', range(2, 6))
def test_ability_panel_cannot_supply_a_complete_exam_hud(actual_replay, index):
    result = actual_replay[f'fixtures/hif-main-inventory/battle-profile-2-abilities-{index:02}.png']
    assert any(result.get(field) is None for field in ('stamina', 'genki', 'score', 'remaining'))
