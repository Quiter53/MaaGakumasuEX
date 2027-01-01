"""A missing hand detection is not proof that the selected card was played."""

from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest
from custom.battle_drinks import CardNameReader
from custom.produce.battle import ProduceCardsAuto


@pytest.fixture
def confirmation(monkeypatch):
    ctx = Mock()
    ctx.tasker.stopping = False
    ctx.run_recognition.return_value = NS(hit=True, all_results=[])
    frame = np.zeros((1280, 720, 3), np.uint8)
    frame[1115:1145, 189:275] = (71, 156, 255)
    ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = frame
    monkeypatch.setattr("custom.produce.shared._detect_disconnect_screen", lambda *_: False)
    monkeypatch.setattr("custom.produce.battle.time.sleep", lambda *_: None)
    monkeypatch.setattr(CardNameReader, "_panel_title_roi", staticmethod(lambda image: [120, 588, 480, 48]))
    return ctx, frame, [149, 885, 179, 247]


def test_merged_select_label_does_not_confirm_or_retry(confirmation):
    ctx, frame, box = confirmation
    exact = NS(text="SELECT", score=.999, box=[189, 1115, 86, 32])
    merged = NS(text="5+ SELECT 意", score=.99, box=[148, 1100, 179, 41])
    with patch("custom.battle_drinks.ocr", side_effect=[[exact]] + [[merged]] * 9):
        assert not ProduceCardsAuto()._confirm_card_submission(ctx, frame, box)
    ctx.tasker.controller.post_click.assert_not_called()


def test_ambiguous_frame_breaks_the_pair_required_to_retry(confirmation):
    ctx, frame, box = confirmation
    readings = [box, box, box, None, box, box, box, box, box, box]
    with patch.object(CardNameReader, "locate_raised", side_effect=readings):
        assert not ProduceCardsAuto()._confirm_card_submission(ctx, frame, box)
    ctx.tasker.controller.post_click.assert_not_called()


@pytest.mark.parametrize("missing", ["panel", "badge"])
def test_submission_can_advance_after_a_temporary_miss(confirmation, missing):
    ctx, frame, box = confirmation
    after = frame.copy()
    if missing == "badge":
        after[1100:1165] = 0
    captures = ctx.tasker.controller.post_screencap.return_value.wait.return_value.get
    captures.side_effect = [frame, after]
    with patch.object(CardNameReader, "locate_raised", return_value=None), \
            patch.object(CardNameReader, "_panel_title_roi", side_effect=lambda image: None if image is after and missing == "panel" else box):
        assert ProduceCardsAuto()._confirm_card_submission(ctx, frame, box)
    assert captures.call_count == 2
    ctx.tasker.controller.post_click.assert_not_called()


def test_same_card_reconfirmed_across_frames_still_retries_once(confirmation):
    ctx, frame, box = confirmation
    with patch.object(CardNameReader, "locate_raised", return_value=box):
        assert not ProduceCardsAuto()._confirm_card_submission(ctx, frame, box)
    ctx.tasker.controller.post_click.assert_called_once_with(238, 1008)


def test_capture_failure_cannot_count_as_a_play(confirmation):
    ctx, frame, box = confirmation
    ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = None
    assert not ProduceCardsAuto()._confirm_card_submission(ctx, frame, box)
    ctx.tasker.controller.post_click.assert_not_called()
