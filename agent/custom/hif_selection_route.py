"""HIF qualifier calendar and optional custom route, anchored to the exam countdown."""

import re
import json
import time
import unicodedata
from pathlib import Path
from dataclasses import dataclass

from utils import logger
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer
from maa.custom_recognition import CustomRecognition

from .hif import _ocr, _next_targets, read_hif_events
from .params import action_params
from .hif_deck import DEFAULT_DAYS, OUTING_BUDGET
from .hif_build import settings, current_plan
from .hif_preview import selected_opening
from .frame_geometry import reference_frame
from .cultivation_hud import read_health

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config/hif_selection_route.json"
DEFAULT_PATH = ROOT / "tools/hif_selection_route.example.json"
EXAM_DAYS = (7, 13, 20)
ACTION_NAMES = {"supply": "支给", "lesson": "公开课程", "class": "授业", "outing": "外出",
                "guidance": "特别指导", "shop": "咨询"}
ATTRIBUTES = ("Vo", "Da", "Vi")
ACTIVITIES = {"supply", "outing", "lesson", "class", "guidance", "shop", "exam"}
TILE_LABELS = {
    "supply": ("差し入れ", "活動支給", "活动支给", "支给", "支給"),
    "outing": ("お出かけ", "おでかけ", "外出"),
    "guidance": ("特別指導", "特别指导"),
    "shop": ("相談", "咨询"),
}


class RouteError(ValueError):
    pass


def _text(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value)))


def validate_profile(data):
    if not isinstance(data, dict) or data.get("version") != 1 or type(data.get("enabled")) is not bool:
        raise RouteError("路线配置需要 version=1 和 enabled 布尔值")
    if not data["enabled"]:
        return data
    order = data.get("lesson_attributes")
    if not isinstance(order, list) or len(order) != 3 or set(order) != set(ATTRIBUTES):
        raise RouteError("lesson_attributes 必须按优先级列出 Vo、Da、Vi")
    days = data.get("days")
    if not isinstance(days, list) or len(days) != 20 or any(day not in ACTIVITIES for day in days):
        raise RouteError("days 必须包含 20 天的行动")
    if {i + 1 for i, day in enumerate(days) if day == "exam"} != set(EXAM_DAYS):
        raise RouteError("选拔考试日必须为第 7、13、20 日")
    for key in ("class_attributes", "class_effects"):
        values = data.get(key)
        if not isinstance(values, dict) or any(str(i + 1) not in values for i, day in enumerate(days) if day == "class"):
            raise RouteError(f"{key} 需要列出每个授业日")
    if any(attr not in ATTRIBUTES for attr in data["class_attributes"].values()):
        raise RouteError("授业属性只能为 Vo、Da、Vi")
    if any(effect not in ("好印象", "やる気") for effect in data["class_effects"].values()):
        raise RouteError("授业效果只能为 好印象 或 やる気")
    if type(data.get("outing_option")) is not int or data["outing_option"] not in (1, 2, 3):
        raise RouteError("outing_option 必须为 1、2 或 3")
    if type(data.get("swap_guidance_if_missing")) is not bool:
        raise RouteError("swap_guidance_if_missing 必须为布尔值")
    if not isinstance(data.get("guidance_targets"), list) or not data["guidance_targets"] or any(
        not isinstance(name, str) or not name.strip() for name in data["guidance_targets"]
    ):
        raise RouteError("guidance_targets 需要列出要指导的卡名")
    if data["swap_guidance_if_missing"] and (days[11], days[18]) != ("guidance", "shop"):
        raise RouteError("条件交换需要第 12 日指导、第 19 日咨询")
    for stage in ("pouch", "mascot", "decoration"):
        names = data.get("items", {}).get(stage)
        if not isinstance(names, list) or not names or any(not isinstance(name, str) or not name for name in names):
            raise RouteError(f"items.{stage} 需要按优先级填写名称")
    return data


def qualifier_task(context):
    difficulty = context.get_node_data("ProduceChooseDifficulty") or {}
    recognition = difficulty.get("recognition", {})
    param = recognition.get("param", {}) if isinstance(recognition, dict) else {}
    expected = param.get("expected", difficulty.get("expected", []))
    expected = [expected] if isinstance(expected, str) else expected
    scenario = context.get_node_data("ProduceChooseScenario") or {}
    recognition = scenario.get("recognition", {})
    param = recognition.get("param", {}) if isinstance(recognition, dict) else {}
    templates = param.get("template", scenario.get("template", []))
    templates = [templates] if isinstance(templates, str) else templates
    entry = context.get_node_data("ProduceEntryFlag") or {}
    return (
        isinstance(expected, list) and any(_text(value) in ("選抜", "选拔") for value in expected)
        and isinstance(templates, list) and any(str(value).endswith("produce_mainpage_hif.png") for value in templates)
        and "ProduceEntryHIF" not in _next_targets(entry.get("next", []))
    )


def active_profile(context):
    # A named UI route takes precedence for this one task. Never edit the file.
    if not CONFIG_PATH.is_file() or not qualifier_task(context) or settings(context):
        return None
    try:
        data = validate_profile(json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig")))
    except (OSError, json.JSONDecodeError) as error:
        raise RouteError(f"HIF 选拔路线配置无法读取：{error}") from error
    return data if data["enabled"] else None


def default_route(context):
    # Disabling the calendar keeps the legacy event picker after day 1.
    return bool(settings(context)) or (not CONFIG_PATH.is_file() and qualifier_task(context))


def default_action(day, health=None):
    if day in OUTING_BUDGET:
        if health is None:
            raise RouteError(f"第 {day} 日尚未读清体力")
        if health[0] < OUTING_BUDGET[day]:
            return "outing"
    return DEFAULT_DAYS[day - 1]


@dataclass(frozen=True)
class Progress:
    exam: int
    remaining: int
    day: int


def parse_progress(texts):
    """Only the explicit qualifier heading distinguishes day 1 from day 8."""
    value = "".join(_text(text) for text in texts)
    headers = list(re.finditer(r"(?:選抜試験|选拔考试)([123])まで", value))
    remaining = re.findall(r"(?<!\d)([0-6])日", value)
    if len(headers) != 1 or len(remaining) != 1:
        return None
    exam, left = int(headers[0][1]), int(remaining[0])
    day = EXAM_DAYS[exam - 1] - left
    start = 1 if exam == 1 else EXAM_DAYS[exam - 2] + 1
    return Progress(exam, left, day) if start <= day <= EXAM_DAYS[exam - 1] else None


def read_progress(context, image):
    if not reference_frame(image):
        return None
    rows = _ocr(context, image, [20, 20, 185, 135], [".*"])
    return parse_progress(row.text for row in sorted(rows, key=lambda row: (int(row.box[1]), int(row.box[0]))))


def read_activity_tiles(context, image):
    if not reference_frame(image):
        return {}
    found = {}
    for row in _ocr(context, image, [0, 800, 720, 350], [".*"]):
        x, y, w, h = map(int, row.box)
        if not (0 <= x < x + w <= 720 and 800 <= y < y + h <= 1150 and 14 <= h <= 65):
            continue
        for kind, labels in TILE_LABELS.items():
            if _text(row.text) in labels:
                found.setdefault(kind, []).append([x, y, w, h])
    return {kind: boxes[0] for kind, boxes in found.items() if len(boxes) == 1}


@AgentServer.custom_recognition("ProduceHIFSelectionSchedule")
class ProduceHIFSelectionSchedule(CustomRecognition):
    def analyze(self, context, argv):
        if not qualifier_task(context):
            return None
        progress = read_progress(context, argv.image)
        if progress is None or progress.day in EXAM_DAYS:
            return None
        if progress.day != 1 and not default_route(context) and active_profile(context) is None:
            return None
        prompt = _ocr(context, argv.image, [120, 820, 480, 85], ["行動を選択してください", "请选择行动", "請選擇行動"])
        if prompt and (read_activity_tiles(context, argv.image)
                       or read_hif_events(context, argv.image, "レッスン")
                       or read_hif_events(context, argv.image, "授業")):
            return CustomRecognition.AnalyzeResult(box=[120, 820, 480, 85], detail={"stage": "qualifier_schedule"})
        return None


@AgentServer.custom_action("ProduceHIFSelectionScheduleAuto")
class ProduceHIFSelectionScheduleAction(CustomAction):
    def run(self, context, argv):
        return bool(schedule(context, _capture(context)))


@AgentServer.custom_recognition("ProduceHIFSelectionChoices")
class ProduceHIFSelectionChoices(CustomRecognition):
    def analyze(self, context, argv):
        from .hif import read_hif_choices, read_outing_choices

        if not default_route(context) and active_profile(context) is None:
            return None
        if read_hif_choices(context, argv.image) or len(read_outing_choices(context, argv.image)) == 3:
            return CustomRecognition.AnalyzeResult(box=[52, 650, 616, 300], detail={"stage": "qualifier_choices"})
        return None


@AgentServer.custom_action("ProduceHIFSelectionChoicesAuto")
class ProduceHIFSelectionChoicesAction(CustomAction):
    def run(self, context, argv):
        return bool(options(context, argv))


@AgentServer.custom_recognition("ProduceHIFSelectionChange")
class ProduceHIFSelectionChange(CustomRecognition):
    def analyze(self, context, argv):
        from .hif import read_hif_change
        boxes = read_hif_change(context, argv.image) if qualifier_task(context) else None
        return CustomRecognition.AnalyzeResult(box=boxes[0], detail={"stage": "destination"}) if boxes else None


@AgentServer.custom_recognition("ProduceHIFSelectionChangeSource")
class ProduceHIFSelectionChangeSource(CustomRecognition):
    def analyze(self, context, argv):
        from .hif import is_hif_change_source
        if qualifier_task(context) and is_hif_change_source(context, argv.image):
            return CustomRecognition.AnalyzeResult(box=[60, 660, 600, 440], detail={"stage": "source"})
        return None


def _state(context):
    node = context.get_node_data("Produce") or {}
    attach = node.get("attach", {})
    return dict(attach.get("hif_selection_route", {})) if isinstance(attach, dict) else {}


def _save_state(context, state):
    node = context.get_node_data("Produce") or {}
    attach = dict(node.get("attach", {}))
    attach["hif_selection_route"] = state
    context.override_pipeline({"Produce": {"attach": attach}})


def shop_targets(context):
    """Route-local shopping intent; never rewrite the user's card lists."""
    profile = active_profile(context)
    state = _state(context)
    if profile is None or state.get("day") not in (12, 19) or state.get("action") != "shop":
        return set()
    from .card_visual import normalize_card_name
    return {normalize_card_name(name) for name in profile["guidance_targets"]}


def _capture(context):
    return context.tasker.controller.post_screencap().wait().get()


def _same_box(left, right):
    return left is not None and right is not None and len(left) == len(right) == 4 and all(abs(a - b) <= 4 for a, b in zip(left, right))


def _click(context, box):
    if context.tasker.stopping:
        return False
    x, y, w, h = map(int, box)
    context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()
    return True


def _guidance_action(context, image, progress, profile, state):
    if progress.day == 1:
        return "supply"
    if not profile["swap_guidance_if_missing"] or progress.day not in (12, 19):
        return profile["days"][progress.day - 1]
    if progress.day == 19:
        # The calendar must have advanced beyond the observed day-12 action.
        # A resumed day-19 run without that evidence reads its current deck.
        if state.get("day12_completed") == "guidance":
            return "shop"
    from .owned_deck import OwnedDeckReader
    from .card_visual import normalize_card_name

    wanted = [normalize_card_name(name) for name in profile["guidance_targets"]]
    original_tiles = read_activity_tiles(context, image)
    def source_same(frame):
        tiles = read_activity_tiles(context, frame)
        return read_progress(context, frame) == progress and all(_same_box(box, tiles.get(kind)) for kind, box in original_tiles.items())

    inspection = OwnedDeckReader(context).inspect(wanted, source_same)
    if not inspection.restored or inspection.counts is None or any(name not in inspection.counts for name in wanted):
        raise RouteError("当前牌库未完整确认，未选择指导或咨询")
    if any(inspection.counts[name] > 0 for name in wanted):
        # The existing owned-deck counter proves identity, not upgrade state.
        # Do not turn a normalized name (whose '+' was removed) into evidence
        # that the desired customization is available.
        raise RouteError("已持有指导目标牌，尚未核实强化状态；保留第 12/19 日画面核对")
    return "shop"


def _ready_guidance(context, image, progress, plan):
    """A configured target alone does not prove it can be customized yet."""
    from .hif_build import card_from_tile
    from .owned_deck import OwnedDeckReader
    from .customization import targets
    from .cultivation_hud import read_points

    configured = targets(context)
    wanted = {t["key"] for t in configured} & plan.core
    wanted = {name for name in wanted if plan.exchange_version(name) is not False}
    if not plan.ready_for_guidance(progress.day, len(wanted)):
        return False
    original = read_activity_tiles(context, image)
    if not {"guidance", "shop"} <= original.keys():
        raise RouteError("未同时确认特别指导与咨询入口")

    def same(frame):
        tiles = read_activity_tiles(context, frame)
        return read_progress(context, frame) == progress and all(_same_box(box, tiles.get(k)) for k, box in original.items())

    ready = set()

    class ReadyReader(OwnedDeckReader):
        def resolve_unknowns(self, frame, rows, wanted=None):
            resolved = super().resolve_unknowns(frame, rows, wanted)
            for row in resolved:
                for cell in row:
                    if cell.get("name_key") in wanted and card_from_tile(cell, frame).upgraded is True:
                        ready.add(cell["name_key"])
            return resolved

    reader = ReadyReader(context)
    inspection = reader.inspect(wanted, same)
    if not inspection.restored or context.tasker.stopping:
        raise RouteError("检查自定义目标后，未恢复到原选拔日程")
    if not plan.ready_for_guidance(progress.day, len(ready)):
        logger.info(f"选拔仅确认 {len(ready)} 种已强化的自定义目标，改去咨询")
        return False
    costs = [
        option["costs"][0] for target in configured if target["key"] in ready
        for option, count in zip(target["spec"]["options"], target["counts"]) if count
    ]
    points = read_points(context, image)
    if costs and points is not None and points < min(costs) and read_points(context, _capture(context)) == points:
        logger.info(f"选拔 {points} P 低于目标首笔自定义最低价 {min(costs)} P，改去咨询")
        return False
    return True


def schedule(context, image):
    """None means inactive; False means an active route lacks current evidence."""
    try:
        profile = active_profile(context)
        opening_only = profile is None and not default_route(context)
        if opening_only and not qualifier_task(context):
            return None
        first = read_progress(context, image)
        if opening_only and (first is None or first.day != 1):
            return None
        time.sleep(0.2)
        current = _capture(context)
        progress = read_progress(context, current)
        if progress is None or progress != first:
            raise RouteError("未读清选拔考试序号和剩余日数")
        state = _state(context)
        if state.get("day", 0) > progress.day or progress.day == 1:
            state = {}
        if state.get("day") == 12 and progress.day > 12 and state.get("action") in ("guidance", "shop"):
            state["day12_completed"] = state["action"]
        health = None
        plan = current_plan(context) if profile is None else None
        for name in ("chosen_attribute", "trouble_class", "prefer_sleep"):
            state.pop(name, None)
        if profile is None:
            if progress.day in OUTING_BUDGET or (plan and plan.budget(progress.day)):
                health = read_health(context, current)
            action = default_action(progress.day, health)
            if plan:
                if plan.budget(progress.day) and health is None:
                    raise RouteError(f"第 {progress.day} 日尚未读清体力")
                guided = state.get("day12_completed") == "guidance"
                possible = progress.day == 19 or (progress.day == 12 and plan.route != "side")
                guide = possible and not guided and _ready_guidance(context, current, progress, plan)
                from .hif_review import activity_needs

                hp = health[0] if health else None
                needs = activity_needs(context, plan, progress, (image, current), hp)
                action = plan.activity(progress.day, hp, guidance=guide, guided=guided, needs=needs)
                if action == "outing":
                    state["prefer_sleep"] = plan.prefer_sleep(progress.day, needs)
        else:
            action = _guidance_action(context, current, progress, profile, state)
        if action == "exam":
            logger.info(f"HIF 选拔第 {progress.day} 日：交回考试入口")
            return False
        decision = None
        if action in ("lesson", "class"):
            label = "レッスン" if action == "lesson" else "授業"
            first_frame = current
            before = read_hif_events(context, current, label)
            time.sleep(0.2)
            current = _capture(context)
            after = read_hif_events(context, current, label)
            if read_progress(context, current) != progress or not before or not after:
                raise RouteError(f"第 {progress.day} 日未确认{label}入口")
            if profile is None and any(len(rows) != 3 or {r[0] for r in rows} != set(ATTRIBUTES) for rows in (before, after)):
                raise RouteError(f"第 {progress.day} 日未完整确认三项属性")
            handler = lesson_handler(profile, progress.day, action)
            if plan:
                from .hif_review import plan_course

                decision = plan_course(context, plan, progress.day, (first_frame, current), (before, after))
            attribute = decision.choice.color if decision else handler._lesson_attribute(context, current, after, label)
            if plan and attribute:
                state["chosen_attribute"] = attribute
            box = next((list(row[1]) for row in after if row[0] == attribute), None)
            old = next((list(row[1]) for row in before if row[0] == attribute), None)
        else:
            # The optional deck inspection can open a drawer and restore the page.
            before = read_activity_tiles(context, _capture(context) if profile or plan else current)
            time.sleep(0.2)
            current = _capture(context)
            after = read_activity_tiles(context, current)
            box, old = after.get(action), before.get(action)
            if read_progress(context, current) != progress:
                raise RouteError("选择行动前日程已经变化")
            if health is not None:
                if read_health(context, current) != health:
                    raise RouteError("选择行动前体力读数不一致")
                reserve = plan.budget(progress.day) if plan else OUTING_BUDGET[progress.day]
                logger.info(f"HIF 选拔第 {progress.day} 日体力 {health[0]}/{health[1]}，后续课程预留 {reserve} 点")
        if not _same_box(old, box):
            raise RouteError(f"第 {progress.day} 日未确认 {action} 的稳定按钮")
        from .produce.shop import ProduceShoppingAuto

        ProduceShoppingAuto._reset_visit(context)
        state.update(day=progress.day, exam=progress.exam, remaining=progress.remaining, action=action)
        if plan and action == "class":
            hp = read_health(context, current)
            verified = hp[0] if hp and read_health(context, first_frame) == hp else None
            state["trouble_class"] = plan.trouble_class(progress.day, verified, needs)
        _save_state(context, state)
        logger.info(f"HIF 选拔第 {progress.day} 日（考试 {progress.exam} 剩余 {progress.remaining} 日）：{ACTION_NAMES[action]}")
        if not _click(context, box):
            return False
        if (progress.day, action) in ((1, "supply"), (2, "lesson")):
            # Direct transitions need no second input. On a pending preview,
            # confirm only the exact tile selected by this route.
            chosen = attribute if action == "lesson" else None
            special = decision.choice.sp if chosen and decision else None

            def still_selected():
                return selected_opening(context, _capture(context), progress.day, box, chosen, sp=special)

            time.sleep(0.42)
            if still_selected():
                time.sleep(0.15)
                if still_selected() and not _click(context, box):
                    return False
        if action == "shop":
            context.run_task("ProduceShoppingEntry")
        elif action == "guidance" and profile is None:
            context.run_task("ProduceGuideEntry")
        return True
    except RouteError as error:
        logger.warning(f"HIF 选拔路线：{error}")
        return False


def lesson_handler(profile, day, action):
    from .produce.options import ProduceHIFChooseClassAuto, ProduceHIFChooseCourseAuto

    base = ProduceHIFChooseCourseAuto if action == "lesson" else ProduceHIFChooseClassAuto
    if profile is None:
        class QualifierAttribute(base):
            def _lesson_attribute(self, context, image, rows, event_text):
                if day is None and settings(context):
                    state = _state(context)
                    attr = state.get("chosen_attribute")
                    if state.get("action") == action and attr in ATTRIBUTES and state.get("day") in range(1, 21):
                        return attr
                return super()._lesson_attribute(context, image, rows, event_text)

        if action == "lesson":
            return QualifierAttribute()

        class QualifierClass(QualifierAttribute):
            @staticmethod
            def _strategy(context):
                # Use the selected idol's effect, independent of the main battle settings.
                node = context.get_node_data("ProduceChooseNIAEventFlag") or {}
                params = action_params(node.get("action", {}).get("param", {}).get("custom_action_param"))
                second = params.get("effect") in ("感性·集中", "理性·干劲", "非凡·全力")
                return {"lesson_attribute": "first", "lesson_option": 2 if second else 1}

            def _lesson_option(self, context, image, rows, option):
                plan = current_plan(context)
                state = _state(context) if plan else {}
                trouble = state.get("trouble_class", plan.change_class) if plan and state.get("action") == "class" else plan and plan.change_class
                if trouble and len(rows) == 3:
                    # This badge belongs to the third class choice only. Do not
                    # apply the rule to a course, outing, or generic event.
                    x, y, w, _ = map(int, rows[2][1])
                    roi = [max(0, x + w - 215), max(0, y - 40), min(225, 720 - max(0, x + w - 215)), 78]
                    if _ocr(context, image, roi, ["トラブル追加", "追加麻烦", "追加麻煩"]):
                        logger.info("HIF 选拔授业选择带麻烦标记的换牌项，保留体力")
                        return rows[2]
                    return None
                return super()._lesson_option(context, image, rows, option)

        return QualifierClass()

    class RouteLesson(base):
        @staticmethod
        def _attribute_order(context):
            return dict(zip(("first", "second", "third"), profile["lesson_attributes"]))

        def _lesson_attribute(self, context, image, rows, event_text):
            if action == "lesson":
                return super()._lesson_attribute(context, image, rows, event_text)
            return profile["class_attributes"][str(day)]

        def _lesson_option(self, context, image, rows, option):
            if action == "lesson":
                # Public lessons offer an effort/intensity selection. Its
                # semantics must be explicit in the route profile.
                return None
            effect = profile["class_effects"][str(day)]
            return preview_class_effect(context, image, rows, effect)

    return RouteLesson()


def selected_option(image, row):
    # Selected answers have a solid attribute-coloured fill; an unselected
    # answer has only coloured text over white/pale lavender.
    import numpy as np

    _, y, _, h = map(int, row[1])
    pixels = image[y + 8:y + h - 8, 200:570, :3].astype(np.int16)
    if pixels.size == 0:
        return False
    b, g, r = pixels[:, :, 0], pixels[:, :, 1], pixels[:, :, 2]
    masks = {"Vo": (r > 210) & (g < 120), "Da": (b > 210) & (r < 100),
             "Vi": (r > 220) & (g > 140) & (b < 100)}
    return float(masks[row[0]].mean()) > .65


def preview_class_effect(context, image, rows, effect):
    from .hif import read_hif_choices

    for row in rows:
        if context.tasker.stopping:
            return None
        image = _capture(context)
        current = read_hif_choices(context, image)
        if not current or current[0] != "option" or not all(_same_box(a[1], b[1]) for a, b in zip(rows, current[1])):
            return None
        if not selected_option(image, row):
            _click(context, row[1])
            time.sleep(.35)
        texts = []
        for _ in range(2):
            image = _capture(context)
            if not selected_option(image, row):
                return None
            words = _ocr(context, image, [100, 515, 560, 135], [".*"])
            texts.append("".join(_text(word.text) for word in words))
            time.sleep(.15)
        if all(f"{effect}関係のスキルカード" in text for text in texts):
            logger.info(f"HIF 授业：预览已确认 {effect} 奖励")
            return row
    return None


def options(context, argv):
    try:
        profile = active_profile(context)
        if profile is None and not default_route(context):
            return None
        from .hif import outing_header, read_hif_choice_kind
        from .produce.options import ProduceHIFChooseOutingAuto

        if profile is None:
            # The choice screen has no countdown. Resume from its own header, even
            # after reconnecting without the prior schedule's in-memory state.
            image = _capture(context)
            kind = read_hif_choice_kind(context, image)
            if kind in ("class", "course"):
                action = "class" if kind == "class" else "lesson"
                return lesson_handler(None, None, action).run(context, argv)
            if outing_header(context, image):
                from .outing import choose_outing

                plan = current_plan(context)
                state = _state(context) if plan else {}
                if plan and (state.get("prefer_sleep") if state.get("action") == "outing" else plan.route == "ss"):
                    choose_outing(context, image, prefer_sleep=True)
                elif plan and plan.route == "side":
                    choose_outing(context, image, prefer_free=True)
                else:
                    choose_outing(context, image)
                return True
            return None

        state = _state(context)
        day, action = state.get("day"), state.get("action")
        if type(day) is not int or not 1 <= day <= 20:
            raise RouteError("当前选项页缺少已读取的选拔日程")
        image = _capture(context)
        kind = read_hif_choice_kind(context, image)
        if action in ("class", "lesson") and kind == ("class" if action == "class" else "course"):
            return lesson_handler(profile, day, action).run(context, argv)
        if action == "outing" and outing_header(context, image):
            class RouteOuting(ProduceHIFChooseOutingAuto):
                @staticmethod
                def _strategy(context):
                    return {"outing_option": profile["outing_option"]}
            return RouteOuting().run(context, argv)
        raise RouteError(f"第 {day} 日行动 {action} 与当前选项页尚未对应")
    except RouteError as error:
        logger.warning(f"HIF 选拔路线：{error}")
        return False


ITEM_SLOTS = ([30, 744, 228, 228], [246, 744, 228, 228], [462, 744, 228, 228])
ITEM_NAME = r"(?:ポーチ\([赤緑黄]\)|(?:花|羽|リボン|メダル)?(?:ロボ|もじゃ|モジャ|インコ|うさぎ)(?:\([赤緑黄]\))?|花|羽|リボン|メダル)"


def item_name(text):
    # ロ and 口 have the same printed shape here; normalize only the known
    # robot suffix, then require a complete item title rather than body text.
    name = _text(text).replace("口ボ", "ロボ")
    return name if re.fullmatch(ITEM_NAME, name) else None


def item_custom_page(context, image):
    return reference_frame(image) and bool(_ocr(context, image, [230, 1035, 270, 85], ["実行する"]))


def selected_item(context, image):
    from .removal import selected_card_box_matches

    if not reference_frame(image):
        return None
    custom = item_custom_page(context, image)
    boxes = ([x, 772, w, h] for x, _, w, h in ITEM_SLOTS) if custom else ITEM_SLOTS
    slots = [i for i, box in enumerate(boxes) if selected_card_box_matches(image, box)]
    if len(slots) != 1:
        return None
    # Customization shows the old item above the new one; read only the new
    # item's title, not the old pouch or names mentioned in its effect.
    title_roi = [185, 475, 450, 55] if custom else [90, 375, 540, 75]
    names = {name for row in _ocr(context, image, title_roi, [".*"]) if (name := item_name(row.text))}
    return (next(iter(names)), slots[0]) if len(names) == 1 else None


def item_page(context, image):
    if not reference_frame(image):
        return False
    if item_custom_page(context, image):
        return bool(_ocr(context, image, [70, 660, 580, 75], ["カスタム後を選択してください"]) or selected_item(context, image))
    if not _ocr(context, image, [230, 1035, 270, 85], ["受け取る"]):
        return False
    return bool(_ocr(context, image, [70, 580, 580, 85], ["獲得するPアイテムを選択してください"]) or selected_item(context, image))


def item_profile(context):
    if settings(context):
        return {"items": {"pouch": ["ポーチ(黄)", "ポーチ(赤)", "ポーチ(緑)"],
                          "mascot": ["ロボ", "もじゃ", "インコ", "うさぎ"],
                          "decoration": ["花ロボ", "メダルもじゃ", "花", "メダル", "羽", "リボン"]}}
    return active_profile(context)


@AgentServer.custom_recognition("ProduceHIFSelectionItem")
class ProduceHIFSelectionItem(CustomRecognition):
    def analyze(self, context, argv):
        if item_profile(context) is not None and item_page(context, argv.image):
            return CustomRecognition.AnalyzeResult(box=[230, 1035, 270, 85], detail={"stage": "qualifier_item"})
        return None


def item_candidates(context, image):
    """Candidate names only: a body paragraph mentioning an item is not a button."""
    if not reference_frame(image):
        return []
    header = _ocr(context, image, [40, 350, 640, 410], [".*"])
    if not any(re.fullmatch(r"(?:カスタム)?Pアイテム(?:を)?(?:選択|獲得|カスタマイズ).*", _text(row.text)) for row in header):
        return []
    candidates = []
    for row in _ocr(context, image, [20, 540, 680, 530], [".*"]):
        name = _text(row.text)
        # Restrict to whole item names, without effect prose or description.
        if re.fullmatch(r"(?:ポーチ\([赤緑黄]\)|(?:花|羽|リボン|メダル)?(?:ロボ|もじゃ|モジャ|インコ|うさぎ)|花|羽|リボン|メダル)", name):
            candidates.append((name, list(map(int, row.box))))
    return candidates


def choose_item(candidates, profile):
    def policy_name(name):
        name = _text(name).replace("モジャ", "もじゃ")
        return name if name.startswith("ポーチ(") else re.sub(r"\([赤緑黄]\)$", "", name)
    names = [policy_name(name) for name, _ in candidates]
    if len(names) < 2 or len(set(names)) != len(names):
        return None
    if all(name.startswith("ポーチ(") for name in names):
        stage = "pouch"
    elif all(name in ("ロボ", "もじゃ", "モジャ", "インコ", "うさぎ") for name in names):
        stage = "mascot"
    elif all(name in ("花", "羽", "リボン", "メダル") or re.fullmatch(r"(?:花|羽|リボン|メダル)(?:ロボ|もじゃ|モジャ)", name) for name in names):
        stage = "decoration"
    else:
        return None
    for preference in profile["items"][stage]:
        matches = [candidate for candidate in candidates if policy_name(candidate[0]) == _text(preference)
                   or stage == "decoration" and policy_name(candidate[0]).startswith(preference)]
        if len(matches) == 1:
            return matches[0]
    return None


@AgentServer.custom_action("ProduceHIFSelectionItemAuto")
class ProduceHIFSelectionItemAuto(CustomAction):
    def run(self, context, argv):
        try:
            profile = item_profile(context)
            if profile is None:
                return False  # The outer route retains the original picker when disabled.
            candidates = []
            for index, box in enumerate(ITEM_SLOTS):
                if not item_page(context, _capture(context)) or not _click(context, box):
                    raise RouteError("P 道具选择页已变化")
                time.sleep(.3)
                first = selected_item(context, _capture(context))
                time.sleep(.15)
                second = selected_item(context, _capture(context))
                if not first or first != second or first[1] != index:
                    raise RouteError("未确认所选 P 道具的详情与位置")
                candidates.append((first[0], box))
            chosen = choose_item(candidates, profile)
            if not chosen:
                raise RouteError("本组 P 道具没有路线目标")
            if not _click(context, chosen[1]):
                return False
            time.sleep(.3)
            image = _capture(context)
            expected = (chosen[0], list(ITEM_SLOTS).index(chosen[1]))
            if selected_item(context, image) != expected or not item_page(context, image):
                raise RouteError("领取前 P 道具选择发生变化")
            logger.info(f"HIF 选拔 P 道具：{chosen[0]}")
            return _click(context, [230, 1035, 270, 85])
        except RouteError as error:
            logger.warning(f"HIF 选拔路线：{error}")
            return False
