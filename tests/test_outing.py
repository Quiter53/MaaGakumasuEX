"""Ordinary outings compare previews, not the template confidence of identical buttons."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from custom import outing
from custom.produce.options import ProduceChooseOptionsAuto


def offer(text, *, index=0, badge="", health=(21, 42), delta=0):
    return outing.parse_offer(index, badge, text, delta, health)


def test_real_reward_phrases_and_actual_health_cap():
    row = offer("最大体力の60%分回復 Pドリンクを選択して獲得 強化済みのスキルカードを選択して獲得",
                badge="Ｐ－５０", delta=21)
    assert (row.cost, row.heal, row.trouble) == (50, 21, False)
    assert row.rewards == ("获得强化牌", "获得饮料")
    assert offer("最大体力の40％分回復", health=(40, 42)).heal == 2
    assert offer("最大体力の40％分回復", delta=8).heal == 8
    assert offer("スキルカードを選択して強化 Pポイントが足りません") is None
    assert offer("不明") is None


def test_prioritize_real_upgrade_and_healing_and_avoid_trouble():
    upgrade = offer("ランダムなPドリンクを2つ獲得 スキルカードを選択して強化", badge="-100", delta=4)
    risky = offer("50％の確率で成功しスキルカードを選択して強化")
    delete = offer("最大体力の40%分回復 ランダムな名前に「基本」を含むスキルカー ドを削除", badge="-50")
    trouble = offer("スキルカードを選択して強化", badge="トラブル追加", delta=20)
    assert delete.rewards == ("删基础牌",)
    assert risky.rewards == ("概率强化",)
    assert upgrade.rank(False) > delete.rank(False) > risky.rank(False)
    assert delete.rank(True) > upgrade.rank(True) > trouble.rank(True)
    assert offer("选择一张技能卡进行强化").rank(False) > offer("选择一张技能卡进行强化", badge="-100").rank(False)


BOXES = [[53, y, 614, 80] for y in (661, 763, 864)]
NAMES = ["動物園", "映画館", "図書館"]


def test_keep_each_neutral_match():
    ctx = Mock()
    ctx.run_recognition.side_effect = [None, None, None, NS(
        hit=True, filtered_results=[NS(box=box) for box in BOXES], best_result=NS(box=BOXES[0]))]
    assert ProduceChooseOptionsAuto()._get_available_options(ctx, None) == [{"null": box} for box in BOXES]


def test_resume_preview_requires_neutral_rows_not_just_orange(monkeypatch):
    from custom.reco.options_fallback import ProduceWorkOptionsStrict, STRICT_MEMO

    frame = np.zeros((1280, 720, 3), np.uint8)
    frame[763:843, 53:667] = (67, 147, 255)
    monkeypatch.setattr(STRICT_MEMO, "recognize", lambda *_: None)
    monkeypatch.setattr(outing, "_texts", lambda *_: [])
    monkeypatch.setattr(outing, "read_outing_choices", lambda *_: [])
    entry = ProduceWorkOptionsStrict()
    assert entry.analyze(Mock(), NS(image=frame)) is None
    rows = [("null", box, .95) for box in BOXES]
    monkeypatch.setattr(outing, "read_outing_choices", lambda *_: rows)
    assert entry.analyze(Mock(), NS(image=frame)).box == BOXES[1]
    frame[661:741, 53:667] = (67, 147, 255)
    assert entry.analyze(Mock(), NS(image=frame)) is None


def test_ambiguous_generic_page_cannot_submit_neutral_choice(monkeypatch):
    ctx = Mock()
    ctx.get_node_data.return_value = {}
    ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = np.zeros((1280, 720, 3), np.uint8)
    action = ProduceChooseOptionsAuto()
    action._get_available_options = lambda *_: [{"null": BOXES[0]}]
    monkeypatch.setattr("custom.hif.outing_header", lambda *_: None)
    assert action.run(ctx, NS(custom_action_param="null"))
    ctx.tasker.controller.post_click.assert_not_called()


@pytest.fixture
def screen(monkeypatch):
    page = NS(selected=None, actions=[], health=(23, 41), points=120, blocked=set(), changed=False,
              offers=["Pドリンクを選択して獲得", "スキルカードを選択して強化", "最大体力の60%分回復"])
    ctx = page.ctx = Mock()
    ctx.tasker.stopping = False
    image = page.image = np.zeros((1280, 720, 3), np.uint8)
    ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = image
    ctx.get_node_data.return_value = {}
    ctx.run_recognition.return_value = None

    def read_page(*args):
        if page.changed:
            return None
        return BOXES, NAMES, page.selected

    def press(x, y):
        assert x == 360
        index = next(i for i, box in enumerate(BOXES) if box[1] + 40 == y)
        page.actions.append(("submit" if page.selected == index else "preview", index))
        if index not in page.blocked:
            page.selected = index
        if getattr(page, "leave", False):
            page.changed = True
        if getattr(page, "stop", False):
            ctx.tasker.stopping = True
        return Mock()

    def words(ctx, image, roi):
        if roi[0] == 420:
            return [NS(text="P-100", box=[585, 741, 72, 40])]
        if roi[0] == 36:
            return [NS(text=page.offers[page.selected], box=[100, 540, 400, 35])]
        return []

    ctx.tasker.controller.post_click.side_effect = press
    monkeypatch.setattr(outing, "_read_page", read_page)
    monkeypatch.setattr(outing, "read_health", lambda *_: page.health)
    monkeypatch.setattr(outing, "read_points", lambda *_: page.points)
    monkeypatch.setattr(outing, "_texts", words)
    monkeypatch.setattr(outing.time, "sleep", lambda *_: None)
    return page


@pytest.mark.parametrize("params", ["null", '{"consecutive_failure_fallback":true}'])
def test_generic_and_fallback_use_preview_then_reselect_winner(screen, monkeypatch, params):
    monkeypatch.setattr("custom.hif.outing_header", lambda *_: [67, 49, 87, 26])
    monkeypatch.setattr("custom.reco.options_fallback.read_fallback_options",
                        lambda *_: [("null", box, .96) for box in BOXES])
    action = ProduceChooseOptionsAuto()
    action._get_available_options = lambda *_: [{"null": box} for box in BOXES]
    action._get_current_score = Mock(side_effect=AssertionError("outing is not an attribute page"))
    assert action.run(screen.ctx, NS(custom_action_param=params))
    assert screen.actions == [("preview", 0), ("preview", 1), ("preview", 2), ("preview", 1), ("submit", 1)]


@pytest.mark.parametrize("points", [None, 99])
def test_do_not_pay_or_preview_when_price_is_out_of_reach(screen, points):
    screen.points = points
    outing.choose_outing(screen.ctx, screen.image)
    assert ("preview", 1) not in screen.actions
    assert screen.actions[-1] == ("submit", 0)


def test_selected_row_not_submitted_during_comparison(screen):
    screen.selected = 0
    screen.health = (7, 41)
    outing.choose_outing(screen.ctx, screen.image)
    assert screen.actions == [("preview", 1), ("preview", 2), ("submit", 2)]


def test_missed_click_never_attributes_previous_preview_to_another_row(screen):
    screen.blocked = {1}
    outing.choose_outing(screen.ctx, screen.image)
    assert screen.actions[-1] == ("submit", 0)


@pytest.mark.parametrize("change", ["leave", "stop", "unreadable", "changed_reward"])
def test_no_confirmation_on_lost_evidence(screen, change, monkeypatch):
    if change == "unreadable":
        screen.offers = ["?"] * 3
    elif change == "changed_reward":
        original = outing._preview

        def read(*args):
            if len(screen.actions) > 3:
                return None
            return original(*args)

        monkeypatch.setattr(outing, "_preview", read)
    else:
        setattr(screen, change, True)
    outing.choose_outing(screen.ctx, screen.image)
    assert all(kind == "preview" for kind, _ in screen.actions)
