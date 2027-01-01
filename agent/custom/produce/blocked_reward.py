"""Finish a fully blacklisted reward without passing a second Receive click to Maa."""

import time

from utils import logger
from custom.shop import ocr
from custom.removal import selected_card_box_matches
from custom.ocr_text import compact_ocr
from custom.frame_geometry import reference_frame
from custom.strategy_result import left_page

from . import shared

RETURN_NODE = "ProduceRewardHandled"
FALLBACK = "全黑名单兜底"


def reset_return(context):
    # Both the card and fast drink actions share the same next list.
    get = getattr(context, "get_node_data", None)
    state = get(RETURN_NODE) if get else None
    if isinstance(state, dict) and state.get("enabled") is True:
        return context.override_pipeline({RETURN_NODE: {"enabled": False}}) is not False
    return True


def _skip_button(context, frame):
    # Require a standalone label in the action bar. The drink checkbox,
    # preview prose and the fast-forward button are not card-skip evidence.
    labels = {"受け取らない", "スキップ", "不领取", "不領取", "跳过", "跳過"}
    hits = []
    for row in ocr(context, frame, [45, 1000, 630, 170], [".*"]):
        if float(row.score) < .90 or compact_ocr(row.text) not in labels:
            continue
        x, y, w, h = map(int, row.box)
        if 40 <= w <= 300 and 19 <= h <= 65 and 1030 <= y + h // 2 <= 1145:
            hits.append((x + w // 2, y + h // 2))
    return hits[0] if len(hits) == 1 else None


def same_row(reader, context, frame, signature, candidates):
    return (reference_frame(frame) and not shared._detect_disconnect_screen(context, frame)
            and not reader._reward_overlay(context, frame)
            and reader._reward_kind(context, frame) == "card"
            and reader._reward_frames_stable(signature, reader._scene_signature(frame, candidates)))


def _submit(context, frame, point, result, pending, received_name=None):
    # The generic confirmation node also matches a following reward page.
    # Bypass it only when this action handles its own final click.
    if context.override_pipeline({RETURN_NODE: {"enabled": True}}) is False:
        logger.warning("奖励流程未能切换，未提交本次选择")
        return False
    if context.tasker.stopping:
        return True
    job = context.tasker.controller.post_click(*point).wait()
    if getattr(job, "succeeded", None) is False:
        logger.warning(f"奖励牌全在黑名单，{pending}的点击未送达")
        return True

    def still_here(fresh):
        for node in ("ProduceChooseCardRewardFlag", "ProduceCancelRewardSelection"):
            match = context.run_recognition(node, fresh)
            if match and match.hit:
                return True
        confirm = context.run_recognition("ProduceChooseConfirm", fresh)
        if not (confirm and confirm.hit):
            return False
        # The acquisition animation leaves the old Receive button visible
        # behind a banner. Only the exact selected name counts as a receipt.
        return not (received_name and any(
            row.score >= .90 and compact_ocr(row.text) == compact_ocr(received_name)
            for row in ocr(context, fresh, [100, 840, 520, 60], [".*"])
        ))

    if left_page(context, frame, still_here, 10):
        logger.info(f"奖励牌全在黑名单，{result}")
    elif not context.tasker.stopping:
        logger.warning(f"奖励牌全在黑名单，已提交{pending}，结果尚未确认")
    return True


def try_skip(reader, context, image, candidates):
    """Return None only when the current row has no verified skip option."""
    point = _skip_button(context, image)
    if point is None:
        return None
    signature = reader._scene_signature(image, candidates)
    time.sleep(.18)
    if context.tasker.stopping:
        return False
    fresh = context.tasker.controller.post_screencap().wait().get()
    if not same_row(reader, context, fresh, signature, candidates):
        logger.debug("全黑名单候选发生变化，取消跳过，交回重识别")
        return False
    second = _skip_button(context, fresh)
    if not second or max(abs(a - b) for a, b in zip(point, second)) > 8:
        logger.info("跳过按钮未稳定，本次不点击，重新查看奖励")
        return False
    return _submit(context, fresh, second, "已跳过本次选牌", "跳过")


def confirm_fallback(reader, context, image, candidates, selected):
    """Only report the post-ownership-check choice once the game accepts it."""
    signature = reader._scene_signature(image, candidates)
    name = selected["name"]
    for _ in range(6):
        time.sleep(.18)
        if context.tasker.stopping:
            return False
        fresh = context.tasker.controller.post_screencap().wait().get()
        if not reference_frame(fresh) or shared._detect_disconnect_screen(context, fresh):
            return False
        if not selected_card_box_matches(fresh, selected["box"]):
            continue
        if not same_row(reader, context, fresh, signature, candidates):
            continue
        confirm = context.run_recognition("ProduceChooseConfirm", fresh)
        if not (confirm and confirm.hit and confirm.best_result):
            continue
        x, y, w, h = map(int, confirm.best_result.box)
        point = (x + w // 2, y + h // 2)
        if not (200 <= point[0] <= 520 and 1000 <= point[1] <= 1190):
            continue
        return _submit(context, fresh, point, f"已兜底领取「{name}」", f"兜底领取「{name}」", received_name=name)
    logger.warning(f"全黑名单兜底未确认「{name}」的选中框或领取按钮，未提交领取")
    return False
