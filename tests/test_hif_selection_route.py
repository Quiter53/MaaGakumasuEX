"""Qualifier routing uses observed dates and current task scope."""

import sys
import copy
import json
from types import SimpleNamespace as NS
from pathlib import Path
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


def test_optional_hero_template_is_off_and_valid_when_enabled():
    assert not json.loads(route.DEFAULT_PATH.read_text(encoding="utf-8"))["enabled"]
    assert route.validate_profile(profile())["lesson_attributes"][0] == "Da"


@pytest.fixture
def builtin(tmp_path, monkeypatch):
    monkeypatch.setattr(route, "CONFIG_PATH", tmp_path / "route.json")
    monkeypatch.setattr(route.time, "sleep", lambda _: None)
    return context()


def test_qualifier_uses_calendar_only_without_a_user_file(builtin):
    assert route.default_route(builtin)
    assert route.active_profile(builtin) is None
    assert route.shop_targets(builtin) == set()
    for enabled in (False, True):
        route.CONFIG_PATH.write_text(json.dumps({**profile(), "enabled": enabled}), encoding="utf-8")
        assert not route.default_route(builtin)
        assert bool(route.active_profile(builtin)) == enabled
        if not enabled:
            with patch.object(route, "read_progress", return_value=route.Progress(1, 5, 2)):
                assert route.schedule(builtin, builtin.image) is None


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("has_supply", [True, False])
def test_first_day_requires_supply_even_with_a_personal_calendar(builtin, enabled, has_supply):
    cfg = {**profile(), "enabled": enabled}
    cfg["days"][0] = "shop"
    route.CONFIG_PATH.write_text(json.dumps(cfg), encoding="utf-8")
    tiles = {"shop": [140, 1060, 60, 30], "guidance": [500, 1060, 60, 30]}
    if has_supply:
        tiles["supply"] = [330, 1060, 60, 30]
    with patch.object(route, "read_progress", return_value=route.Progress(1, 6, 1)), \
         patch.object(route, "read_activity_tiles", return_value=tiles):
        assert route.schedule(builtin, builtin.image) is has_supply
    if has_supply:
        builtin.tasker.controller.post_click.assert_called_once_with(360, 1075)
    else:
        builtin.tasker.controller.post_click.assert_not_called()


@pytest.mark.parametrize("node,override", [
    ("ProduceChooseDifficulty", {"expected": "本戦"}),
    ("ProduceChooseScenario", {"template": ["produce/produce_mainpage_nia.png"]}),
    ("ProduceEntryFlag", {"next": [{"name": "ProduceEntryHIF"}]}),
])
def test_default_never_runs_on_other_tasks(builtin, node, override):
    builtin.nodes[node] = override
    assert route.schedule(builtin, builtin.image) is None
    assert route.options(builtin, None) is None
    assert route.ProduceHIFSelectionSchedule().analyze(builtin, NS(image=builtin.image)) is None
    builtin.tasker.controller.post_click.assert_not_called()


def test_only_approved_outing_days_depend_on_health():
    days = ["supply", "lesson", "class", "lesson", "outing", "class", "exam",
            "supply", "lesson", "class", "lesson", "guidance", "exam",
            "supply", "lesson", "supply", "class", "lesson", "shop", "exam"]
    assert [route.default_action(day, (42, 42)) for day in range(1, 21)] == days
    for day, expected in enumerate(days, 1):
        assert route.default_action(day, (0, 42)) == ("outing" if day in (8, 14, 16) else expected)


@pytest.mark.parametrize("day,exam,left,hp,expected", [
    (8, 2, 5, 20, "outing"), (8, 2, 5, 21, "supply"),
    (14, 3, 6, 20, "outing"), (14, 3, 6, 21, "supply"),
    (16, 3, 4, 12, "outing"), (16, 3, 4, 13, "supply"),
])
def test_schedule_reserves_upcoming_lessons(builtin, day, exam, left, hp, expected):
    tiles = {"supply": [330, 1060, 60, 30], "outing": [140, 1060, 60, 30]}
    with patch.object(route, "read_progress", return_value=route.Progress(exam, left, day)), \
         patch.object(route, "read_activity_tiles", return_value=tiles), \
         patch.object(route, "read_health", return_value=(hp, 42)) as hud:
        assert route.schedule(builtin, builtin.image) is True
    assert hud.call_count == 2
    assert route._state(builtin)["action"] == expected
    builtin.tasker.controller.post_click.assert_called_once_with(tiles[expected][0] + 30, 1075)


@pytest.mark.parametrize("reads", [[None], [(20, 42), None], [(20, 42), (21, 42)], [(20, 42), (20, 41)]])
def test_uncertain_health_does_not_spend_a_day(builtin, reads):
    with patch.object(route, "read_progress", return_value=route.Progress(2, 5, 8)), \
         patch.object(route, "read_activity_tiles", return_value={"outing": [140, 1060, 60, 30]}), \
         patch.object(route, "read_health", side_effect=reads):
        assert route.schedule(builtin, builtin.image) is False
    builtin.tasker.controller.post_click.assert_not_called()
    assert not route._state(builtin)


def test_missing_outing_never_substitutes_supply(builtin):
    with patch.object(route, "read_progress", return_value=route.Progress(3, 4, 16)), \
         patch.object(route, "read_activity_tiles", return_value={"supply": [330, 1060, 60, 30]}), \
         patch.object(route, "read_health", return_value=(10, 42)):
        assert route.schedule(builtin, builtin.image) is False
    builtin.tasker.controller.post_click.assert_not_called()


@pytest.mark.parametrize("day,exam,action,task", [
    (12, 2, "guidance", "ProduceGuideEntry"), (19, 3, "shop", "ProduceShoppingEntry"),
])
def test_guidance_and_shop_do_not_branch_on_cards_or_points(builtin, day, exam, action, task):
    tiles = {"guidance": [310, 1060, 100, 30], "shop": [120, 1060, 100, 30]}
    with patch.object(route, "read_progress", return_value=route.Progress(exam, 1, day)), \
         patch.object(route, "read_activity_tiles", return_value=tiles), \
         patch.object(route, "_guidance_action", side_effect=AssertionError), \
         patch.object(route, "read_health", side_effect=AssertionError):
        assert route.schedule(builtin, builtin.image)
    assert route._state(builtin)["action"] == action
    builtin.run_task.assert_called_once_with(task)
    assert not route.shop_targets(builtin)


@pytest.mark.parametrize("exam,day", [(1, 7), (2, 13), (3, 20)])
def test_exams_stay_with_exam_pipeline(builtin, exam, day):
    with patch.object(route, "read_progress", return_value=route.Progress(exam, 0, day)), \
         patch.object(route, "_ocr", side_effect=AssertionError):
        assert route.ProduceHIFSelectionSchedule().analyze(builtin, NS(image=builtin.image)) is None
    builtin.tasker.controller.post_click.assert_not_called()


@pytest.mark.parametrize("effect,option", [
    ("感性·好调", 1), ("理性·好印象", 1), ("非凡·强气", 1),
    ("感性·集中", 2), ("理性·干劲", 2), ("非凡·全力", 2),
])
def test_qualifier_uses_idol_class_and_ignores_main_battle_settings(builtin, effect, option):
    params = {"first": "Da", "second": "Vi", "effect": effect}
    builtin.nodes["ProduceChooseNIAEventFlag"] = {"action": {"param": {"custom_action_param": json.dumps(params)}}}
    builtin.nodes["ProduceHIFStrategy"] = {"attach": {"lesson_attribute": "third", "lesson_option": 3}}
    handler = route.lesson_handler(None, 3, "class")
    assert handler._lesson_attribute(builtin, None, [], "授業") == "Da"
    assert handler._strategy(builtin)["lesson_option"] == option


def test_resume_outing_without_calendar_uses_preview_and_does_not_roll_randomly(builtin):
    with patch("custom.hif.read_hif_choice_kind", return_value=None), \
         patch("custom.hif.outing_header", return_value=[69, 49, 85, 26]), \
         patch("custom.outing.choose_outing") as choose:
        assert route.options(builtin, None)
        choose.assert_called_once_with(builtin, builtin.image)


def test_unknown_day_does_not_fall_through_to_teacher_or_generic_picker(builtin):
    from custom.produce.events import ProduceChooseEventAuto

    with patch.object(route, "read_progress", return_value=None), \
         patch.object(ProduceChooseEventAuto, "_choose_best_event", side_effect=AssertionError):
        assert not ProduceChooseEventAuto().run(builtin, None)
    builtin.tasker.controller.post_click.assert_not_called()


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
