"""Decisions are paired with real-frame checks in Lab's hif-opening command."""

from types import SimpleNamespace as NS
from itertools import permutations
from unittest.mock import Mock, patch

import numpy as np
import pytest
from custom import hif_exam as e
from custom import hif_review as review
from custom import hif_selection_route as route
from custom.hif_deck import Card, Plan, Needs, Target
from custom.produce.options import ProduceHIFChooseCourseAuto

ZERO = (0, 0, 0)
NORMAL = tuple(map(e.Choice, e.COLORS))
MIXED = (e.Choice("Vo", True, "Da"), e.Choice("Da", False, "Vo"), e.Choice("Vi", False, "Vo"))


def test_video_tables_follow_rank_not_current_stats():
    assert e.Board().line(0) == (297, 222, 173)
    assert e.Board(kind="peak").line(1) == (614, 410, 342)
    assert e.Board(("Da", "Vi", "Vo"), "peak").line(2) == (576, 1036, 691)
    assert e.Board(("Vi", "Vo", "Da"), "either").line(0) == (222, 174, 312)
    assert e.idol_type("篠澤広") == "balanced"
    assert e.idol_type("月村手毬") == e.idol_type("藤田琴音") == "peak"
    assert e.idol_type("unknown") == "either"
    assert e.Board().training_color((500, 522, 397)) == "Vo"
    assert e.Board().training_color((300, 522, 397)) == "Da"
    assert e.Board(training="Vi").training_color((300, 552, 397)) == "Vi"
    with pytest.raises(ValueError):
        e.Board(("Da", "Da", "Vo"))
    with pytest.raises(ValueError):
        e.Choice("Da", True, "Da")


@pytest.mark.parametrize("i,cap", list(enumerate((40, 110, 110))))
def test_exam_reward_breakpoints(i, cap):
    assert e.exam_stars(i, 0) == 0
    assert e.exam_stars(i, e.FULL_STARS[i] - 1) == cap - 1
    assert e.exam_stars(i, e.FULL_STARS[i]) == cap
    assert e.exam_stars(i, 10_000_000) == cap
    low, mid = ((3000, 7000), (30000, 70000), (100000, 200000))[i]
    assert [e.exam_stars(i, n) for n in (low, low + 1, mid, mid + 1)] == ([20, 21, 32, 33] if i == 0 else [55, 56, 88, 89])


def test_reward_distribution_from_video_including_fractional_carry():
    assert e.exam_gains(1, (118914, 4605, 16626), ZERO) == (250, 86, 104)
    assert e.exam_gains(1, (118914, 4605, 16626), (500, 500, 500)) == (375, 129, 156)
    assert sum(e.exam_gains(2, (107167, 0, 0), ZERO, 300)) == 300
    with pytest.raises(ValueError):
        e.exam_gains(0, (1, 0, 0), ZERO)
    assert e.exam_stars(0, 14000) == 39
    assert e.exam_stars(2, 390000) == 109


def test_conservative_lesson_and_class_gains():
    assert e.gains(2, e.Choice("Da", True, "Vi"), (549, 546, 230)) == (0, 92, 24)
    assert e.gains(6, e.Choice("Da"), (549, 546, 230)) == (0, 120, 0)
    assert e.gains(17, e.Choice("Vi"), (549, 546, 230)) == (0, 0, 150)
    assert e.gains(18, e.Choice("Vo", True), ZERO) == (120, 0, 0)
    assert e.add((2980, 100, 100), (120, 0, 0), 3000) == (3000, 100, 100)
    assert [e.lesson_stars(day, True) for day in e.COURSES] == [30, 10, 30, 10, 30, 10]


def test_keep_sp_if_a_class_can_fill_the_gap_but_repair_it_on_last_day():
    board = e.Board()
    early = e.decide(board, 2, (300, 270, 53), ZERO, 3000, MIXED)
    assert early.choice == MIXED[0] and not any(e.gaps(early.forecast, early.line))
    late = e.decide(board, 18, (1000, 750, 475), ZERO, 3000, MIXED)
    assert late.choice.color == "Vi" and late.forecast[2] == 575 and late.missing == (0, 0, 100)
    assert e.decide(e.Board(sp_first=True), 18, (1000, 750, 475), ZERO, 3000, MIXED).choice.sp
    assert e.decide(board, 18, (1000, 750, 474), ZERO, 3000, MIXED).choice.color == "Vi"
    assert e.decide(board, 6, (296, 260, 175), ZERO, 3000, NORMAL).choice.color == "Vo"
    assert e.decide(board, 6, (330, 260, 172), ZERO, 3000, NORMAL).choice.color == "Vi"


def test_secondary_can_rescue_sp_without_sacrificing_a_circle():
    choices = (e.Choice("Vo", True, "Vi"), *MIXED[1:])
    board = e.Board()
    assert e.decide(board, 18, (1000, 750, 505), ZERO, 3000, choices).choice.sp
    assert not e.decide(board, 18, (1000, 750, 504), ZERO, 3000, choices).choice.sp
    assert not e.decide(board, 18, (3000, 750, 605), ZERO, 3000, choices).choice.sp
    assert e.decide(board, 18, (1000, 750, 605), ZERO, 3000, choices, 5) is None
    assert not e.decide(e.Board(sp_first=True), 9, (600, 450, 360), ZERO, 3000, choices, 17, 11).choice.sp


def test_conditional_recovery_is_not_part_of_guaranteed_forecast():
    # After class 10, exactly one combination of Vo course characteristics
    # (SP, secondary Da) covers 81/60/0. The other two colors are free.
    assert e._ways_to_recover(10, ZERO, (81, 60, 0), ZERO) == 16
    assert e._ways_to_recover(10, ZERO, (110, 0, 0), ZERO) == 0
    assert e._ways_to_recover(17, ZERO, (110, 0, 0), ZERO) == 32
    assert e._ways_to_recover(9, ZERO, (110, 110, 0), ZERO) == 0
    assert e._ways_to_recover(9, ZERO, (110, 0, 0), ZERO) == 64
    assert e._ways_to_recover(18, ZERO, (1, 0, 0), ZERO) == 0
    assert all(sum(delta) == 80 for delta in e._suffixes(10, ZERO))
    result = e.decide(e.Board(), 10, (505, 376, 191), ZERO, 3000, NORMAL)
    assert result.choice.color == "Vi" and any(e.gaps(result.forecast, result.line))


def test_manual_focus_can_break_a_safe_sp_tie_but_not_override_a_line():
    stats, rates = (242, 391, 275), (549, 546, 230)
    offers = (e.Choice("Vo", False, "Da"), e.Choice("Da", True, "Vi"), e.Choice("Vi", True, "Vo"))
    assert e.decide(e.Board(), 2, stats, rates, 3000, offers).choice.color == "Vi"
    assert e.decide(e.Board(training="Da"), 2, stats, rates, 3000, offers).choice.color == "Da"
    assert e.decide(e.Board(training="Da"), 18, (990, 755, 475), ZERO, 3000, offers).choice.color == "Vi"


@pytest.mark.parametrize("order", list(permutations(e.COLORS)))
@pytest.mark.parametrize("kind", ("balanced", "peak", "either"))
def test_each_line_rescues_each_color_for_every_idol_order(kind, order):
    board = e.Board(order, kind)
    for day, stage in ((6, 0), (11, 1), (18, 2)):
        for i, color in enumerate(e.COLORS):
            stats = list(board.line(stage))
            stats[i] -= 1
            assert e.decide(board, day, tuple(stats), ZERO, 3000, NORMAL).choice.color == color


def test_route_tradeoffs_do_not_assume_unseen_goals_or_an_empty_badge():
    plan = Plan("score", "集中", white={"テレビ出演"})
    assert plan.missing_goals({}) == (0, 0)
    assert plan.missing_goals({"存在感": 1, "テレビ出演": 0}) == (0, 1)
    assert plan.missing_goals({"存在感": 0, "テレビ出演": 1}) == (1, 0)
    assert plan.activity(5, 30) == "outing" and plan.prefer_sleep(5, Needs(stars=80))
    assert plan.activity(8, 21, needs=Needs(related=1)) == "outing"
    assert plan.activity(8, 21, needs=Needs(general=1)) == "supply"
    assert plan.activity(8, 20, needs=Needs(general=1)) == "outing"
    assert plan.activity(8, 30, needs=Needs(patch=15)) == "outing"
    assert plan.activity(14, 30, needs=Needs(patch=6, pending=1)) == "outing"
    assert plan.activity(14, 30, needs=Needs(patch=4, pending=1)) == "supply"
    assert plan.activity(16, 30, needs=Needs(patch=2, pending=1)) == "shop"
    assert plan.activity(16, 30, needs=Needs(patch=3, pending=1)) == "supply"
    assert plan.activity(16, 30, needs=Needs(patch=4, pending=1)) == "outing"
    assert plan.activity(16, 12, needs=Needs(patch=2, pending=1)) == "outing"
    assert Plan("main", "集中").activity(16, 30, needs=Needs()) == "supply"
    assert Plan("side", "集中").activity(5, 30, needs=Needs(at_risk=True)) == "outing"
    assert not plan.ready_for_guidance(12, 1) and plan.ready_for_guidance(12, 2)
    assert not plan.ready_for_guidance(19, 0) and plan.ready_for_guidance(19, 1)
    assert plan.trouble_class(10, 10) and not plan.trouble_class(10, 11)
    with pytest.raises(ValueError):
        Needs(pending=7)


def test_bonus_is_not_permission_to_displace_a_core_or_a_requested_version():
    plan = Plan("score", "集中")
    rainbow = Card("テレビ出演", True)
    assert plan.choose([Card("テレビ出演"), rainbow], day=1).index == 1
    assert plan.choose([Card("存在感"), rainbow], day=1).index == 0
    assert plan.rate(rainbow, day=1).keep and not plan.rate(rainbow, day=14).keep
    assert plan.discard(Card("ステップの基本", True), exchange=True) > plan.discard(Card("ステップの基本", False), exchange=True)
    assert Plan("main", "集中", (Target("テレビ出演", "base"),)).discard(rainbow, exchange=True) is None
    assert plan.reserve_refresh(6) == 1 and plan.reserve_refresh(10) == 0


def test_side_saves_for_later_deletions_only_when_stamina_permits():
    plan = Plan("side", "集中")
    assert plan.activity(8, 17, needs=Needs(related=2, points=329)) == "supply"
    assert plan.activity(8, 17, needs=Needs(related=2, points=330)) == "outing"
    assert plan.activity(8, 15, needs=Needs(related=2, points=200)) == "outing"
    assert plan.activity(14, 23, needs=Needs(patch=14, stars=400, points=264)) == "supply"
    assert plan.activity(14, 23, needs=Needs(patch=14, stars=400, points=265)) == "outing"
    assert plan.activity(16, 16, needs=Needs(patch=14, stars=480, points=295)) == "shop"
    assert plan.activity(16, 16, needs=Needs(patch=14, stars=480, points=294)) == "outing"
    assert plan.activity(16, 16, needs=Needs(patch=14, stars=520, points=294)) == "shop"
    from custom.produce.shop import ProduceShoppingAuto

    assert not ProduceShoppingAuto._allow_shop_delete(ctx_with_route(shop_delete=False))
    assert ProduceShoppingAuto._allow_shop_delete(ctx_with_route())
    assert ProduceShoppingAuto._allow_shop_delete(ctx_with_route(mode="classic", shop_delete=False))


def test_star_mode_trades_only_unreserved_acquisitions_and_rechecks_just_before_the_exam():
    lean = Plan("side", "集中")
    stars = Plan("side", "集中", star_first=True)
    low = Needs(stars=85, patch=18, points=200)
    assert lean.activity(5, 27, needs=low) == "shop"
    assert stars.activity(5, 27, needs=low) == "outing" and stars.prefer_sleep(5, low)
    assert stars.activity(5, 27, needs=Needs(stars=140, patch=12)) == "shop"
    assert stars.activity(8, 17, needs=Needs(stars=200, patch=15, points=250)) == "outing"
    assert stars.activity(8, 17, needs=Needs(stars=260, patch=15, points=250)) == "supply"
    assert stars.activity(14, 21, needs=Needs(stars=400, patch=11, points=200)) == "outing"
    assert stars.activity(16, 21, needs=Needs(stars=530, patch=8, points=300)) == "supply"
    assert stars.activity(16, 21, needs=Needs(stars=535, patch=8, points=300)) == "shop"
    assert stars.trouble_class(10, 20, Needs(stars=294, patch=12))
    assert not stars.trouble_class(10, 20, Needs(stars=295, patch=12))
    assert stars.trouble_class(17, 20, Needs(stars=544, patch=4))
    assert not stars.trouble_class(17, 20, Needs(stars=545, patch=4))
    for needs in (Needs(), Needs(stars=85), Needs(patch=12), Needs(stars=85, patch=3, pending=2)):
        assert stars.activity(5, 27, needs=needs) == "shop"
        assert not stars.trouble_class(17, 20, needs)
    with pytest.raises(ValueError, match="优先补星"):
        Plan("score", "集中", star_first="true")


def test_class_bonus_uses_both_frames_and_respects_retained_badge_uses(monkeypatch):
    context = ctx_with_route(star_first=True, pending=2)
    plan = Plan("side", "集中", star_first=True)
    progress = route.Progress(3, 3, 17)
    monkeypatch.setattr(review, "read_patch", lambda *_: 4)
    for frames, expected in (((520, 520), True), ((520, None), False), ((520, 560), False), ((550, 550), False)):
        with patch.object(review, "read_stars", side_effect=frames):
            needs = review.activity_needs(context, plan, progress, (None, None), None)
        assert needs.to_use == 1
        assert plan.trouble_class(17, 20, needs) is expected


def ctx_with_route(**attrs):
    nodes = {
        "ProduceChooseDifficulty": {"expected": ["選抜"]},
        "ProduceChooseScenario": {"template": ["produce/produce_mainpage_hif.png"]},
        "ProduceHIFSelectionStrategy": {"attach": {"mode": "score", **attrs}},
        "ProduceChooseIdol": {"recognition": {"param": {"custom_recognition_param": {"idol_name": "篠澤広"}}}},
        "ProduceChooseNIAEventFlag": {"action": {"param": {"custom_action_param": {"first": "Vo", "second": "Da"}}}},
    }
    context = NS(get_node_data=nodes.get, override_pipeline=nodes.update, nodes=nodes)
    context.tasker = NS(stopping=False, controller=Mock())
    return context


def test_unverified_idol_type_is_conservative_and_overrides_do_not_reorder_stats():
    context = ctx_with_route()
    assert review.review_board(context, e.COLORS) == e.Board()
    order = ("Vi", "Vo", "Da")
    assert review.review_board(context, order) == e.Board(order, "either")
    context.nodes["ProduceChooseDifficulty"]["next"] = ["ProduceChooseIdolNext"]
    assert review.review_board(context, e.COLORS).kind == "either"
    context = ctx_with_route(review="peak", training="Vi", course_priority="sp")
    assert review.review_board(context, order) == e.Board(order, "peak", "Vi", True)


def test_side_can_wait_for_exactly_one_last_class_before_q1():
    board = e.Board(order=("Da", "Vo", "Vi"), kind="peak")
    assert not e.first_at_risk(board, (208, 192, 174))
    assert e.first_at_risk(board, (208, 191, 174))
    assert e.first_at_risk(board, (207, 311, 174))


def test_guidance_needs_distinct_eligible_upgrades_and_affordable_first_purchase(monkeypatch):
    from custom import owned_deck, customization, cultivation_hud

    context = ctx_with_route()
    plan = Plan("main", "集中", (Target("国民的アイドル"), Target("脚光"), Target("存在感", "base")))
    first, second, base = (target.name for target in plan.targets)
    configured = [
        {"key": k, "counts": [0, 1], "spec": {"options": [{"costs": [1]}, {"costs": [p]}]}} for k, p in ((first, 120), (second, 80), (base, 50))
    ]
    monkeypatch.setattr(customization, "targets", lambda _: configured)
    tiles = {"guidance": [125, 980, 150, 160], "shop": [370, 980, 150, 160]}
    monkeypatch.setattr(route, "read_activity_tiles", lambda *_: tiles)
    progress = route.Progress(2, 1, 12)
    monkeypatch.setattr(route, "read_progress", lambda *_: progress)
    monkeypatch.setattr(owned_deck.OwnedDeckReader, "resolve_unknowns", lambda self, frame, rows, wanted: rows)
    seen = [(first, True), (first, True), (second, False), (base, True)]
    points, restored = 120, True
    monkeypatch.setattr(cultivation_hud, "read_points", lambda *_: points)

    def inspect(reader, wanted, same):
        assert wanted == {first, second}
        assert same(None)
        reader.resolve_unknowns(None, [[{"name_key": key, "upgraded": plus} for key, plus in seen]], wanted)
        return NS(restored=restored)

    monkeypatch.setattr(owned_deck.OwnedDeckReader, "inspect", inspect)
    assert not route._ready_guidance(context, None, progress, plan)
    progress = route.Progress(3, 1, 19)
    assert route._ready_guidance(context, None, progress, plan)
    progress = route.Progress(2, 1, 12)
    seen.append((second, True))
    points = 79
    assert not route._ready_guidance(context, None, progress, plan)
    points = 80
    assert route._ready_guidance(context, None, progress, plan)
    restored = False
    with pytest.raises(route.RouteError, match="恢复"):
        route._ready_guidance(context, None, progress, plan)


def test_two_frames_and_handoff_to_the_attribute_page(monkeypatch):
    context = ctx_with_route()
    frame = np.zeros((1280, 720, 3), np.uint8)
    rows = [(c, [100 + 180 * i, 945, 150, 160]) for i, c in enumerate(e.COLORS)]
    context.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = frame
    monkeypatch.setattr(route, "current_plan", lambda _: Plan("score", "集中"))
    monkeypatch.setattr(route, "read_progress", lambda *a: route.Progress(3, 2, 18))
    monkeypatch.setattr(route, "read_hif_events", lambda *a: rows)
    monkeypatch.setattr(route.time, "sleep", lambda *a: None)
    monkeypatch.setattr(review, "stats", lambda *a: ((1000, 750, 500), 3000))
    monkeypatch.setattr(review, "read_rates", lambda *a: ZERO)
    monkeypatch.setattr(review, "read_health", lambda *a: (20, 42))
    monkeypatch.setattr(review, "read_stars", lambda *a: 410)
    marker = [{"attribute": c, "SP": c == "Vo"} for c in e.COLORS]
    with patch.object(ProduceHIFChooseCourseAuto, "course_options", side_effect=[marker, []]):
        assert not route.schedule(context, frame)
        context.tasker.controller.post_click.assert_not_called()
    with patch.object(ProduceHIFChooseCourseAuto, "course_options", return_value=marker):
        assert route.schedule(context, frame)
    assert route._state(context)["chosen_attribute"] == "Vi"
    context.tasker.controller.post_click.assert_called_once_with(535, 1025)
    handler = route.lesson_handler(None, None, "lesson")
    assert handler._lesson_attribute(context, frame, rows, "レッスン") == "Vi"
    assert route.lesson_handler(None, None, "class")._lesson_attribute(context, frame, rows, "授業") == "Vo"
    with patch.object(review, "stats", side_effect=[((1000, 750, 500), 3000), None]):
        assert review.plan_course(context, Plan("score", "集中"), 18, (frame, frame), (rows, rows)) is None
