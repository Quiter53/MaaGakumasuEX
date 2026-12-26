"""Read the HIF schedule HUD. Call only after confirming the qualifier day."""

import re
import unicodedata

import numpy as np
from utils import logger

from .hif import _ocr, _next_targets, read_hif_scores
from .params import action_params
from .hif_deck import Needs
from .hif_exam import STARS, COLORS, COURSES, FULL_STARS, Board, Choice, stage, decide, idol_type, lesson_stars, first_at_risk
from .hif_build import settings
from .frame_geometry import reference_frame
from .cultivation_hud import read_health, read_points


def _one(context, image, roi, pattern, confidence=0.9):
    matches = [
        match
        for row in _ocr(context, image, roi, [".*"])
        if row.score >= confidence and (match := re.fullmatch(pattern, unicodedata.normalize("NFKC", row.text).strip()))
    ]
    return matches[0] if len(matches) == 1 else None


def read_rates(context, image):
    if not reference_frame(image):
        return None
    result = []
    for i in range(3):
        match = _one(context, image, [192 + 143 * i, 745, 86, 38], r"([0-9]{1,3})\.([0-9])%")
        if not match:
            return None
        result.append(int(match[1]) * 10 + int(match[2]))
    return tuple(result) if max(result) <= 2000 else None


def read_patch(context, image):
    """The number belongs to the blue/red H.I.F star, not any item slot."""
    if not reference_frame(image):
        return None
    b, g, r = image[326:360, 633:674].astype(np.int16).transpose(2, 0, 1)
    if ((b - r > 90) & (b - g > 80)).sum() < 400 or ((r > 200) & (g < 125) & (b < 125)).sum() < 50:
        return None
    if ((b >= 200) & (g >= 200) & (r >= 200)).sum() < 100:
        return None
    match = _one(context, image, [662, 292, 55, 56], r"([1-9]|1[0-9]|20)")
    return int(match[1]) if match else None


def read_stars(context, image):
    if not reference_frame(image):
        return None
    match = _one(context, image, [61, 673, 96, 52], r"([0-9]{1,4})")
    return int(match[1]) if match and int(match[1]) <= 1500 else None


def _masks(pixels):
    b, g, r = pixels.astype(np.int16).transpose(2, 0, 1)
    return np.stack(
        (
            (r > 190) & (r - g > 75) & (b - g > 32),
            (b > 155) & (b - r > 82) & (g - r > 48),
            (r > 209) & (g > 128) & (g - b > 65) & (r - g > 20),
        )
    )


def read_order(image):
    """Three separate aligned bars. Never infer order from current stats."""
    if not reference_frame(image):
        return None
    heights, bottoms = [], []
    for i, x in enumerate((613, 639, 665)):
        rows = _masks(image[60:156, x - 4 : x + 5])[i].sum(axis=1) >= 6
        indices = np.flatnonzero(rows)
        h = len(indices)
        if not 26 <= h <= 67 or indices[-1] - indices[0] + 1 != h:
            return None
        heights.append(h)
        bottoms.append(int(indices[-1]))
    if max(bottoms) - min(bottoms) > 2 or min(bottoms) < 70:
        return None
    high, mid, low = sorted(heights, reverse=True)
    if high - mid < 5 or mid - low < 5:
        return None
    return tuple(sorted(COLORS, key=lambda c: heights[COLORS.index(c)], reverse=True))


def secondary(image, row):
    color, (x, y, w, h), *_ = row
    if not reference_frame(image) or not 100 <= w <= 210 or x < 0 or y < 750 or y + h > 1200:
        return None
    counts = _masks(image[y + h - 66 : y + h - 41, x + 12 : x + 38]).sum(axis=(1, 2))
    best = COLORS[int(np.argmax(counts))]
    high, mid, _ = sorted(counts, reverse=True)
    return best if best != color and high >= 100 and high >= 3 * mid else None


def review_board(context, bars):
    from .produce.options import ProduceHIFAttributeBase

    data = settings(context)
    configured = tuple(ProduceHIFAttributeBase._attribute_order(context).values())
    node = context.get_node_data("ProduceChooseIdol") or {}
    recog = node.get("recognition", {})
    params = recog.get("param", {}) if isinstance(recog, dict) else {}
    name = action_params(params.get("custom_recognition_param", node.get("custom_recognition_param"))).get("idol_name")
    difficulty = context.get_node_data("ProduceChooseDifficulty") or {}
    skipped = "ProduceChooseIdolNext" in _next_targets(difficulty.get("next", []))
    kind = data.get("review", "auto")
    if kind == "auto":
        # When resuming with a different idol, prefer the observed order
        # and the higher line for each rank, not the editor's last idol.
        kind = "either" if skipped or (bars and bars != configured) else idol_type(name)
    return Board(bars or configured, kind, data.get("training", "auto"), data.get("course_priority") == "sp")


def stats(context, image):
    if not reference_frame(image):
        return None
    scores = read_hif_scores(context, image)
    if scores:
        return tuple(scores[c] for c in COLORS), scores["max"]
    # The icons can merge with the slash on a single line. Read each current
    # and cap separately and still require all three slashes and matching caps.
    values, caps = [], []
    for i, x in enumerate((180, 319, 466)):
        value = _one(context, image, [158 + 143 * i, 675, 134, 43], r"([0-9]{1,4})", 0.94)
        cap = _one(context, image, [x, 714, 100 if i == 1 else 90, 34], r"/([0-9]{4})", 0.94)
        if not value or not cap or not 0 <= int(value[1]) <= int(cap[1]) < 9999:
            return None
        values.append(int(value[1]))
        caps.append(int(cap[1]))
    return (tuple(values), caps[0]) if len(set(caps)) == 1 else None


def _agree(read, images):
    a, b = map(read, images)
    return a if a == b else None


def activity_needs(context, plan, progress, images, hp):
    from .owned_deck import OwnedDeckReader
    from .hif_selection_route import RouteError, _same_box, read_progress, read_activity_tiles

    day = progress.day
    if day not in (5, 8, 14, 16) and not (plan.star_first and day in (10, 17)):
        return Needs()
    pending = settings(context).get("pending", 0)
    points = None
    if day in (8, 14, 16) and plan.route == "side" and settings(context).get("shop_delete", True) is True:
        points = _agree(lambda im: read_points(context, im), images)
    patch = _agree(lambda im: read_patch(context, im), images)
    stars = _agree(lambda im: read_stars(context, im), images)
    at_risk = False
    related = general = 0
    if day == 5 and plan.route == "side":
        current = _agree(lambda im: stats(context, im), images)
        if current:
            board = review_board(context, _agree(read_order, images))
            at_risk = first_at_risk(board, current[0])
    if day == 8 and hp >= plan.budget(day) and plan.core and not plan.need_supply(day, points):
        original = read_activity_tiles(context, images[-1])
        if not {"supply", "outing"} <= original.keys():
            raise RouteError("第 8 日未同时确认外出与支给")

        def same(frame):
            tiles = read_activity_tiles(context, frame)
            return read_progress(context, frame) == progress and all(_same_box(b, tiles.get(k)) for k, b in original.items())

        reader = OwnedDeckReader(context)
        reader.visual_only = True
        seen = reader.inspect(plan.core, same)
        if not seen.restored or context.tasker.stopping:
            raise RouteError("核对第 8 日缺牌后未回到原日程")
        related, general = plan.missing_goals(seen.counts or {})
    result = Needs(patch, stars, pending, related, general, at_risk, points)
    urgent = plan.star_need(day, result)
    logger.info(
        f"HIF 第 {day} 日星数 {stars if stars is not None else '未知'}，徽章剩 {patch if patch is not None else '未知'} 次，"
        f"预留本战 1 次、支援 {pending} 次"
        + (f"，确认缺效果牌 {related} 张、通用牌 {general} 张" if day == 8 else "")
        + ("，仅靠一次授业仍有缺口，先外出补牌" if at_risk else "")
        + (f"，扣除后续课程和预留，今天争取 {min(urgent, 1 if day in (10, 17) else 3)} 次补星" if urgent else "")
        + (f"，当前 {points} P，体力允许时先用支给补删牌预算" if not urgent and plan.need_supply(day, points) else "")
    )
    return result


def plan_course(context, plan, day, images, rows):
    """Return a stable choice or fall back to the user's normal SP ordering."""
    from .produce.options import ProduceHIFChooseCourseAuto
    from .hif_selection_route import RouteError

    current = _agree(lambda im: stats(context, im), images)
    if not current:
        logger.info("HIF 选拔属性未完整读清，沿用原选课优先级")
        return None
    values, cap = current
    order = _agree(read_order, images)
    board = review_board(context, order)
    rates = _agree(lambda im: read_rates(context, im), images)
    if rates is None:
        logger.info("HIF 选拔属性加成未确认，按零加成保守规划")
        rates = (0, 0, 0)
    hp = _agree(lambda im: read_health(context, im), images)
    stars = _agree(lambda im: read_stars(context, im), images)
    choices = tuple(Choice(c) for c in COLORS)
    if day in COURSES:
        markers = [
            {entry["attribute"]: entry["SP"] for entry in ProduceHIFChooseCourseAuto.course_options(context, im, tiles)}
            for im, tiles in zip(images, rows)
        ]
        if markers[0] != markers[1] or set(markers[0]) != set(COLORS):
            raise RouteError("SP 标记不稳定，重读日程")
        subs = [{row[0]: secondary(im, row) for row in tiles} for im, tiles in zip(images, rows)]
        choices = tuple(Choice(c, markers[0][c], subs[0][c] if subs[0][c] == subs[1][c] else None) for c in COLORS)
    reserve = plan.course_reserve(day)
    decision = decide(board, day, values, rates, cap, choices, hp[0] if hp else None, reserve)
    if decision is None:
        raise RouteError("体力不足以进入已确认的课程")
    exam = stage(day)
    choice = decision.choice
    color = choice.color
    label = {"balanced": "均衡", "peak": "单极", "either": "兼顾两种"}[board.kind]
    logger.info(
        f"HIF 审查 Q{exam + 1} {label} {'/'.join(board.order)}，以下按 Vo/Da/Vi：当前 {values}、单圈 {decision.line}、"
        f"缺口 {decision.missing}，选 {color}{' SP' if choice.sp else ''}{' 副' + choice.sub if choice.sub else ''}，"
        f"考前可达 {decision.forecast}（不预支未出现的 SP 和事件），{decision.reason}"
    )
    if day in (6, 11, 18):
        after = stars + (lesson_stars(day, choice.sp) if day in COURSES else 0) if stars is not None else None
        need = f"基础估计尚差 {max(0, STARS[exam] - after)}" if after is not None else "当前未读清"
        hint = board.scoring_color(decision.forecast, rates, exam)
        logger.info(f"HIF Q{exam + 1} 星数参考 {STARS[exam]}（{need}），满基础星分数 {FULL_STARS[exam]}。优先保证得分，余裕时考虑 {hint} 色")
    return decision
