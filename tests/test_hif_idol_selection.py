"""HIF main-event saved-memory selection, separate from normal idol setup."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'agent'))
from custom.hif import read_hif_idol_selection
from custom.reco.produce import ProduceChooseIdolAuto, ProduceHIFChooseIdolAuto


def result(text, hit=True):
    return NS(hit=hit, filtered_results=[NS(text=text)])


@pytest.mark.parametrize('first,second,accepted', [
    ('1.アイドル選択', '選抜試験メモリー', True),
    ('アイドル選択', ' 選抜試験メモリー ', True),
    ('アイドル選択', 'メモリー', False),
    ('開始確認', '選抜試験メモリー', False),
    ('アイドル選択', '選抜試験メモリーの説明', False),
])
def test_both_exact_hif_headers_are_required(first, second, accepted):
    context = Mock()
    context.run_recognition.side_effect = [result(first), result(second)]
    image = np.zeros((1279, 720, 3), np.uint8)
    assert (read_hif_idol_selection(context, image) is not None) is accepted
    context.tasker.controller.post_click.assert_not_called()


def test_hif_layout_does_not_replace_the_normal_layout():
    assert ProduceChooseIdolAuto.IDENTITY_LAYOUTS == (
        ([400, 98, 320, 64], [340, 60, 380, 45]), ([440, 128, 280, 64], [380, 90, 320, 45]),
    )
    fields = [
        [('篠澤広', [470, 150, 229, 59])],
        [('[みちなるひろがる]', [480, 116, 214, 36])],
    ]
    assert ProduceHIFChooseIdolAuto._matches_lines(fields, '篠澤広', 'みちなるひろがる')
    assert not ProduceChooseIdolAuto._matches_lines(fields, '篠澤広', 'みちなるひろがる')
    assert not ProduceHIFChooseIdolAuto._matches_lines(fields, '篠澤広', 'ガラクタロード')


def test_target_recognition_stops_before_identity_on_another_page():
    context = Mock()
    context.run_recognition.return_value = result('', False)
    assert ProduceHIFChooseIdolAuto().analyze(context, NS(
        image=np.zeros((1280, 720, 3), np.uint8),
        custom_recognition_param=json.dumps({'idol_name': '篠澤広', 'song_name': 'みちなるひろがる'}),
    )) is None
    assert context.run_recognition.call_count == 1


def test_desktop_capture_never_runs_page_ocr():
    context = Mock()
    assert read_hif_idol_selection(context, np.zeros((1080, 1920, 3), np.uint8)) is None
    context.run_recognition.assert_not_called()


def test_actual_hif_selection_pipeline_in_native_maa(tmp_path):
    lab, image = os.environ.get('AUTOGAKUMAS_LAB'), os.environ.get('AUTOGAKUMAS_HIF_IDOL_IMAGE')
    if lab and not image:
        image = Path(lab) / 'fixtures/hif-idol-selection/hiro-michinaru.png'
    if not lab or not image or not Path(image).is_file():
        pytest.skip('set AUTOGAKUMAS_LAB with the hif-idol-selection fixture, or AUTOGAKUMAS_HIF_IDOL_IMAGE')
    output = tmp_path / 'hif-idol-replay.json'
    run = subprocess.run([
        sys.executable, str(ROOT / 'tests/run_hif_idol_selection_replay.py'),
        '--image', str(Path(image).resolve()), '--fixtures', str(Path(lab).resolve() / 'fixtures'), '--output', str(output),
    ], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
    report = json.loads(output.read_text(encoding='utf-8'))
    assert report['passed'] and report['live_inputs'] == 0
    assert report['simulated_clicks'] == 1
