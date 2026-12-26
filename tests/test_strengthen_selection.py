"""Event strengthening uses the requested tiers and the existing confirmation pipeline."""

import json
import itertools
from types import SimpleNamespace as NS
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import pytest
from custom.reward_layout import reward_card_row, strengthen_card_boxes
from custom.produce.rewards import ProduceChooseRewardAuto, ProduceChooseStrengthenAuto


def card(name, rarity, extra="no", index=0):
    return dict(name=name, name_key=name, rarity=rarity, extra_action=extra,
                name_confidence=0.95, box=[89 + index * 140, 700, 123, 123])


def test_priority_order_and_whitelist_independent_of_position():
    ordered = [card("white", "R"), card("SSR+", "SSR", "yes"), card("SR+", "SR", "yes"),
               card("SSR", "SSR"), card("SR", "SR"), card("R", "R")]
    for candidates in itertools.permutations(ordered):
        assert sorted(candidates, key=lambda item: ProduceChooseStrengthenAuto.selection_key(item, {"white"}), reverse=True) == ordered


@pytest.mark.parametrize("extra", ["yes", "no", "unknown"])
def test_r_extra_does_not_leapfrog_requested_ssr_sr_tiers(extra):
    assert ProduceChooseStrengthenAuto.selection_key(card("SR", "SR"), set()) > ProduceChooseStrengthenAuto.selection_key(card("R", "R", extra), set())


def detection(box, label="cards", score=0.9):
    return NS(box=box, label=label, score=score)


def test_sparse_strengthen_grid_keeps_top_row_and_skips_disabled_slots():
    # The only two playable cards in a live event were both above y=700.
    results = [detection([21, 391, 253, 291]), detection([228, 693, 115, 121], score=0.45),
               detection([521, 694, 116, 129], score=0.53), detection([82, 843, 114, 120], "useless"),
               detection([374, 989, 115, 127], "useless")]
    assert reward_card_row([{"box": item.box} for item in results if item.label == "cards"]) == []
    boxes = strengthen_card_boxes(results)
    assert len(boxes) == 2
    for (x, y, w, h), cx in zip(boxes, (286, 578)):
        assert abs(x + w / 2 - cx) <= 3 and abs(y + h / 2 - 756) <= 5 and w == h


def test_grid_merges_recommendations_rejects_conflicts_and_clipped_rows():
    results = [detection([82, 990, 116, 118]), detection([367, 688, 129, 146], "suggestions"),
               detection([375, 694, 115, 121]), detection([228, 845, 115, 116]),
               detection([228, 845, 115, 118], "useless"), detection([82, 843, 115, 65]),
               detection([520, 1104, 116, 117]), detection([150, 845, 116, 116])]
    for order in (results, reversed(results)):
        boxes = strengthen_card_boxes(order)
        assert len(boxes) == 2
        assert 370 <= boxes[0][0] <= 379 and 80 <= boxes[1][0] <= 85
    assert len(strengthen_card_boxes([results[1]])) == 1
    assert not strengthen_card_boxes([results[4]])


@pytest.mark.parametrize("outcome", [
    "normal", "whitelist_off", "moving", "scene_left", "disconnect", "stopped",
    "confirm_absent", "left_after_click", "unrecognized", "all_gray", "base_only", "base_and_safe",
])
def test_strengthen_entry_owns_selection_and_only_then_confirms(outcome):
    context = Mock()
    context.tasker.stopping = outcome == "stopped"
    frame = np.zeros((1280, 720, 3), np.uint8)
    context.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = frame
    candidates = [card("SSR+", "SSR", "yes"), card("white", "R", index=1)]
    candidates[0]["box"] = [82, 698, 116, 116]
    candidates[1]["box"] = [228, 844, 116, 116]
    plan = None
    if outcome.startswith("base_"):
        from custom.hif_deck import Plan, Target

        plan = Plan("main", "集中", (Target("愛嬌", "base"),))
        candidates[0].update(name_key="愛嬌", name="愛嬌")
        candidates[1].update(name_key=None if outcome == "base_only" else "ハイタッチ")

    def recognize(name, image):
        if name == "ProduceRecognitionCards":
            return NS(hit=outcome != "unrecognized", all_results=[detection(item["box"]) for item in candidates])
        if outcome == "left_after_click" and name == "ProduceChooseStrengthenFlag":
            return NS(hit=not context.tasker.controller.post_click.called)
        return NS(hit=outcome != "scene_left" and (name != "ProduceChooseStrengthen" or outcome != "confirm_absent"))

    context.run_recognition.side_effect = recognize
    lists = {"whitelist": {"enabled": outcome != "whitelist_off", "cards": ["white"]}}
    with patch("custom.produce.shared._load_card_lists", return_value=lists), \
         patch("custom.produce.rewards.current_plan", return_value=plan), \
         patch("custom.produce.shared._detect_disconnect_screen", return_value=outcome == "disconnect"), \
         patch("custom.produce.rewards.time.sleep"), \
         patch("custom.produce.rewards.deck_card_disabled", return_value=outcome == "all_gray"), \
         patch.object(ProduceChooseRewardAuto, "_evaluate", return_value=candidates) as evaluate, \
         patch.object(ProduceChooseRewardAuto, "_reward_frames_stable", side_effect=lambda before, after: before is not None and outcome != "moving"):
        assert ProduceChooseStrengthenAuto().run(context, None) == (outcome != "base_only")
    if outcome == "base_only":
        context.tasker.post_stop.assert_called_once()
        context.tasker.controller.post_click.assert_not_called()
        context.run_task.assert_not_called()
        return
    if outcome in ("moving", "scene_left", "disconnect", "stopped", "unrecognized", "all_gray"):
        context.tasker.controller.post_click.assert_not_called()
        context.run_task.assert_not_called()
        evaluate.assert_not_called()
    else:
        evaluate.assert_called_once_with(context, frame, verified_boxes=[item["box"] for item in candidates])
        expected = candidates[0 if outcome == "whitelist_off" else 1]["box"]
        context.tasker.controller.post_click.assert_called_once_with(expected[0] + expected[2] // 2, expected[1] + expected[3] // 2)
        if outcome in ("confirm_absent", "left_after_click"):
            context.run_task.assert_not_called()
        else:
            context.run_task.assert_called_once_with("ProduceChooseStrengthen")


def test_pipeline_does_not_preselect_first_card_or_confirm_failed_selection():
    data = json.loads((Path(__file__).resolve().parents[1] / "assets/resource/base/pipeline/Produce.json").read_text("utf-8"))
    assert data["ProduceChooseStrengthenFlag"]["action"]["type"] == "DoNothing"
    assert data["ProduceChooseStrengthenClick"]["action"]["param"]["custom_action"] == "ProduceChooseStrengthenAuto"
    assert data["ProduceChooseStrengthenClick"]["next"] == []
    assert data["ProduceChooseStrengthen"]["recognition"]["param"]["template"] == "produce/strengthen.png"
