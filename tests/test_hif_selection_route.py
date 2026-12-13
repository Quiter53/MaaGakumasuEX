"""Qualifier routing uses observed dates and current task scope."""

import copy
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from custom import hif_selection_route as route


def profile():
    result = json.loads(route.DEFAULT_PATH.read_text(encoding="utf-8"))
    result["enabled"] = True
    return result


@pytest.mark.parametrize("day,action,enabled,expected", [
    (12, "shop", True, {"きらきら紙吹雪"}),
    (19, "shop", True, {"きらきら紙吹雪"}),
    (12, "guidance", True, set()),
    (8, "shop", True, set()),
    (12, "shop", False, set()),
])
def test_route_shop_targets_are_limited_to_observed_consultation(day, action, enabled, expected):
    ctx = context()
    route._save_state(ctx, {"day": day, "action": action})
    with patch.object(route, "active_profile", return_value=profile() if enabled else None):
        assert route.shop_targets(ctx) == expected


def context():
    ctx = Mock()
    ctx.tasker.stopping = False
    ctx.image = np.zeros((1279, 720, 3), np.uint8)
    ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = ctx.image
    nodes = {
        "ProduceChooseDifficulty": {"recognition": {"param": {"expected": ["選抜"]}}},
        "ProduceChooseScenario": {"recognition": {"param": {"template": ["produce/produce_mainpage_hif.png"]}}},
        "ProduceEntryFlag": {"next": ["ProduceEntry"]},
        "Produce": {"attach": {}},
    }
    ctx.nodes = nodes
    ctx.get_node_data.side_effect = lambda name: copy.deepcopy(nodes.get(name, {}))
    def override(values):
        for name, value in values.items():
            nodes.setdefault(name, {}).update(copy.deepcopy(value))
    ctx.override_pipeline.side_effect = override
    return ctx


@pytest.mark.parametrize("exam,left,day", [(1,6,1),(1,1,6),(1,0,7),(2,5,8),(2,1,12),(2,0,13),(3,6,14),(3,1,19),(3,0,20)])
def test_calendar_uses_exam_number_and_countdown(exam, left, day):
    assert route.parse_progress([f"選抜試験{exam}まで", f"{left}日"]) == route.Progress(exam, left, day)


@pytest.mark.parametrize("texts", [["6日"], ["本戦1まで", "6日"], ["選抜試験2まで", "6日"],
                                  ["選抜試験1まで", "16日"], ["選抜試験1まで", "6日", "5日"],
                                  ["選抜試験1まで選抜試験2まで", "1日"]])
def test_ambiguous_or_other_scene_date_is_unknown(texts):
    assert route.parse_progress(texts) is None


def test_public_default_is_off_and_valid_when_enabled():
    assert not json.loads(route.DEFAULT_PATH.read_text(encoding="utf-8"))["enabled"]
    assert route.validate_profile(profile())["lesson_attributes"][0] == "Da"


@pytest.mark.parametrize("key,value", [("lesson_attributes",["Da","Da","Vi"]), ("days",["supply"]*20),
                                      ("outing_option",True), ("class_effects",{"3":"好印象"})])
def test_invalid_route_is_rejected(key,value):
    data = profile()
    data[key] = value
    with pytest.raises(route.RouteError):
        route.validate_profile(data)


def test_hif_qualifier_only(tmp_path):
    config = tmp_path / "route.json"
    config.write_text(json.dumps(profile()), encoding="utf-8")
    ctx = context()
    with patch.object(route, "CONFIG_PATH", config):
        assert route.active_profile(ctx)
        ctx.nodes["ProduceEntryFlag"]["next"] = ["ProduceEntryHIF"]
        assert route.active_profile(ctx) is None
        ctx.nodes["ProduceEntryFlag"]["next"] = ["ProduceEntry"]
        ctx.nodes["ProduceChooseScenario"]["recognition"]["param"]["template"] = ["produce/produce_mainpage_nia.png"]
        assert route.active_profile(ctx) is None


def test_schedule_only_clicks_observed_day_action():
    ctx = context()
    p = route.Progress(1,6,1)
    tiles = {"shop":[130,1060,80,30], "supply":[300,1060,120,30], "guidance":[480,1060,100,30]}
    with patch.object(route,"active_profile",return_value=profile()), patch.object(route,"read_progress",return_value=p), \
         patch.object(route,"read_activity_tiles",return_value=tiles), patch("time.sleep"), \
         patch("custom.produce.shop.ProduceShoppingAuto._reset_visit"):
        assert route.schedule(ctx,ctx.image) is True
    ctx.tasker.controller.post_click.assert_called_once_with(360,1075)
    assert route._state(ctx)["day"] == 1
    assert route._state(ctx)["action"] == "supply"


def test_changed_date_never_reuses_stable_button():
    ctx = context()
    with patch.object(route,"active_profile",return_value=profile()), patch.object(route,"read_progress",side_effect=[route.Progress(1,6,1),route.Progress(1,5,2)]), patch("time.sleep"):
        assert route.schedule(ctx,ctx.image) is False
    ctx.tasker.controller.post_click.assert_not_called()


def test_ambiguous_or_unstable_activity_does_not_use_first_button():
    ctx = context()
    with patch.object(route,"active_profile",return_value=profile()), patch.object(route,"read_progress",return_value=route.Progress(1,6,1)), \
         patch.object(route,"read_activity_tiles",side_effect=[{"supply":[300,1060,100,30]},{}]), patch("time.sleep"):
        assert route.schedule(ctx,ctx.image) is False
    ctx.tasker.controller.post_click.assert_not_called()


def test_two_identical_calendar_frames_do_not_increment_day():
    ctx = context()
    p = route.Progress(1,6,1)
    with patch.object(route,"active_profile",return_value=profile()), patch.object(route,"read_progress",return_value=p), \
         patch.object(route,"read_activity_tiles",return_value={"supply":[300,1060,100,30]}), patch("time.sleep"), \
         patch("custom.produce.shop.ProduceShoppingAuto._reset_visit"):
        assert route.schedule(ctx,ctx.image)
        assert route.schedule(ctx,ctx.image)
    assert route._state(ctx)["day"] == 1


def test_non_target_calendar_and_text_do_not_form_activity():
    ctx = context()
    rows = [NS(text="差し入れ終了時",box=[300,1060,110,30],score=.99),
            NS(text="差し入れ",box=[300,100,110,30],score=.99)]
    with patch.object(route,"_ocr",return_value=rows):
        assert route.read_activity_tiles(ctx,ctx.image) == {}


def test_guidance_requires_actual_upgrade_evidence_not_normalized_name():
    ctx = context()
    with patch("custom.owned_deck.OwnedDeckReader") as reader, patch.object(route,"read_activity_tiles",return_value={}):
        reader.return_value.inspect.return_value = NS(restored=True, counts={"きらきら紙吹雪":1})
        with pytest.raises(route.RouteError,match="强化"):
            route._guidance_action(ctx,ctx.image,route.Progress(2,1,12),profile(),{})


def test_missing_target_proven_by_complete_deck_uses_shop():
    ctx = context()
    with patch("custom.owned_deck.OwnedDeckReader") as reader, patch.object(route,"read_activity_tiles",return_value={}):
        reader.return_value.inspect.return_value = NS(restored=True,counts={"きらきら紙吹雪":0})
        assert route._guidance_action(ctx,ctx.image,route.Progress(2,1,12),profile(),{}) == "shop"


def test_day19_does_not_assume_guidance_after_day12_shop():
    ctx = context()
    with patch("custom.owned_deck.OwnedDeckReader") as reader, patch.object(route,"read_activity_tiles",return_value={}):
        reader.return_value.inspect.return_value = NS(restored=False,counts=None)
        with pytest.raises(route.RouteError):
            route._guidance_action(ctx,ctx.image,route.Progress(3,1,19),profile(),{"day12_completed":"shop"})


@pytest.mark.parametrize("names,want", [(["ポーチ(赤)","ポーチ(緑)","ポーチ(黄)"],"ポーチ(黄)"),
                                      (["うさぎ(黄)","ロボ(黄)","インコ(黄)"],"ロボ(黄)"),
                                      (["うさぎ","ロボ","もじゃ"],"ロボ"),
                                      (["うさぎ","もじゃ","インコ"],"もじゃ"),
                                      (["リボンロボ","羽ロボ","花ロボ"],"花ロボ"),
                                      (["メダルもじゃ","羽もじゃ","リボンもじゃ"],"羽もじゃ")])
def test_item_policy_uses_names_not_positions(names,want):
    candidates = [(name,[50+i*200,600,160,30]) for i,name in enumerate(names)]
    assert route.choose_item(candidates,profile())[0] == want


@pytest.mark.parametrize("names", [["ポーチ(黄)"],["ロボ","ロボ"],["ポーチ(黄)","花ロボ"],["うさぎ","インコ"]])
def test_unknown_or_mixed_item_choices_are_not_guessed(names):
    assert route.choose_item([(name,[50,600,100,30]) for name in names],profile()) is None


def test_robot_item_title_normalizes_identical_glyph_without_matching_prose():
    assert route.item_name('花口ボ（黄）') == '花ロボ(黄)'
    assert route.item_name('リボン口ボ(黄)') == 'リボンロボ(黄)'
    assert route.item_name('レッスン終了時、花口ボを獲得') is None
    assert route.item_name('花口ボ(紫)') is None


def test_item_detail_from_wrong_slot_never_receives():
    ctx = context()
    with patch.object(route, 'active_profile', return_value=profile()), \
         patch.object(route, 'item_page', return_value=True), \
         patch.object(route, 'selected_item', return_value=('ポーチ(黄)', 1)), patch('time.sleep'):
        assert not route.ProduceHIFSelectionItemAuto().run(ctx, None)
    assert ctx.tasker.controller.post_click.call_args_list == [((144, 858),)]


def test_item_changed_after_selection_never_receives():
    ctx = context()
    reads = [('ポーチ(緑)', 0)] * 2 + [('ポーチ(黄)', 1)] * 2 + [('ポーチ(赤)', 2)] * 2 + [('ポーチ(赤)', 2)]
    with patch.object(route, 'active_profile', return_value=profile()), \
         patch.object(route, 'item_page', return_value=True), \
         patch.object(route, 'selected_item', side_effect=reads), patch('time.sleep'):
        assert not route.ProduceHIFSelectionItemAuto().run(ctx, None)
    assert len(ctx.tasker.controller.post_click.call_args_list) == 4
    assert ctx.tasker.controller.post_click.call_args.args == (360, 858)


def test_original_lesson_default_stays_first_option():
    from custom.produce.options import ProduceHIFChooseClassAuto
    rows = [("Vo",[50,600,600,70]),("Vo",[50,700,600,70]),("Vo",[50,800,600,70])]
    assert ProduceHIFChooseClassAuto()._lesson_option(None,None,rows,2) == rows[1]


def test_class_preview_requires_two_matching_effect_reads():
    ctx = context()
    rows = [("Vo", [52, 661, 616, 79])]
    with patch("custom.hif.read_hif_choices", return_value=("option", rows)), \
         patch.object(route, "selected_option", return_value=True), \
         patch.object(route, "_capture", return_value=ctx.image), \
         patch.object(route, "_click") as click, \
         patch.object(route, "_ocr", return_value=[NS(text="好印象関係のスキルカードを選択して獲得")]):
        assert route.preview_class_effect(ctx, ctx.image, rows, "好印象") == rows[0]
        click.assert_not_called()


def test_class_preview_does_not_confirm_a_changing_or_wrong_effect():
    ctx = context()
    rows = [("Vo", [52, 661, 616, 79])]
    with patch("custom.hif.read_hif_choices", return_value=("option", rows)), \
         patch.object(route, "selected_option", return_value=True), \
         patch.object(route, "_capture", return_value=ctx.image), \
         patch.object(route, "_ocr", side_effect=[[NS(text="好印象関係のスキルカード")], [NS(text="やる気関係のスキルカード")]]):
        assert route.preview_class_effect(ctx, ctx.image, rows, "好印象") is None
