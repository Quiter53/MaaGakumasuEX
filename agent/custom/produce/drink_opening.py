"""A bounded, fresh-run-only HIF opening. No generic ProduceEntry fallthrough."""

import re
import time
from dataclasses import dataclass

import numpy as np
from utils import logger
from custom import hif, owned_deck
from custom.params import action_params
from custom.scroll import scroll_list
from custom.ocr_text import compact_ocr
from custom.hif_build import rank_offers, current_plan
from maa.custom_action import CustomAction
from custom.hif_preview import white_ratio, selected_opening
from custom.frame_geometry import reference_frame
from custom.cultivation_hud import read_health, read_points
from custom.event_templates import HIF_TEMPLATES
from maa.agent.agent_server import AgentServer
from custom.hif_selection_route import read_progress, qualifier_task, read_activity_tiles
from custom.reco.settlement_dialogs import story_yes, story_dialog

from . import shared
from . import opening_items as items
from .events import ProduceChooseNIAEventAuto
from .rewards import ProduceChooseRewardAuto
from .lifecycle import _kanae_unavailable


class OpeningStop(RuntimeError):
    """Stop without inferring a failed roll from an observation failure."""


class UndatedReceipt(OpeningStop):
    """The target is legible, but its timing cannot authorize success."""


@dataclass(frozen=True)
class Screen:
    day: int
    box: tuple
    sp: bool | None = None
    dance: int | None = None


def lesson_stamp(context, image):
    """A post-lesson story can still have five days on the countdown."""
    if not reference_frame(image):
        return None
    health = read_health(context, image)
    points = read_points(context, image)
    return (*health, points) if health and points is not None else None


def dance_score(context, image):
    # The trainer badge can obscure a slash or another attribute. Only
    # read the two vertically separate numbers in the daily Dance tile.
    rows = hif._ocr(context, image, [300, 668, 136, 80], [".*"])
    pairs = [(compact_ocr(r.text), int(r.box[1]) + int(r.box[3]) // 2) for r in rows if r.score >= 0.93]
    current = [int(t) for t, y in pairs if 681 <= y <= 710 and re.fullmatch(r"\d{1,4}", t)]
    cap = [int(t.lstrip("/")) for t, y in pairs if 717 <= y <= 743 and re.fullmatch(r"/?\d{4}", t)]
    # The slash can lower confidence even on a clear four-digit cap.
    # A retry may only corroborate the same digits, never supply missing ones.
    if len(current) == 1 and not cap:
        lower = [row for row in rows if 717 <= row.box[1] + row.box[3] // 2 <= 743]
        if len(lower) == 1 and lower[0].score >= 0.85 and re.fullmatch(r"/\d{4}", value := compact_ocr(lower[0].text)):
            narrow = hif._ocr(context, image, [339, 712, 85, 35], [".*"])
            if len(narrow) == 1 and narrow[0].score >= 0.96 and compact_ocr(narrow[0].text) == value[1:]:
                cap = [int(value[1:])]
    if len(current) == len(cap) == 1 and 0 < current[0] <= cap[0] and 2000 <= cap[0] <= 5000:
        return current[0]
    return None


def gained(lesson, after):
    # On day 2 the main SP stat alone gives at least 60. Small support
    # increments cannot conclude this check, even on a later screenshot.
    return bool(
        lesson
        and after
        and lesson.day == 2
        and lesson.sp is True
        and lesson.dance is not None
        and after.day == 3
        and after.dance is not None
        and after.dance >= lesson.dance + 60
    )


def _dance_header(image):
    """Blue shoe and SP mark in the course badge replacing the countdown."""
    if not reference_frame(image) or white_ratio(image[30:135, 39:180]) < 0.40:
        return False
    b, g, r = image[:150, :190].astype(np.int16).transpose(2, 0, 1)
    blue = (b >= 157) & (g > 87) & (r < 170) & (b - r >= 67)
    return 0.10 < blue[61:138, 74:141].mean() < 0.60 and 0.045 < blue[98:137, 142:176].mean() < 0.65


def _parse_results(rows):
    results = []
    for row in rows:
        text = compact_ocr(row.text).rstrip("!。")
        # Japanese OCR can return the simplified glyph for 昇.
        match = re.fullmatch(r"(Vo|Da|Vi)\.?が(\d{1,3})上[昇异]した", text, re.IGNORECASE)
        if not match or row.score < 0.85:
            continue
        x, y, w, h = map(int, row.box)
        if not 300 <= x + w // 2 <= 425:
            continue
        results.append((match[1].lower(), int(match[2]), y + h // 2, (x, y, w, h)))
    return results


def _result_rows(context, image):
    if not _dance_header(image) or white_ratio(image[968:1110, 90:630]) < 0.58:
        return []
    rows = _parse_results(hif._ocr(context, image, [200, 970, 335, 135], [".*"]))
    if len(rows) >= 2:
        return rows
    # Some frames merge the blue shoe icon into the text. Retry without
    # the icon, keeping both lines from one reading. Never splice the ROIs.
    inner = _parse_results(hif._ocr(context, image, [244, 954, 301, 190], [".*"]))
    if any(a[0] == b[0] and a[1] != b[1] for a in rows for b in inner):
        return rows
    if len(inner) > len(rows):
        return inner
    if not any(row[0] == "da" for row in rows) and any(row[0] == "da" for row in inner):
        return inner
    return rows


def result_box(context, image):
    """Only a complete two-line result can advance the dialogue."""
    results = _result_rows(context, image)
    if len(results) != 2 or not 25 <= abs(results[0][2] - results[1][2]) <= 65:
        return None
    dance = [r for r in results if r[0] == "da" and r[1] >= 60]
    if len(dance) == 1 and any(r[0] in ("vo", "vi") and r[1] >= 20 for r in results):
        return dance[0][3]
    return None


def _raised_dance(context, image, before):
    """The first +60 is visible before the bonus ribbon on a full-width HUD."""
    rows = hif._ocr(context, image, [265, 752, 196, 189], [".*"])
    scores, ratios = [], []
    for row in rows:
        text = compact_ocr(row.text)
        x, y, w, h = map(int, row.box)
        mid = y + h // 2
        if abs(x + w // 2 - 360) > 48:
            continue
        if row.score >= 0.93 and 793 <= mid <= 860 and 24 <= h <= 66 and re.fullmatch(r"\d{2,4}", text):
            scores.append((int(text), mid))
        elif row.score >= 0.90 and 865 <= mid <= 931 and re.fullmatch(r"\d{1,3}(?:\.\d)?%", text):
            ratios.append(mid)
    return len(scores) == len(ratios) == 1 and scores[0][0] >= before + 60 and 48 <= ratios[0] - scores[0][1] <= 95


def gain_overlay(context, image, before=None):
    """Stop dating new receipts at the actual Da result, never at SELECT.

    This can only veto a success. Quitting still needs a later schedule,
    the measured Da increase, and a complete negative inventory.
    """
    if not _dance_header(image):
        return False
    if before is not None and _raised_dance(context, image, before):
        return True
    # The blue bonus banner scrolls horizontally before the final summary.
    b, g, r = image[965:1050, 250:470].astype(np.int16).transpose(2, 0, 1)
    if ((b >= 157) & (g > 87) & (r < 170) & (b - r >= 67)).mean() > 0.42:
        banner = hif._ocr(context, image, [0, 920, 720, 169], ["ボーナス"])
        if any(row.score >= 0.90 and "メータボーナス" in compact_ocr(row.text) for row in banner):
            return True
    # A legible primary gain alone can rule out a later hit, but can't
    # advance, declare failure, or authorize a retirement.
    return any(name == "da" and value >= 60 for name, value, *_ in _result_rows(context, image))


def _orange(image, box):
    x, y, w, h = box
    pixels = image[y : y + h, x : x + w, :3]
    if not pixels.size:
        return False
    b, g, r = pixels.transpose(2, 0, 1)
    return float(((r >= 220) & (g >= 80) & (g <= 190) & (b <= 130)).mean()) > 0.50


def menu_icon(image):
    """The three separate white bars beside the bag, not its open-menu X."""
    if not reference_frame(image):
        return None
    marks = (image[1170:1250, 623:682, :3].min(2) >= 235).sum(1)
    transitions = np.flatnonzero(np.diff(np.r_[False, marks >= 26, False]))
    stripes = [(int(t), int(b)) for t, b in zip(transitions[::2], transitions[1::2])]
    if len(stripes) != 3 or any(not 2 <= b - t <= 6 for t, b in stripes):
        return None
    if not all(10 <= b[0] - a[0] <= 16 for a, b in zip(stripes, stripes[1:])):
        return None
    return (633, 1191, 42, 42)


def retire_menu(context, image):
    if not reference_frame(image):
        return None
    rows = hif._ocr(context, image, [25, 868, 670, 294], [".*"])
    stop = items.exact_box(rows, "保存して中断", 995, 1040)
    retire = items.exact_box(rows, "リタイア", 1080, 1130)
    settings = items.exact_box(rows, "設定", 995, 1040)
    if stop and retire and settings and stop[0] < 160 and 385 < retire[0] < 485 and settings[0] > 525:
        return retire
    return None


def retire_confirm(context, image):
    """Require the distinct title, both warnings and the exact affirmative."""
    if not reference_frame(image) or not _orange(image, (396, 1130, 206, 58)):
        return None
    rows = hif._ocr(context, image, [21, 771, 678, 450], [".*"])
    title = items.exact_box(rows, "プロデュースリタイア確認", 790, 850)
    deletion = items.exact_box(rows, "進行中のプロデュースデータは削除されます", 899, 955)
    ap = items.exact_box(rows, "消費したAPは返却されません", 945, 1000)
    cancel = items.exact_box(rows, "キャンセル", 1120, 1195)
    commit = items.exact_box(rows, "リタイアする", 1120, 1195)
    if title and deletion and ap and cancel and commit and cancel[0] < 235 and 390 <= commit[0] <= 495 and abs(cancel[1] - commit[1]) < 12:
        return commit
    return None


def lesson_sp(context, image, rows, box):
    recognizer = ProduceChooseNIAEventAuto()
    recognizer.SP_TEMPLATE = HIF_TEMPLATES["SP"]
    recognizer.SP_TEMPLATE_PARAMS = {"threshold": 0.85}
    sp = recognizer._get_sp_course(context, image, hif.hif_course_sp_roi(image, rows, box))
    x, y, w, _ = map(int, box)
    costs = hif._ocr(context, image, [x + w - 59, y - 36, 69, 55], [".*"])
    values = [compact_ocr(row.text).replace("−", "-") for row in costs if row.score >= 0.90]
    if values == (["-8"] if sp else ["-6"]):
        return sp
    return None


def schedule_screen(context, image):
    """Only the first three days of qualifier 1 have meaning in this task."""
    if not reference_frame(image) or not menu_icon(image):
        return None
    progress = read_progress(context, image)
    if not progress or progress.exam != 1 or progress.day not in (1, 2, 3):
        return None
    if not hif._ocr(context, image, [155, 845, 396, 48], ["行動を選択してください", "请选择行动", "請選擇行動"]):
        return None
    if progress.day == 1:
        tiles = read_activity_tiles(context, image)
        if {"supply", "shop", "guidance"} <= tiles.keys():
            return Screen(1, tuple(tiles["supply"]))
        return None
    rows = hif.read_hif_events(context, image, "レッスン" if progress.day == 2 else "授業")
    if len(rows) != 3 or {row[0] for row in rows} != {"Vo", "Da", "Vi"}:
        return None
    box = next(tuple(int(v) for v in row[1]) for row in rows if row[0] == "Da")
    dance = dance_score(context, image)
    if progress.day == 3:
        return Screen(3, box, dance=dance)
    if (sp := lesson_sp(context, image, rows, box)) is not None:
        return Screen(2, box, sp, dance)
    return None


def setup_overrides(context):
    """Use saved supports and memories. No AP refill, auto-team, or resume."""
    difficulty = context.get_node_data("ProduceChooseDifficulty") or {}
    skip = "ProduceChooseIdolNext" in hif._next_targets(difficulty.get("next"))
    option = "ProduceChooseIdolNext" if skip else "ProduceChooseIdolFlag"
    return {
        "ProduceStart": {"enabled": True, "next": ["ProduceMainPage"]},
        "ProduceContinue": {"enabled": True, "next": []},
        "ProduceSkipPreparation": {"enabled": False},
        "ProduceMainPage": {"next": ["ProduceChooseScenario", "[JumpBack]ProduceLastPage", "[JumpBack]ProduceNextPage"]},
        "ProduceChooseScenario": {
            "recognition": {"param": {"template": ["produce/produce_mainpage_hif.png"]}},
            "next": ["ProduceChooseDifficulty"],
        },
        "ProduceChooseDifficulty": {"expected": "選抜", "next": ["ProduceLackAP", option]},
        "ProduceLackAP": {"enabled": True, "next": []},
        "ProduceLackAPRestore": {"enabled": False},
        "ProduceChooseIdolFlag": {"next": ["ProduceChooseIdolFirst"]},
        "ProduceChooseIdolFirst": {"next": ["ProduceChooseIdolFirstDecide"]},
        "ProduceChooseIdolFirstDecide": {"next": ["ProduceChooseIdol", "[JumpBack]ProduceChooseNextIdol"]},
        "ProduceChooseIdol": {"next": ["ProduceChooseSupport"]},
        "ProduceChooseIdolNext": {"next": ["ProduceChooseSupport"]},
        # Same rental-only path as "automatic support selection = off".
        "ProduceChooseSupport": {
            "action": {"param": {"target_offset": [0, -90, 0, 0]}},
            "next": ["ProduceChooseSupportCheckBox", "ProduceChooseSupportNext", "[JumpBack]ProduceDecide"],
        },
        "ProduceChooseSupportNext": {"next": ["ProduceChooseMemoryNext"]},
        "ProduceChooseMemory": {"enabled": False},
        "ProduceChooseMemoryNext": {"next": ["ProduceUseItem", "[JumpBack]ProduceDecide", "[JumpBack]ProduceNext"]},
        "ProduceUseItem": {"next": ["ProduceLauncher"]},
        "ProduceUseNote": {"enabled": False},
        "ProduceUsePt": {"enabled": False},
        "ProduceLauncher": {"next": []},
        "ProduceEntryFlag": {"next": []},
        "ProduceHIFSelectionStrategy": {"attach": {"mode": "score"}},
    }


def verify_launch(result):
    if not result or not result.status.succeeded or result.entry != "ProduceStart":
        return False
    path = [n.name for n in result.nodes if n and n.completed]
    required = [
        "ProduceStart",
        "ProduceMainPage",
        "ProduceChooseScenario",
        "ProduceChooseDifficulty",
        "ProduceChooseSupport",
        "ProduceChooseSupportNext",
        "ProduceChooseMemoryNext",
        "ProduceUseItem",
        "ProduceLauncher",
    ]
    return (
        bool(path)
        and path[-1] == "ProduceLauncher"
        and [name for name in path if name in required] == required
        and not {"ProduceContinue", "ProduceChooseContinue", "ProduceLackAP", "ProduceLackAPRestore", "ProduceEntry"}.intersection(path)
    )


def same_screen(left, right):
    return left and right and (left.day, left.sp, left.dance) == (right.day, right.sp, right.dance) and near(left.box, right.box)


def near(left, right):
    return bool(left and right and len(left) == len(right) == 4 and all(abs(a - b) <= 4 for a, b in zip(left, right)))


def stable_value(left, right):
    if isinstance(left, tuple) and isinstance(right, tuple):
        return near(left, right)
    return left is not None and left == right


_SPEAKERS = frozenset(
    (
        "ボーカルトレーナー",
        "ダンストレーナー",
        "ビジュアルトレーナー",
        "プロデューサー",
        "あさり",
        "咲季",
        "手毬",
        "ことね",
        "麻央",
        "莉波",
        "リーリヤ",
        "千奈",
        "清夏",
        "広",
        "星南",
        "美鈴",
        "佑芽",
        "燕",
    )
)


def event_dialogue(context, image, day):
    """Support results sometimes leave the last voiced line waiting for a tap."""
    from .hif_idol import IDOL_FILTERS

    speakers = hif._ocr(context, image, [31, 894, 312, 91], [".*"])
    names = []
    for row in speakers:
        x, y, w, h = map(int, row.box)
        name = compact_ocr(row.text)
        if row.score < 0.90 or not (42 <= x <= 95 and 904 <= y + h // 2 <= 969 and 16 <= h <= 43 and 12 <= w <= 276):
            continue
        if name in _SPEAKERS or name in IDOL_FILTERS:
            names.append((name, y + h // 2))
    if len(names) != 1:
        return None
    progress = read_progress(context, image)
    if not progress or progress.exam != 1 or progress.day not in {day - 1, day}:
        return None
    lines = []
    for row in hif._ocr(context, image, [52, 950, 618, 211], [".*"]):
        x, y, w, h = map(int, row.box)
        text = compact_ocr(row.text)
        if (
            row.score >= 0.90
            and 60 <= x <= 100
            and 45 <= y + h // 2 - names[0][1] <= 96
            and 16 <= h <= 46
            and 70 <= w <= 590
            and re.search(r"[ぁ-ゖ]", text)
        ):
            lines.append((x, y, w, h))
    return (f"dialogue_{names[0][0]}", lines[0]) if len(lines) == 1 else None


def advance(context, image, day):
    """Only progress a labelled interstitial or the verified Da course."""
    if day == 3 and (summary := result_box(context, image)):
        return "dance_result", summary
    if day == 3 and hif.read_hif_choice_kind(context, image) == "course":
        choice = hif.read_hif_choices(context, image)
        if choice:
            stage, rows = choice
            if stage == "option" and len(rows) == 3 and {r[0] for r in rows} == {"Da"}:
                return "dance_option", tuple(rows[0][1])
            if stage == "attribute" and len(rows) == 3 and {r[0] for r in rows} == {"Da", "Vo", "Vi"}:
                return "dance", tuple(next(r[1] for r in rows if r[0] == "Da"))
        return None
    rows = hif._ocr(context, image, [70, 990, 580, 263], [".*"])
    for label in ("TAPTONEXT", "TAPTOCONTINUE", "タップで次へ", "タップして次へ"):
        box = items.exact_box(rows, label)
        if box and 215 < box[0] + box[2] / 2 < 505:
            return "tap", box
    # 次へ appears on many unrelated screens, even the exchange page.
    # Require both a matching template and a heading for this phase.
    result = context.run_recognition("ProduceNext", image)
    if result and result.hit and result.best_result:
        box = tuple(result.best_result.box)
        if box[1] < 980 or not _orange(image, box):
            return None
        headings = hif._ocr(context, image, [0, 0, 720, 380], [".*"])
        labels = {"サポートイベント", "プロデュースイベント", "イベント結果", "Pアイテム獲得"}
        if day == 1:
            labels.update(("プロデュース開始", "プロデュース開始確認"))
        if day == 3:
            labels.update(("公開レッスン", "SP公開レッスン", "公開レッスン結果"))
        if any(items.exact_box(headings, label) for label in labels):
            return "next", box
    return event_dialogue(context, image, day)


class Opening:
    def __init__(self, context):
        self.context = context
        self.launched = False
        self.supplied = False
        self.entered = None
        self.entry_stamp = None
        self.obtained = False
        self.gain_seen = False
        self.selection = None

    def guard(self):
        if self.context.tasker.stopping:
            raise OpeningStop("收到停止请求")

    def frame(self):
        self.guard()
        image = self.context.tasker.controller.post_screencap().wait().get()
        if not reference_frame(image) or shared._detect_disconnect_screen(self.context, image):
            raise OpeningStop("截图尺寸、通信或登录状态异常")
        return image

    def click(self, box, delay=0.42):
        self.guard()
        if not box:
            raise OpeningStop("未确认可点击控件")
        x, y, w, h = map(int, box)
        if not self.context.tasker.controller.post_click(x + w // 2, y + h // 2).wait().succeeded:
            raise OpeningStop("控制器未完成点击")
        time.sleep(delay)
        self.guard()

    def stable(self, identify, label, attempts=8):
        previous = None
        for _ in range(attempts):
            image = self.frame()
            state = identify(self.context, image)
            if stable_value(state, previous):
                self.guard()
                return state
            previous = state
            time.sleep(0.24)
        raise OpeningStop(f"未连续确认{label}")

    @staticmethod
    def idle(context, image):
        # A missing recognition node is unknown. Neither condition permits
        # touching a saved run, including on an AP-shortage retry.
        active = context.run_recognition("ProduceContinue", image)
        if active and active.hit:
            raise OpeningStop("主页已有未完成培育，不接管或退出现有局")
        fresh = context.run_recognition("ProduceStart", image)
        return True if active is not None and fresh and fresh.hit else None

    def prepare(self):
        if not self.context.override_pipeline(setup_overrides(self.context)) or not qualifier_task(self.context):
            raise OpeningStop("HIF 选拔入口未确认")
        if _kanae_unavailable(self.context):
            raise OpeningStop("当前偶像不支持 HIF 选拔")
        self.stable(self.idle, "可新开培育的主页")
        self.guard()
        result = self.context.run_task("ProduceStart")
        self.launched = verify_launch(result)
        if not self.launched:
            raise OpeningStop("开局未完成，请检查 AP、偶像和已保存的支援／回忆编成")
        self.guard()

    def check_screen(self, wanted):
        frame = self.frame()
        if not same_screen(wanted, schedule_screen(self.context, frame)):
            raise OpeningStop("开局日程已变化，不沿用上次判定")
        return frame

    def inventory(self, screen):
        # Only called on a verified schedule. Do not try to close an unknown
        # overlay if something interrupts opening the drawer or switching tabs.
        bag = owned_deck.bag_box(self.context, self.check_screen(screen))
        if not bag:
            raise OpeningStop("未确认背包入口")
        self.click(bag)
        mode = self.stable(lambda c, im: "items" if items.item_panel(c, im) else "cards" if owned_deck.drawer_info(c, im) else None, "背包页面")
        if mode == "cards":
            self.click(self.stable(items.item_tab, "P 道具页签"))
        pages = []

        def move(forward):
            a, b = (805, 435) if forward else (435, 805)
            if not scroll_list(self.context, (600, a), (600, b)):
                raise OpeningStop("道具列表滑动失败")
            time.sleep(0.35)
            return self.stable(items.page, "P 道具列表")

        current = self.stable(items.page, "P 道具列表")
        for _ in range(5):
            if current.top or items.TARGET in current.titles:
                break
            current = move(False)
        for _ in range(6):
            pages.append(current)
            if items.TARGET in current.titles:
                break
            following = move(True)
            if current == following:
                # The last page must have an actual lower edge. A missed
                # drag on a clipped row does not qualify as a bottom.
                break
            if current.bottom:
                raise OpeningStop("道具列表边界与实际滚动不符")
            current = following
        else:
            raise OpeningStop("开局道具列表未读到底")
        result = items.classify(pages)
        logger.info(f"小饮料开局 · 持有 P 道具 {pages} · {result.value}")
        close = self.stable(lambda c, im: tuple(owned_deck.close_box(c, im)) if items.item_panel(c, im) else None, "背包关闭按钮")
        self.click(close)
        self.check_screen(screen)
        return result

    def retire(self, screen, reason):
        # The decision never survives a task restart, a day transition, or a
        # scene change. Absence before entering Da SP cannot authorize retire.
        no_sp = screen.day == 2 and screen.sp is False and not self.entered and reason == "normal"
        missed = not self.obtained and gained(self.entered, screen) and reason is items.ItemState.MISSING
        if not (self.launched and self.supplied and (no_sp or missed)):
            raise OpeningStop("本局不满足退局条件")
        self.check_screen(screen)
        time.sleep(0.24)
        self.click(menu_icon(self.check_screen(screen)))
        self.click(self.stable(retire_menu, "菜单中的リタイア"))
        button = self.stable(retire_confirm, "放弃确认框、删除与 AP 提示")
        self.guard()
        self.launched = False  # single submission, including after a timeout
        final = retire_confirm(self.context, self.frame())
        if not near(button, final):
            raise OpeningStop("放弃确认框已变化")
        self.click(final, delay=1)
        self.stable(self.idle, "退局后已回到可新开培育的主页", attempts=35)
        logger.info("小饮料开局 · 本局已放弃，确认回到主页")

    def receive(self, image):
        """Only a positive reward title can select a card or drink.

        A supply header/Receive template can also match the disabled button
        and the animation. Neither one alone is permission to submit.
        """
        reward = ProduceChooseRewardAuto()
        if not hif.read_hif_supply_receipt(self.context, image):
            return False
        kind = reward._reward_kind(self.context, image)
        if kind == "card":
            current, row = reward._wait_for_stable_cards(self.context)
            if not row or not hif.read_hif_supply_receipt(self.context, current):
                return False
            plan = current_plan(self.context)
            if not plan:
                raise OpeningStop("未确认开局选牌策略")
            ranked = rank_offers(self.context, plan, current, row)
            if (
                not ranked
                or ranked[0].action != "take"
                or not reward._select(self.context, ranked[1], ranked[0].reason, row, route_image=current)
            ):
                raise OpeningStop("首日支给奖励未确认")
        elif kind == "drink":
            current, state = reward._stable_drink_state(self.context, image)
            if state.get("aborted") or state.get("full") or not state.get("stable", True):
                raise OpeningStop("支给饮料栏状态未确认")
            if not hif.read_hif_supply_receipt(self.context, current) or reward._reward_kind(self.context, current) != "drink":
                return False
            index = min(state["reward"], default=0)
            self.click(reward.REWARD_SLOTS[index])
        else:
            return False
        button = self.stable(
            lambda c, im: tuple(box) if _orange(im, (265, 1065, 185, 50)) and (box := hif.read_hif_supply_receipt(c, im)) else None,
            "首日支给的领取按钮",
        )
        self.click(button, delay=0.7)
        return True

    @staticmethod
    def transition(context, image, day=1):
        # Never use the generic Click_1 / ProduceButton / Yes nodes here.
        dialog = story_dialog(context, image)
        if dialog:
            box = story_yes(context, image, dialog)
            return ("story", tuple(box)) if box else None
        skip = context.run_recognition("ProduceSkip", image)
        if skip and skip.hit and skip.best_result:
            return "skip", tuple(skip.best_result.box)
        return advance(context, image, day)

    def observe_item(self, image, day):
        if self.gain_seen or self.obtained:
            return False
        # The SR panel can disappear in less time than OCR of its title
        # and two effect lines takes. Save both frames before reading them.
        flash = items.event_panel(image)
        if not flash and not items.acquired(self.context, image):
            return False
        time.sleep(0.04 if flash else 0.12)
        second = self.frame()
        if day == 3:
            if gain_overlay(self.context, second, self.entered.dance):
                self.gain_seen = True
                return True
            if screen := schedule_screen(self.context, second):
                self.gain_seen = screen.day == 3
                return True
        if flash and not items.acquired(self.context, image):
            return False
        if not items.acquired(self.context, second):
            return True
        if day == 3:
            # A later story can show exactly the same item before its
            # timetable. Both frames must still show the first Da day.
            stamps = [read_progress(self.context, frame) for frame in (image, second)]
            if not all(stamp and stamp.exam == 1 and stamp.day == 2 for stamp in stamps):
                raise UndatedReceipt(f"已看到「{items.TARGET}」，未确认是第 2 日课前事件，保留本局")
            # The day only rolls over after all follow-up events. Verify
            # the pre-lesson HP and points even if the result was skipped.
            if self.entry_stamp is None or any(lesson_stamp(self.context, f) != self.entry_stamp for f in (image, second)):
                raise UndatedReceipt(f"已看到「{items.TARGET}」，体力或 P 点与进课前未能核对，保留本局")
        self.obtained = True
        return True

    def reach(self, day):
        """Handle only whitelisted scenes between positive day landmarks."""
        deadline = time.monotonic() + 130
        pending = None
        story_actions = 0
        selected, self.selection = self.selection, None
        preview_until = time.monotonic() + 5
        while time.monotonic() < deadline:
            image = self.frame()
            if selected and day == selected.day + 1 and time.monotonic() < preview_until:
                attr = "Da" if selected.sp is True else None
                if selected_opening(self.context, image, selected.day, selected.box, attr):
                    time.sleep(0.15)
                    image = self.frame()
                    if selected_opening(self.context, image, selected.day, selected.box, attr):
                        logger.info(f"小饮料开局 · 已复核第 {selected.day} 日选中预览，确认同一行动")
                        self.click(selected.box)
                        selected = pending = None
                        continue
            if day == 3 and self.entered and not self.gain_seen and gain_overlay(self.context, image, self.entered.dance):
                self.gain_seen = True
                logger.info("小饮料开局 · 已见蓝 SP 结算增量，停止接收新事件，等待日程复核")
            if screen := schedule_screen(self.context, image):
                if screen.day == day:
                    if day == 3:
                        self.gain_seen = True
                    time.sleep(0.22)
                    check = schedule_screen(self.context, self.frame())
                    if same_screen(screen, check) and (day != 3 or check.dance is not None):
                        return check
                elif screen.day not in (day - 1,):
                    raise OpeningStop("已离开预期的 HIF 开局日程")
                pending = None
            elif day == 2 and self.receive(image):
                pending = None
            elif self.observe_item(image, day):
                if day == 3 and self.entered and self.obtained:
                    return None
                pending = None
            elif transition := self.transition(self.context, image, day):
                if pending and pending[0] == transition[0] and near(transition[1], pending[1]):
                    if story_actions >= 16:
                        raise OpeningStop("开局剧情推进次数达到上限")
                    self.click(transition[1])
                    story_actions += 1
                    pending = None
                else:
                    pending = transition
            else:
                pending = None
            time.sleep(0.08 if day == 3 and not self.gain_seen else 0.25)
        raise OpeningStop(f"等待选拔第 {day} 日超时，保留当前画面")

    def play(self):
        self.prepare()
        first = self.reach(1)
        self.check_screen(first)
        self.click(first.box)
        self.selection = first
        self.supplied = True
        logger.info("小饮料开局 · 首日已选择差し入れ")
        lesson = self.reach(2)
        if lesson.sp is False:
            logger.info("小饮料开局 · 首次蓝课已确认为普通课，退局")
            self.retire(lesson, "normal")
            return False
        if lesson.sp is not True:
            raise OpeningStop("蓝 SP 状态未确认")
        if self.obtained or self.inventory(lesson) is items.ItemState.FOUND:
            return True
        logger.info("小饮料开局 · 已确认蓝 SP，进入课程并等待追加事件")
        self.entry_stamp = lesson_stamp(self.context, self.check_screen(lesson))
        self.click(lesson.box)
        self.selection = lesson
        self.entered = lesson
        after = self.reach(3)
        if self.obtained and not self.gain_seen:
            return True
        if not gained(lesson, after):
            raise OpeningStop("尚未确认蓝 SP 的属性增加")
        outcome = self.inventory(after)
        if outcome is items.ItemState.FOUND:
            # This also protects a good roll whose receipt was too short
            # to read. Day 3 alone cannot date the support event.
            raise OpeningStop(f"课后已持有「{items.TARGET}」，未确认加属性前取得，保留本局请核对")
        if outcome is not items.ItemState.MISSING:
            raise OpeningStop("持有 P 道具未完整读清，不放弃本局")
        self.retire(after, outcome)
        return False


@AgentServer.custom_action("ProduceDrinkOpening")
class ProduceDrinkOpening(CustomAction):
    def run(self, context, argv):
        args = action_params(getattr(argv, "custom_action_param", None))
        value = str(args.get("attempts", ""))
        if not re.fullmatch(r"[1-9][0-9]?", value):
            logger.error("刷小饮料开局 · 请设置 1 至 99 局")
            return False
        limit = int(value)
        for index in range(1, limit + 1):
            if context.tasker.stopping:
                return False
            logger.info(f"刷小饮料开局 · 第 {index}/{limit} 局，仅使用现有 AP")
            try:
                if Opening(context.clone()).play():
                    logger.success(f"刷小饮料开局 · 第 {index} 局已确认蓝 SP 和「{items.TARGET}」，本局交给你继续")
                    return True
            except OpeningStop as error:
                logger.warning(f"刷小饮料开局停止 · {error}")
                return False
        logger.warning(f"刷小饮料开局 · 已用完 {limit} 局，未达到目标")
        return False
