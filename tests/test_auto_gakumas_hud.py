"""Numeric HUD regressions. AUTOGAKUMAS_LAB enables real Maa image replay."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import numpy as np
from PIL import Image
import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("auto_gakumas_hud_under_test", ROOT / "tools/auto_gakumas_hud.py")
hud = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hud)


def ocr_result(*texts):
    return {"lines": [{"text": text} for text in texts]}


@pytest.mark.parametrize("text,expected", [("０", 0), ("299,677", 299677), (" 1071 ", 1071),
                                          ("29,9677", None), ("1 2", None), ("HP1", None),
                                          ("1/40", None), ("-1", None), ("10000000", None)])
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


def test_native_and_scaled_must_agree():
    ocr = Mock()
    ocr.recognize_array.side_effect = [ocr_result("21"), ocr_result("27")]
    value, evidence = hud.read_number(ocr, np.zeros((1280, 720, 3), np.uint8), hud.HP_ROI, 99)
    assert value is None
    assert evidence["native"]["lines"][0]["text"] == "21"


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
])
def test_actual_exam_numbers(actual_replay, relative, expected):
    result = actual_replay[relative]
    assert (result["stamina"], result["genki"], result["score"]) == expected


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
             'datasets/video-eval-20261025/VRT-g5GMTyk/055.png']
    cases.extend(f'fixtures/support-hud/case-{index}.png' for index in range(8))
    results = {relative: hud.read_hif_hud(np.asarray(Image.open(Path(sys.argv[1]) / relative).convert('RGB')), reader)
               for relative in cases}
    Path(sys.argv[2]).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
