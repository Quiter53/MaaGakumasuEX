"""HIF qualifier policy is shared by the client and the offline route simulator."""

import json
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest
from custom import hif_build as build
from custom import hif_selection_route as route
from custom.hif_deck import CARDS, PLANS, ROUTES, ENGINES, SUPPORT, NATIONAL, Card, Plan, Target, key
from custom.produce.shop import ProduceShoppingAuto as Shop


def cards(*values):
    return [Card(s.rstrip("＋+"), s.endswith(("＋", "+"))) for s in values]


def test_catalog_and_single_use_are_independent_of_deck_uniqueness():
    assert len(CARDS) == 456
    assert Card("幸せのおまじない").once and not Card("幸せのおまじない").facts.unique
    assert not Card("トレンドリーダー").once and Card("トレンドリーダー").facts.unique
    assert Card(" 輝け！＋ ").once and not Card("輝け!", True, repeatable=True).once
    assert Card("不明").once is None
    assert Card("ハッピー♪").facts.low_r and not Card("脚光").facts.low_r
    for pools in (ENGINES, SUPPORT):
        assert set(pools) == PLANS.keys()
        for career, names in pools.items():
            assert all(Card(n).facts.plan in (1, PLANS[career]) for n in names)


@pytest.mark.parametrize("mode", ROUTES)
def test_every_calendar_starts_with_supplies_and_obeys_exam_dates(mode):
    plan = Plan(mode, "好印象")
    for hp in (1, 12, 42):
        assert plan.activity(1, hp) == "supply"
        assert [n for n in range(1, 21) if plan.activity(n, hp) == "exam"] == [7, 13, 20]
        assert [n for n in range(1, 21) if plan.activity(n, hp) == "class"] == [3, 6, 10, 17]
    with pytest.raises(ValueError):
        plan.activity(8)
    with pytest.raises(ValueError):
        plan.activity(21)
    assert plan.activity(8, 2) == "outing"
    assert plan.activity(8, 21) == "supply"
    assert plan.activity(19, guidance=True) == "guidance"
    assert plan.activity(19, guidance=True, guided=True) == "shop"
    # Explicitly chosen profile files still cannot redirect day 1 to a shop.
    assert route._guidance_action(None, None, route.Progress(1, 6, 1), {"days": ["shop"]}, {}) == "supply"


def test_side_reserves_removal_points_and_uses_a_late_paid_class_only_when_safe():
    plan = Plan("side", "好印象")
    visits = [d for d in range(1, 21) if plan.activity(d, 42, guidance=False) == "shop"]
    assert visits == [5, 12, 16, 19]
    assert [plan.reserve(d) for d in visits] == [330, 265, 145, 0]
    assert plan.activity(12, guidance=True) == "shop"
    assert plan.activity(16, 7) == "outing"
    assert plan.activity(16, 8) == "shop"
    assert plan.trouble_class(3, 42) and plan.trouble_class(17, 12) and not plan.trouble_class(17, 13)
    assert Plan("ss", "全力").trouble_class(17, 42)
    assert not Plan("main", "全力").trouble_class(3, 42)


def test_side_preserves_donors_and_uses_reserved_rolls_only_for_a_forced_mismatch():
    plan = Plan("side", "集中", (Target("存在感", "upgraded"),))
    assert plan.trouble_class(6, 12) and not plan.trouble_class(6, 13)
    assert [plan.reserve_refresh(day) for day in (1, 10, 11, 17, 18)] == [2, 2, 1, 1, 0]
    assert plan.choose(cards("テレビ出演"), day=3, refresh=2).action == "take"
    assert plan.choose(cards("テレビ出演"), day=3, refresh=3).action == "refresh"
    assert plan.choose(cards("ハイタッチ"), day=14, refresh=4).action == "take"
    assert plan.choose(cards("存在感"), day=17, refresh=1, exchange=True).action == "refresh"
    assert Plan("side", "集中", (Target("存在感"),)).reserve_refresh(1) == 0
    for name in ("main", "ss"):
        assert Plan(name, "集中", (Target("存在感", "upgraded"),)).reserve_refresh(10) == 2
    assert Plan("score", "集中", (Target("存在感", "upgraded"),)).reserve_refresh(10) == 0


def test_score_prefers_once_but_keeps_the_scoring_loop():
    plan = Plan("score", "好印象")
    row = cards("ふれあい", "幸せのおまじない", "オトメゴコロ")
    assert plan.choose(row).index == 2
    assert plan.choose(row, {"オトメゴコロ": 1}).index == 1
    assert plan.choose(row[:2]).index == 1
    assert plan.discard(Card("オトメゴコロ")) is None
    assert plan.discard(Card("眠気"), exchange=True) is None
    assert plan.discard(Card("眠気")) is not None


def test_national_combo_requires_compatible_career_and_respects_off_black_and_custom_pair():
    plan = Plan("score", "集中", combo="脚光")
    for name, partner in [(NATIONAL, "脚光"), ("脚光", NATIONAL)]:
        chosen = plan.choose(cards("存在感", name, "テレビ出演"), {partner: 1}, refresh=1)
        assert chosen.index == 1 and chosen.action == "take" and "补齐" in chosen.reason
        assert plan.discard(Card(name)) is None
    assert Plan("score", "集中", combo="").combo == ""
    assert Plan("score", "好印象", combo="脚光").combo == ""
    assert Plan("score", "集中", combo="みんな大好き").combo == ""
    assert Plan("score", "集中", combo="脚光", black=["脚光"]).combo == ""
    assert Plan("score", "好调", combo="スポットライト").combo == "スポットライト"
    assert Plan("score", "集中", black=[NATIONAL]).choose(cards(NATIONAL, "ハイタッチ")).index == 1
    assert Plan("main", "集中", (Target("存在感"),)).choose(cards(NATIONAL, "存在感"), {"脚光": 1}).index == 1


@pytest.mark.parametrize("mode", ["ss", "main", "side"])
def test_memory_routes_keep_exact_versions_and_prefer_one_use_fillers(mode):
    plan = Plan(mode, "集中", (Target("存在感", "upgraded"), Target("静かな意志", "base")), white=["テレビ出演"])
    assert "テレビ出演" not in plan.requested
    assert plan.choose(cards("存在感", "静かな意志+", "存在感＋")).index == 2
    assert plan.choose(cards("静かな意志+", "存在感", "静かな意志")).index == 2
    assert plan.choose(cards("愛嬌", "ハイタッチ", "テレビ出演")).index == (2 if mode == "main" else 1)
    assert plan.choose(cards("愛嬌", "ハイタッチ")).index == 1
    assert not plan.matches(Card("静かな意志"))
    assert plan.discard(Card("存在感"), replacement=True, exchange=True) is None
    assert plan.strengthen(Card("存在感")) > plan.strengthen(Card("軽い足取り")) > plan.strengthen(Card("静かな意志"))
    assert plan.choose(cards("愛嬌"), optional=True).action == "skip"
    assert plan.choose(cards("愛嬌")).action == "take"


def test_last_supply_needs_a_source_for_day17_before_keeping_an_unusable_reroll():
    plan = Plan("ss", "全力", (Target("積み重ね", "upgraded"),))
    row = cards("カウントダウン", "羽ばたけ！", "はじけるパッション+")
    assert plan.choose(row, day=16, refresh=1).action == "take"
    assert plan.choose(row, day=16, refresh=1, needs_source=True).action == "refresh"
    assert plan.choose(row, day=16, refresh=1, needs_source=True, exchange=True).action == "take"
    assert plan.choose(row, day=14, refresh=1, needs_source=True).action == "take"
    assert plan.choose(cards("涙の思い出"), day=16, refresh=1, needs_source=True).action == "take"
    assert plan.choose(cards("積み重ね+"), day=16, refresh=1, needs_source=True).action == "take"


def test_only_eligible_controls_are_considered():
    plan = Plan("score", "好印象", black=["ふれあい", "やる気は満点"])
    blocked = cards("ふれあい", "やる気は満点")
    assert plan.choose([]).action == "wait"
    assert plan.choose(blocked, refresh=2, remove=1).action == "remove"
    assert plan.choose(blocked, refresh=2, remove=1, exchange=True).action == "refresh"
    assert plan.choose(blocked, refresh=1, attempts=1).action == "take"
    assert plan.choose(blocked, optional=True).action == "skip"
    assert plan.choose(blocked, refresh=1, attempts=1, day=16).action == "refresh"
    assert plan.choose(blocked + cards("みんな大好き"), refresh=1, remove=1).index == 2
    assert plan.choose([Card(None)], optional=True).action == "skip"


def test_forced_all_black_rewards_still_avoid_polluting_the_loop():
    row = cards("前途洋々+", "ラブリーウインク", "キセキの魔法")
    plan = Plan("score", "好印象", black=[card.name for card in row])
    assert plan.choose(row, remove=1).action == "remove"
    assert plan.choose(row, refresh=1).action == "refresh"
    assert plan.choose(row, optional=True).action == "skip"
    assert plan.choose(row).index == 2
    assert plan.choose(row + cards("ふれあい")).index == 3


def test_exchange_fills_missing_targets_before_a_second_copy_and_compares_versions():
    plan = Plan("ss", "集中", (Target("静かな意志", "upgraded"), Target("存在感", "upgraded")))
    old = cards("静かな意志+", "存在感")
    offers = cards("静かな意志+", "存在感+")
    counts = {c.name: 1 for c in old}
    assert plan.choose(offers, counts, exchange=True, held=old).index == 1
    assert plan.choose(offers, {"静かな意志": 1}, exchange=True).index == 1
    assert plan.choose(offers, {"存在感": 1}, exchange=True).index == 0
    assert plan.choose(offers, counts, exchange=True, held=old).reason == "符合做卡目标"
    assert counts == {"静かな意志": 1, "存在感": 1}


def test_exchange_inherits_from_an_eligible_source_and_never_claims_plus_on_art_alone():
    plan = Plan("side", "集中", (Target("存在感", "upgraded"), Target("静かな意志", "base")))
    offers = cards("存在感+", "静かな意志+")
    wrong = plan.exchange_offers(offers, cards("眠気+", "愛嬌"))
    assert [c.upgraded for c in wrong] == [None, False]
    assert plan.choose(wrong, exchange=True).index == 1
    none = wrong[:1]
    assert plan.choose(none, exchange=True, refresh=2, attempts=1).action == "refresh"
    assert plan.choose(none, exchange=True, refresh=1, attempts=3).action == "wait"
    assert plan.choose(none, exchange=True).action == "wait"
    yes = plan.exchange_offers(offers, cards("愛嬌+"))
    assert [c.upgraded for c in yes] == [True, None]
    assert plan.choose(yes, exchange=True).index == 0
    limited = Plan("main", "集中", (Target("静かな意志", "upgraded"),), limited=["静かな意志"])
    trial = limited.exchange_offers(offers, cards("愛嬌+"), held=cards("静かな意志"))
    assert trial[1].upgraded is None


def tile(name, index=0):
    return dict(
        name=name,
        name_key=key(name),
        name_confidence=0.96,
        rarity=Card(name).facts.rarity,
        selectable=True,
        box=[80 + index * 140, 680, 129, 129],
    )


def test_shop_reserves_sources_for_day17_and_never_widens_gold_permissions():
    plan = Plan("side", "集中", (Target(NATIONAL),))
    basic, second, sleep, target, other = [tile(n, i) for i, n in enumerate(("思考の基本", "愛嬌", "眠気", NATIONAL, "存在感"))]
    choose = Shop._choose_delete_candidate
    with patch("custom.produce.shop.single_copy_cards", return_value=set()):
        assert choose([basic], set(), set(), plan=plan, day=16) is None
        assert choose([basic, sleep], set(), set(), plan=plan, day=16)["name_key"] == "眠気"
        assert choose([basic, second], set(), set(), plan=plan, day=16)["name_key"] == "思考の基本"
        assert choose([basic], set(), set(), plan=plan, day=19)["name_key"] == "思考の基本"
        assert choose([target, other], set(), set(), {NATIONAL, "存在感"}, plan=plan, day=19) is None
    assert plan.discard(Card("存在感")) is None
    assert plan.discard(Card("存在感"), replacement=True, exchange=True) is not None


def nodes(data):
    return {
        "ProduceChooseDifficulty": {"recognition": {"param": {"expected": ["選抜"]}}},
        "ProduceChooseScenario": {"recognition": {"param": {"template": ["produce/produce_mainpage_hif.png"]}}},
        "ProduceEntryFlag": {"next": ["ProduceEntry"]},
        "ProduceHIFSelectionStrategy": {"attach": data},
        "ProduceChooseNIAEventFlag": {"action": {"param": {"custom_action_param": {"effect": "感性·集中"}}}},
    }


@pytest.mark.parametrize(
    "rules,expected",
    [
        ([], "脚光"),
        ([{"card": NATIONAL, "enabled": True, "comboTarget": "スポットライト"}], "スポットライト"),
        ([{"card": NATIONAL, "enabled": True, "comboTarget": ""}], ""),
        ([{"card": NATIONAL, "enabled": False, "comboTarget": "脚光"}], ""),
    ],
)
def test_client_national_follows_manual_rule_and_defaults_like_lab(monkeypatch, rules, expected):
    ctx = NS(get_node_data=nodes({"mode": "score"}).get)
    monkeypatch.setattr(build, "cultivation_preset", lambda: {"career": "集中", "rules": rules})
    monkeypatch.setattr(build, "single_copy_cards", set)
    plan = build.current_plan(ctx, {})
    assert plan.combo == expected
    if expected:
        assert plan.choose(cards("魅惑の視線", NATIONAL), {expected: 1}).index == 1


def test_single_copy_cleanup_preserves_the_only_known_target_version():
    plan = Plan("main", "集中", (Target("愛嬌", "base"),), limited=["愛嬌", "ハイタッチ"])
    assert plan.discard(Card("愛嬌"), copies=2) is None
    assert plan.discard(Card("ハイタッチ"), copies=2) == 400
    assert not plan.can_strengthen(Card("愛嬌"))
    assert not plan.can_strengthen(Card(None))
    assert plan.can_strengthen(Card("ハイタッチ"))
    with patch("custom.produce.shop.single_copy_cards", return_value=plan.limited):
        target = dict(tile("愛嬌", 0), owned_count=2)
        spare = dict(tile("ハイタッチ", 1), owned_count=2)
        assert Shop._choose_delete_candidate([target], set(), set(), plan=plan, day=19) is None
        assert Shop._choose_delete_candidate([target, spare], set(), set(), plan=plan, day=19)["name_key"] == "ハイタッチ"


def test_task_scope_targets_and_overrides(monkeypatch, tmp_path):
    data = dict(
        mode="memory",
        route="side",
        targets=json.dumps([{"name": "国民的アイドル", "upgrade": "base"}]),
        helper=[{"name": "脚光"}],
        bridge="custom",
    )
    all_nodes = nodes(data)
    ctx = NS(get_node_data=all_nodes.get)
    monkeypatch.setattr(build, "cultivation_preset", lambda: {"career": "好印象", "rules": []})
    monkeypatch.setattr(build, "single_copy_cards", set)
    monkeypatch.setattr(route, "CONFIG_PATH", tmp_path / "custom.json")
    route.CONFIG_PATH.write_text('{"enabled": false,"version":1}', encoding="utf8")
    plan = build.current_plan(ctx, {})
    assert plan.career == "集中" and plan.targets == (Target(NATIONAL, "base"),) and plan.bridge == "脚光"
    assert route.default_route(ctx) and route.active_profile(ctx) is None
    assert json.loads(route.CONFIG_PATH.read_text("utf8"))["enabled"] is False
    data["helper"] = []
    with pytest.raises(ValueError):
        build.current_plan(ctx, {})
    data["mode"] = "score"
    assert build.current_plan(ctx, {}).route == "score"
    all_nodes["ProduceEntryFlag"]["next"] = ["ProduceEntryHIF"]
    assert build.current_plan(ctx, {}) is None
    all_nodes["ProduceEntryFlag"]["next"] = []
    all_nodes["ProduceChooseDifficulty"]["recognition"]["param"]["expected"] = ["PRO"]
    assert build.current_plan(ctx, {}) is None


def test_reject_untrusted_counts_and_restore_failure_before_choosing_or_buying():
    image = np.zeros((1280, 720, 3), dtype=np.uint8)
    plan = Plan("score", "集中", limited=["脚光"])
    context = Mock()
    context.get_node_data.return_value = {}
    context.tasker.stopping = False
    context.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = image
    row = [tile("脚光"), tile("ハイタッチ", 1)]
    with patch("custom.owned_deck.drawer_present", return_value=False), patch("custom.owned_deck.OwnedDeckReader.inspect") as inspect:
        inspect.return_value = NS(restored=False, counts={"脚光": 0})
        assert build.rank_offers(context, plan, image, row) is None
        inspect.return_value = NS(restored=True, counts={})
        assert build.rank_offers(context, plan, image, row)[1]["name_key"] == "ハイタッチ"
        assert build.rank_offers(context, plan, image, row[:1]) is None
        inspect.return_value = NS(restored=True, counts={"脚光": 0})
        assert build.rank_offers(context, plan, image, row)[1]["name_key"] == "脚光"
        inspect.return_value = NS(restored=True, counts={"脚光": 1})
        assert build.rank_offers(context, plan, image, row, exchange=True)[1]["name_key"] == "ハイタッチ"
        assert build.rank_offers(context, plan, image, row[:1], exchange=True)[1]["self_exchange"]
    context.tasker.controller.post_click.assert_not_called()
