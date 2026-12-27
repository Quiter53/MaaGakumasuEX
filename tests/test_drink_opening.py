"""A reroll may only retire its own fresh qualifier on two explicit misses."""

import json
from types import SimpleNamespace as NS
from pathlib import Path
from dataclasses import replace
from unittest.mock import Mock, call, patch

import numpy as np
import pytest
from custom import hif_preview as preview
from custom.produce import drink_opening as d
from custom.produce import opening_items as items
from custom.produce.opening_items import ItemPage, ItemState

ROOT = Path(__file__).resolve().parents[1]
IMG = np.zeros((1280, 720, 3), dtype=np.uint8)
SUPPLY = d.Screen(1, (305, 1064, 110, 30))
BLUE = d.Screen(2, (284, 950, 150, 164), True, 391)
NORMAL = replace(BLUE, sp=False)
CLASS = d.Screen(3, (284, 950, 150, 164), dance=451)


def line(text, x=280, y=740, w=86, h=24, score=0.995):
    return NS(text=text, score=score, box=[x, y, w, h])


@pytest.fixture
def opening(monkeypatch):
    monkeypatch.setattr(d.time, "sleep", lambda _: None)
    ctx = Mock()
    ctx.tasker.stopping = False
    ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = IMG
    ctx.tasker.controller.post_click.return_value.wait.return_value.succeeded = True
    monkeypatch.setattr(d.shared, "_detect_disconnect_screen", lambda *_: False)
    return d.Opening(ctx)


def test_task_is_separate_disabled_and_bounded():
    for variant in ("produce", "produce_cn"):
        tasks = json.loads((ROOT / f"assets/tasks/{variant}.json").read_text(encoding="utf8"))
        [task] = [t for t in tasks["task"] if t["entry"] == "ProduceDrinkOpening"]
        assert task["default_check"] is False and task["name"].startswith("刷小饮料开局")
        assert "小饮料开局局数上限" in task["option"]
        assert "培育模式" not in task["option"]
    node = json.loads((ROOT / "assets/resource/base/pipeline/Produce.json").read_text(encoding="utf8"))["ProduceDrinkOpening"]
    assert node["next"] == []
    assert node["action"]["param"]["custom_action_param"]["attempts"] == "3"


def test_task_never_starts_from_an_existing_run(opening):
    with patch.object(d, "qualifier_task", return_value=True), patch.object(d, "_kanae_unavailable", return_value=False):
        opening.context.get_node_data.return_value = {}
        opening.context.run_recognition.return_value = NS(hit=True)
        with pytest.raises(d.OpeningStop, match="已有"):
            opening.prepare()
        opening.context.run_recognition.return_value = None
        with pytest.raises(d.OpeningStop, match="主页"):
            opening.prepare()
    opening.context.run_task.assert_not_called()
    opening.context.tasker.controller.post_click.assert_not_called()


@pytest.mark.parametrize("skip", [False, True])
def test_prepare_isolates_saved_team_ap_and_exits(skip):
    target = "ProduceChooseIdolNext" if skip else "ProduceChooseIdolFlag"
    c = NS(get_node_data=lambda _: {"next": [{"name": target}]})
    nodes = d.setup_overrides(c)
    assert nodes["ProduceChooseDifficulty"] == {"expected": "選抜", "next": ["ProduceLackAP", target]}
    assert nodes["ProduceUseItem"]["next"] == ["ProduceLauncher"]
    assert nodes["ProduceChooseSupport"]["action"]["param"]["target_offset"] == [0, -90, 0, 0]
    for key in ("ProduceLackAPRestore", "ProduceChooseMemory", "ProduceUseNote", "ProduceUsePt", "ProduceSkipPreparation"):
        assert nodes[key]["enabled"] is False
    for key in ("ProduceContinue", "ProduceLackAP", "ProduceLauncher", "ProduceEntryFlag"):
        assert nodes[key]["next"] == []


def test_launch_proof_rejects_resume_failure_skipped_steps_and_refills():
    path = [
        "ProduceStart",
        "ProduceMainPage",
        "ProduceChooseScenario",
        "ProduceChooseDifficulty",
        "ProduceChooseIdolNext",
        "ProduceChooseSupport",
        "ProduceChooseSupportNext",
        "ProduceChooseMemoryNext",
        "ProduceUseItem",
        "ProduceLauncher",
    ]

    def check(names, success=True):
        return d.verify_launch(NS(entry=names[0], status=NS(succeeded=success), nodes=[NS(name=n, completed=True) for n in names]))

    assert check(path)
    assert not check(path, False) and not check(path[:-1]) and not check(path[1:])
    assert not check(path[:3] + path[4:])
    for invalid in ("ProduceContinue", "ProduceEntry", "ProduceChooseContinue", "ProduceLackAP", "ProduceLackAPRestore"):
        assert not check(path[:-1] + [invalid] + path[-1:])


def test_owned_list_needs_every_boundary_and_slot_for_a_negative():
    idol = "みちなるシグナル"
    assert {idol, items.TARGET, items.PATCH} <= items.known_titles()
    top = ItemPage((idol, items.PATCH), True, False, True)
    bottom = ItemPage((items.PATCH, "迷子のゆくえ", "天川ラーメン巡り"), False, True, True)
    assert items.classify([top, bottom]) is ItemState.MISSING
    assert items.classify([replace(top, bottom=True)]) is ItemState.MISSING
    assert items.classify([replace(bottom, titles=(items.TARGET,), complete=False)]) is ItemState.FOUND
    for pages in (
        [],
        [None],
        [top],
        [bottom],
        [bottom, top],
        [top, top, bottom],
        [replace(top, complete=False), bottom],
        [replace(top, titles=(idol,)), bottom],
        [replace(top, titles=(items.PATCH, items.PATCH)), bottom],
        [replace(top, titles=("蓝色饮料", items.PATCH)), bottom],
        [replace(top, titles=(items.PATCH,), bottom=True)],
    ):
        assert items.classify(pages) is ItemState.UNKNOWN


@pytest.mark.parametrize(
    "label,score,hit",
    [
        ("Pアイテム「ふわふわでもこもこ」を獲得しました！", 0.99, True),
        ("ふわふわでもこもこを獲得", 0.99, True),
        ("ふわふわでもこもこを獲得", 0.89, False),
        ("ふわふわでワクワクを獲得", 0.99, False),
        ("ふわふわでもこもこ", 0.99, False),
        ("ふわふわでもこもこを獲得する", 0.99, False),
        ("Pドリンクを獲得しました", 0.99, False),
    ],
)
def test_receipt_cannot_be_a_tooltip_support_name_or_blue_drink(label, score, hit):
    with patch.object(items, "_ocr", return_value=[line(label, score=score)]):
        assert items.acquired(None, IMG) is hit


def test_sr_acquisition_panel_requires_exact_effect_below_the_centered_title():
    frame = IMG.copy()
    frame[842:912, 81:639] = (78, 182, 254)
    frame[906:985, 90:630] = 255
    title = line(items.TARGET, x=270, y=852, w=220)
    first = line("ダンスＳＰレッスン終了時、", x=90, y=915)
    second = line("ランダムなPドリンクを２つ獲得", x=131, y=951)
    for name, trigger, amount, expected in [
        (title, [first], [second], True),
        (title, [first], [line("ランダムなPドリンクを1つ獲得")], False),
        (title, [first], [second, line("獲得条件")], False),
        (title, [], [second], False),
        (title, [line("ダンスレッスン終了時、")], [second], False),
        (title, [first], [line(second.text, score=0.89)], False),
        (line(items.TARGET, x=44, y=855), [first], [second], False),
        (line("ふわふわでワクワク", x=238, y=858, w=244), [first], [second], False),
    ]:

        def read(ctx, image, region, query):
            return {843: [name], 910: trigger, 942: amount}.get(region[1], [])

        with patch.object(items, "_ocr", side_effect=read):
            assert items.acquired(None, frame) is expected
    original = frame.copy()
    wrong = line("ふわぶわでもこもこ", x=268, y=845, score=0.88)
    with patch.object(items, "_ocr", side_effect=[[wrong], [title], [first], [second]]):
        assert items.acquired(None, frame)
    np.testing.assert_array_equal(frame, original)
    with patch.object(items, "_ocr", return_value=[title, first, second]):
        assert not items.acquired(None, IMG)


@pytest.mark.parametrize("selected", [SUPPLY, BLUE])
@pytest.mark.parametrize("stable", [True, False])
def test_pending_preview_confirms_once_only_in_the_prior_column(opening, selected, stable):
    opening.selection = selected
    following = BLUE if selected.day == 1 else CLASS
    opening.frame = Mock(side_effect=["raised", "raised" if stable else "next", "next", "next"])
    opening.click = Mock()
    with (
        patch.object(d, "selected_opening", side_effect=lambda c, im, *args: im == "raised") as confirm,
        patch.object(d, "schedule_screen", side_effect=lambda c, im: following if im == "next" else None),
    ):
        assert opening.reach(following.day) is following
    attr = "Da" if selected.sp else None
    assert confirm.call_args_list[0] == call(opening.context, "raised", selected.day, selected.box, attr)
    assert opening.click.call_args_list == ([call(selected.box)] if stable else [])
    assert opening.selection is None


@pytest.mark.parametrize(
    "icon,cost,score,want",
    [
        (True, "-8", 0.97, True),
        (False, "−6", 0.97, False),
        (False, "-8", 0.97, None),
        (True, "-6", 0.98, None),
        (False, "", 0.97, None),
        (False, "-6", 0.78, None),
    ],
)
def test_sp_requires_its_own_cost_and_local_icon(icon, cost, score, want):
    with (
        patch.object(d.ProduceChooseNIAEventAuto, "_get_sp_course", return_value=icon),
        patch.object(d.hif, "hif_course_sp_roi", return_value=[200, 900, 150, 100]),
        patch.object(d.hif, "_ocr", return_value=[line(cost, score=score)]),
    ):
        assert d.lesson_sp(None, IMG, [], BLUE.box) is want


def test_dance_only_requires_both_hud_numbers_in_order():
    current = line("３９１", 330, 678, 87, 39)
    cap = line("/3000", 322, 717, 81, 27)
    with patch.object(d.hif, "_ocr") as ocr:
        for rows in ([cap, current], [line("3000", 335, 718), current]):
            ocr.return_value = rows
            assert d.dance_score(None, IMG) == 391
        for rows in ([current], [cap], [current, current, cap], [line("+60", 330, 678), cap], [current, line("9999", 335, 718)]):
            ocr.return_value = rows
            assert d.dance_score(None, IMG) is None


def test_weak_slash_needs_an_independent_exact_read_of_the_same_cap():
    current = line("456", 325, 678, 94, 41)
    cap = line("/3000", 326, 715, 78, 30, 0.92)
    digits = line("3000", 339, 716, 63, 28)
    with patch.object(d.hif, "_ocr") as ocr:
        ocr.side_effect = [[current, cap], [digits]]
        assert d.dance_score(None, IMG) == 456
        assert ocr.call_args.args[2] == [339, 712, 85, 35]
        for retry in ([], [digits, digits], [line("2000")], [line("3000", score=0.95)], [line("/3000")]):
            ocr.side_effect = [[current, cap], retry]
            assert d.dance_score(None, IMG) is None
        for rows in ([current, cap, cap], [current], [cap], [current, line("/3000", 326, 715, score=0.4)]):
            ocr.side_effect = [rows]
            assert d.dance_score(None, IMG) is None


@pytest.mark.parametrize(
    "first,after,action",
    [
        (NORMAL, None, "retire"),
        (BLUE, None, "early"),
        (BLUE, None, "receipt"),
        (BLUE, ItemState.FOUND, "late"),
        (BLUE, ItemState.MISSING, "miss"),
        (BLUE, ItemState.UNKNOWN, "stop"),
    ],
)
def test_flow_always_supplies_then_waits_for_sp_entry_events(opening, first, after, action):
    observed = []

    def reach(day):
        observed.append(day)
        if day == 3 and action == "receipt":
            opening.obtained = True
            return None
        return {1: SUPPLY, 2: first, 3: CLASS}[day]

    opening.prepare = Mock()
    opening.reach = reach
    opening.check_screen = Mock()
    opening.retire = Mock()
    opening.click = Mock()
    opening.inventory = Mock(side_effect=[ItemState.FOUND if action == "early" else ItemState.MISSING, after])
    if action in ("stop", "late"):
        with pytest.raises(d.OpeningStop):
            opening.play()
    else:
        assert opening.play() is (action in ("early", "receipt"))
    assert observed == ([1, 2] if action in ("retire", "early") else [1, 2, 3])
    assert opening.click.call_args_list == [call(SUPPLY.box)] + ([call(BLUE.box)] if 3 in observed else [])
    if action == "retire":
        opening.inventory.assert_not_called()
        opening.retire.assert_called_once_with(NORMAL, "normal")
    elif action == "miss":
        opening.retire.assert_called_once_with(CLASS, ItemState.MISSING)
    else:
        opening.retire.assert_not_called()


@pytest.mark.parametrize("partner", [215, 505])
def test_star_dance_and_second_stat_are_a_preview_never_a_gain(partner):
    star, dance, second = [line(value, x=center - 43, y=526) for value, center in (("＋30", 70), ("+60", 360), ("+20", partner))]

    def hit(*rows):
        with patch.object(preview, "_ocr", return_value=list(rows)), patch.object(d.hif, "_ocr", return_value=list(rows)):
            assert not d.gain_overlay(None, IMG)
            return preview._projected_gain(None, IMG, "Da")

    assert hit(star, dance, second)
    assert not hit(dance)
    assert not hit(star, dance)
    assert not hit(star, second, line("+20", x=317, y=526))
    assert not hit(star, second, line("+60", x=317, y=568))
    assert not hit(star, second, line("+60", x=317, y=526, score=0.85))
    assert not hit(star, second, line("60", x=317, y=526))


@pytest.mark.parametrize(
    "values, normal, special",
    [
        ((20, 50, 10), True, False),
        ((30, 60, 20), False, True),
        ((30, 60, 10), False, False),
        ((30, 20, 60), False, False),
        ((30, 160, 20), False, False),
    ],
)
def test_regular_route_can_confirm_an_intended_normal_projection_but_reroll_cannot(values, normal, special):
    rows = [line(f"+{n}", x=x - 43, y=526) for n, x in zip(values, [70, 360, 505])]
    with patch.object(preview, "_ocr", return_value=rows):
        assert preview._projected_gain(None, IMG, "Da", False) is normal
        assert preview._projected_gain(None, IMG, "Da") is special
        assert preview._projected_gain(None, IMG, "Da", None) is (normal or special)


def test_only_a_complete_result_can_advance_but_primary_alone_blocks_late_success():
    frame = IMG.copy()
    frame[968:1110, 90:630] = 255
    da = line("Da.が90上昇した！", x=254, y=995, w=224)
    vi = line("Vi.が27上昇した！", x=254, y=1040, w=224)
    with patch.object(d, "_dance_header", return_value=True), patch.object(d.hif, "_ocr", return_value=[da, vi]) as ocr:
        assert d.gain_overlay(None, frame)
        assert d.advance(None, frame, 3) == ("dance_result", tuple(da.box))
        for rows in ([da], [da, da], [da, line("Vo.が15上昇した!", x=254, y=1030, w=224)], [vi, da, vi]):
            ocr.return_value = rows
            assert d.gain_overlay(None, frame)
            assert d.result_box(None, frame) is None
        for rows in ([vi], [line("Da.が20上昇した！", x=254, y=995, w=224), vi], [line("Da.が90上昇した！", score=0.6)]):
            ocr.return_value = rows
            assert not d.gain_overlay(None, frame)
    with patch.object(d.hif, "_ocr", return_value=[da, vi]):
        assert not d.gain_overlay(None, frame)


def test_full_width_gauge_closes_receipts_before_the_bonus_but_cannot_authorize_a_click():
    score = line("457", x=327, y=798, w=101, h=53)
    growth = line("50.3%", x=329, y=873, w=79, h=41, score=0.92)
    with patch.object(d.hif, "_ocr", return_value=[score, growth]) as ocr:
        assert not d.gain_overlay(None, IMG, 397)
        with patch.object(d, "_dance_header", return_value=True):
            assert d.gain_overlay(None, IMG, 397)
            assert not d.gain_overlay(None, IMG, 398)
            assert not d.gain_overlay(None, IMG)
            assert not d.result_box(None, IMG)
            for rows in ([score], [growth], [score, score, growth], [score, line("50.3%", y=778)]):
                ocr.return_value = rows
                assert not d.gain_overlay(None, IMG, 397)


def test_result_ocr_can_exclude_a_misread_icon_but_cannot_join_inconsistent_lines():
    frame = IMG.copy()
    frame[968:1110, 90:630] = 255
    shoe = line("自Da.が92上昇した!", x=220, y=1029, w=274)
    da = line("Da.が92上昇した!", x=244, y=1029, w=259)
    vi = line("Vi.が32上昇した!", x=228, y=1074, w=271)
    with patch.object(d, "_dance_header", return_value=True), patch.object(d.hif, "_ocr") as ocr:
        ocr.side_effect = [[shoe, vi], [da, vi]]
        assert d.result_box(None, frame) == tuple(da.box)
        ocr.side_effect = [[da], [vi]]
        assert d.result_box(None, frame) is None
        ocr.side_effect = [[da], [line("Da.が62上昇した!", x=248, y=1029, w=255), vi]]
        assert d.result_box(None, frame) is None


@pytest.mark.parametrize("day", [1, 2])
def test_selected_opening_rechecks_day_and_column(day):
    frame = IMG.copy()
    frame[800:880, 158:544] = 255
    frame[940:1030, 302:418] = (44, 141, 255) if day == 1 else (255, 163, 64)
    chosen, attr = (SUPPLY, None) if day == 1 else (BLUE, "Da")
    with patch.object(preview, "_ocr", return_value=[line(f"{7 - day}日")]) as ocr, patch.object(preview, "_projected_gain", return_value=True):
        assert preview.selected_opening(None, frame, day, chosen.box, attr)
        assert not preview.selected_opening(None, frame, day, (121, 953, 150, 160), attr)
        assert not preview.selected_opening(None, frame, day, chosen.box, "Vi")
        ocr.return_value = [line("4日")]
        assert not preview.selected_opening(None, frame, day, chosen.box, attr)
        ocr.return_value = [line(f"{7 - day}日")]
        frame[800:880] = 0
        assert not preview.selected_opening(None, frame, day, chosen.box, attr)


@pytest.mark.parametrize("name", ["佑芽", "花海佑芽", "広", "ビジュアルトレーナー"])
def test_event_needs_one_exact_speaker_a_line_and_the_current_exam(name):
    speaker = line(name, 65, 937, 96, 27)
    text = line("よろしくお願いします！", 74, 1014, 341, 29)
    with patch.object(d, "read_progress", return_value=NS(exam=1, day=2)) as progress, patch.object(d.hif, "_ocr") as ocr:
        ocr.side_effect = [[speaker], [text]]
        assert d.event_dialogue(None, IMG, 3) == (f"dialogue_{name}", tuple(text.box))
        for speakers, body in (
            ([], [text]),
            ([speaker, speaker], [text]),
            ([line("村手毬", 65, 937)], [text]),
            ([line("佑芽", 65, 937, score=0.72)], [text]),
            ([line("佑芽", 225, 937)], [text]),
            ([speaker], [text, text]),
            ([speaker], [line("リタイア", 74, 1014)]),
            ([speaker], [line("確認する", 210, 1014)]),
            ([speaker], [line("確認する", 74, 1080)]),
        ):
            ocr.side_effect = [speakers, body]
            assert d.event_dialogue(None, IMG, 3) is None
        for current in (None, NS(exam=1, day=1), NS(exam=2, day=2)):
            ocr.side_effect = [[speaker], [text]]
            progress.return_value = current
            assert d.event_dialogue(None, IMG, 3) is None


@pytest.mark.parametrize("when", ["before", "during", "after"])
def test_late_receipt_does_not_authorize_success_or_quit(opening, when):
    opening.entered = BLUE
    opening.entry_stamp = (36, 36, 340)
    frames = (
        ("receipt", "receipt", "gain", "class", "class")
        if when == "before"
        else (("receipt", "gain", "class", "class") if when == "during" else ("gain", "receipt", "receipt", "class", "class"))
    )
    opening.frame = Mock(side_effect=frames)
    opening.transition = Mock(return_value=None)
    with (
        patch.object(d, "gain_overlay", side_effect=lambda c, im, before: im == "gain"),
        patch.object(d, "lesson_stamp", return_value=opening.entry_stamp),
        patch.object(d, "read_progress", return_value=NS(day=2, exam=1)),
        patch.object(d, "schedule_screen", side_effect=lambda c, im: CLASS if im == "class" else None),
        patch.object(items, "acquired", side_effect=lambda c, im: im == "receipt"),
    ):
        assert opening.reach(3) == (None if when == "before" else CLASS)
    assert opening.obtained is (when == "before")
    assert opening.gain_seen is (when != "before")
    opening.context.tasker.controller.post_click.assert_not_called()


def test_unreadable_dance_on_day_three_needs_another_stable_pair(opening):
    opening.entered = BLUE
    unknown = replace(CLASS, dance=None)
    with (
        patch.object(d, "gain_overlay", return_value=False),
        patch.object(d, "schedule_screen", side_effect=[unknown, unknown, CLASS, CLASS]) as screen,
        patch.object(items, "acquired") as receipt,
    ):
        assert opening.reach(3) == CLASS
    assert screen.call_count == 4
    receipt.assert_not_called()
    opening.context.tasker.controller.post_click.assert_not_called()


def test_flash_captures_both_frames_before_ocr_without_assuming_success(opening):
    opening.entered = BLUE
    opening.entry_stamp = (36, 36, 340)
    seen = []
    opening.frame = Mock(side_effect=lambda: seen.append("capture") or IMG)
    with (
        patch.object(items, "event_panel", return_value=True),
        patch.object(d, "lesson_stamp", return_value=opening.entry_stamp),
        patch.object(items, "acquired", side_effect=lambda *args: seen.append("ocr") or True),
        patch.object(d, "gain_overlay", return_value=False),
        patch.object(d, "schedule_screen", return_value=None),
        patch.object(d, "read_progress", return_value=NS(exam=1, day=2)),
    ):
        assert opening.reach(3) is None and opening.obtained
    assert seen == ["capture", "capture", "ocr", "ocr"]
    opening.context.tasker.controller.post_click.assert_not_called()


@pytest.mark.parametrize("other", [None, (28, 36, 340), (36, 36, 370), (36, 39, 340)])
def test_post_lesson_day_two_event_cannot_backdate_a_hit(opening, other):
    opening.entered = BLUE
    opening.entry_stamp = (36, 36, 340)
    with (
        patch.object(d, "gain_overlay", return_value=False),
        patch.object(d, "schedule_screen", return_value=None),
        patch.object(d, "read_progress", return_value=NS(day=2, exam=1)),
        patch.object(d, "lesson_stamp", side_effect=[opening.entry_stamp, other]),
        patch.object(items, "acquired", return_value=True),
        pytest.raises(d.UndatedReceipt, match="体力或 P 点"),
    ):
        opening.reach(3)
    assert not opening.obtained
    opening.context.tasker.controller.post_click.assert_not_called()


@pytest.mark.parametrize("other", [None, NS(exam=1, day=3), NS(exam=1, day=4), NS(exam=2, day=2)])
def test_skipped_result_cannot_backdate_a_new_event(opening, other):
    opening.entered = BLUE
    with (
        patch.object(d, "gain_overlay", return_value=False),
        patch.object(d, "schedule_screen", return_value=None),
        patch.object(d, "read_progress", side_effect=[NS(day=2, exam=1), other]),
        patch.object(items, "acquired", return_value=True),
        pytest.raises(d.OpeningStop, match="保留本局"),
    ):
        opening.reach(3)
    assert not opening.obtained
    opening.context.tasker.controller.post_click.assert_not_called()


@pytest.mark.parametrize(
    "launched,supplied,entered,screen,reason",
    [
        (False, True, None, NORMAL, "normal"),
        (True, False, None, NORMAL, "normal"),
        (True, True, BLUE, NORMAL, "normal"),
        (True, True, None, BLUE, "normal"),
        (True, True, None, replace(NORMAL, sp=None), "normal"),
        (True, True, None, SUPPLY, "normal"),
        (True, True, None, CLASS, ItemState.MISSING),
        (True, True, NORMAL, CLASS, ItemState.MISSING),
        (True, True, BLUE, CLASS, ItemState.UNKNOWN),
        (True, True, BLUE, CLASS, ItemState.FOUND),
        (True, True, BLUE, replace(CLASS, dance=450), ItemState.MISSING),
        (True, True, BLUE, replace(CLASS, dance=None), ItemState.MISSING),
        (True, True, BLUE, BLUE, ItemState.MISSING),
    ],
)
def test_retirement_requires_both_a_fresh_run_and_a_proven_miss(opening, launched, supplied, entered, screen, reason):
    opening.launched, opening.supplied, opening.entered = launched, supplied, entered
    with pytest.raises(d.OpeningStop):
        opening.retire(screen, reason)
    opening.context.tasker.controller.post_click.assert_not_called()


def test_final_confirmation_requires_all_five_distinct_rows_and_enabled_orange():
    rows = [
        line("プロデュースリタイア確認", 60, 793),
        line("※進行中のプロデュースデータは削除されます".lstrip("※"), 68, 920),
        line("消費したAPは返却されません", 68, 954),
        line("キャンセル", 175, 1145),
        line("リタイアする", 436, 1143),
    ]
    with patch.object(d.hif, "_ocr") as ocr, patch.object(d, "_orange", return_value=True) as orange:
        ocr.return_value = rows
        assert d.retire_confirm(None, IMG) == (436, 1143, 86, 24)
        for i in range(len(rows)):
            ocr.return_value = rows[:i] + rows[i + 1 :]
            assert not d.retire_confirm(None, IMG)
        ocr.return_value = rows + rows[-1:]
        assert not d.retire_confirm(None, IMG)
        ocr.return_value = rows
        orange.return_value = False
        assert not d.retire_confirm(None, IMG)


@pytest.mark.parametrize("changed", [True, False])
def test_changed_or_cancelled_confirm_never_submits(opening, changed):
    opening.launched = opening.supplied = True
    opening.check_screen = Mock(return_value=IMG)
    opening.stable = Mock(side_effect=[(419, 1091, 88, 26), (436, 1142, 171, 34)])

    def final(*_):
        if changed:
            return (175, 1142, 171, 34)
        opening.context.tasker.stopping = True
        return (436, 1142, 171, 34)

    with patch.object(d, "menu_icon", return_value=(633, 1191, 42, 42)), patch.object(d, "retire_confirm", side_effect=final):
        with pytest.raises(d.OpeningStop):
            opening.retire(NORMAL, "normal")
    assert opening.context.tasker.controller.post_click.call_args_list == [call(654, 1212), call(463, 1104)]


@pytest.mark.parametrize(
    "limit,results,expected,attempts",
    [
        ("2", [False, False, True], False, 2),
        ("3", [False, True, False], True, 2),
        ("99", [d.OpeningStop("未识别"), True], False, 1),
        ("01", [], False, 0),
        ("100", [], False, 0),
        ("0", [], False, 0),
        ("-1", [], False, 0),
        ("", [], False, 0),
    ],
)
def test_each_retry_requires_a_new_verified_run_and_stops_at_the_cap(opening, limit, results, expected, attempts):
    ctx = opening.context
    with patch.object(d.Opening, "play", side_effect=results) as run:
        assert d.ProduceDrinkOpening().run(ctx, NS(custom_action_param={"attempts": limit})) is expected
    assert run.call_count == ctx.clone.call_count == attempts
