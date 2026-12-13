"""Scrollable overflow picker: identify every bottle and the current capacity.

Rows are anchored by their checkbox, never by row height or unique drink ID.
Scrollbar position converts visible row coordinates into stable list positions.
If ranking cannot finish, keep the current selection through the same dialog.
"""

import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass

import numpy as np
from utils import logger

from .drink_policy import TARGET_NAMES
from .drink_visual import match
from .frame_geometry import reference_frame

TOP, BOTTOM = 272, 1068
HEIGHT = BOTTOM - TOP


class RetryOverflow(Exception):
    pass


class UnclearAlignment(RetryOverflow):
    """A shorter pass can recover overlap without inventing row identity."""


def _runs(mask, gap=0):
    ends = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    result = []
    for a, b in zip(ends[::2], ends[1::2]):
        if result and a - result[-1][1] <= gap:
            result[-1] = (result[-1][0], int(b))
        else:
            result.append((int(a), int(b)))
    return result


@dataclass
class Bottle:
    id: str
    name: str
    position: float
    y: int
    selected: bool
    source: str = ""


@dataclass
class View:
    rows: list
    offset: float
    maximum: float
    top_edge: bool | None = None
    bottom_edge: bool | None = None
    scroll_geometry: tuple | None = None

    @property
    def at_top(self):
        return self.top_edge if self.top_edge is not None else self.offset <= 4

    @property
    def at_bottom(self):
        return self.bottom_edge if self.bottom_edge is not None else self.maximum - self.offset <= 4


def read_view(image):
    """Read the fixed list viewport, variable-height row anchors and bottle art."""
    if not reference_frame(image):
        raise RetryOverflow("饮料保留页尺寸尚未稳定")
    b, g, r = image[TOP:BOTTOM, 676:686, :3].transpose(2, 0, 1).astype(np.int16)
    thumb = (r > 80) & (r < 175) & (abs(r - g) < 15) & (abs(r - b) < 15)
    bars = [(a, b) for a, b in _runs(thumb.sum(axis=1) >= 2, gap=2) if b - a >= 80]
    geometry = None
    if len(bars) != 1:
        # Five short rows may fit without scrolling. Treat a missing scrollbar
        # as an unscrollable view; collect() still verifies both section titles,
        # all visible rows and the selection counter before any click.
        if bars:
            raise RetryOverflow("滚动条位置不唯一")
        offset = maximum = 0.0
        top_edge = bottom_edge = True
    else:
        start, end = bars[0]
        length = end - start
        offset = start * HEIGHT / length
        maximum = max(0.0, (HEIGHT - length) * HEIGHT / length)
        # The thumb and track share the same pixels. Their actual endpoints
        # remain meaningful when elastic scrolling changes the thumb length.
        track = (r > 80) & (r < 245) & (abs(r - g) < 15) & (abs(r - b) < 15)
        tracks = [(a, b) for a, b in _runs(track.sum(axis=1) >= 2, gap=2)
                  if a <= start and b >= end and b - a >= 80]
        if len(tracks) != 1:
            raise RetryOverflow("滚动条轨道端点未核实")
        track_start, track_end = tracks[0]
        geometry = (start, end, track_start, track_end)
        top_edge, bottom_edge = start - track_start <= 2, track_end - end <= 2
    rows = []
    for y, selected in checkboxes(image):
        item = match(image, [60, y - 43, 86, 86], refine_ambiguous=True)
        if item is None:
            raise RetryOverflow(f"饮料图标未核实（列表纵坐标 {y}）")
        rows.append(Bottle(item["id"], item["name"], y + offset, y, selected))
    if not rows:
        raise RetryOverflow("尚未看到完整饮料行")
    return View(rows, offset, maximum, top_edge, bottom_edge, geometry)


def checkboxes(image):
    """Read row selection independently of bottle identity."""
    if not reference_frame(image):
        raise RetryOverflow("饮料保留页尺寸尚未稳定")
    b, g, r = image[TOP:BOTTOM, 610:647, :3].transpose(2, 0, 1).astype(np.int16)
    orange = (r > 235) & (g > 80) & (g < 185) & (b < 85)
    # The emulator's unchecked square is RGB(198,203,206), not neutral
    # gray: the old strict <8 channel delta excluded its actual fill.
    grey = (r > 170) & (r < 225) & (abs(r - g) <= 15) & (abs(r - b) <= 15) & (abs(g - b) <= 15)
    rows = []
    # A white tick cuts through the colored square. Requiring 15 colored
    # pixels on EVERY scanline splits valid emulator checkboxes into pieces.
    # Follow the sides of the square, then verify its full 2-D footprint.
    colored = orange | grey
    for start, end in _runs(colored.sum(axis=1) >= 6, gap=3):
        if not 22 <= end - start <= 34:
            continue
        columns = np.flatnonzero(colored[start:end].sum(axis=0) >= 4)
        if not len(columns):
            continue
        width = int(columns[-1] - columns[0] + 1)
        if not 20 <= width <= 34 or colored[start:end].sum() < 0.40 * width * (end - start):
            continue
        y = TOP + (start + end) // 2
        if y - 43 < TOP or y + 43 >= BOTTOM:
            continue  # clipped icon: next scroll view
        rows.append((y, bool(orange[start:end].sum() > 100)))
    return rows


def same_view(a, b):
    return (
        abs(a.offset - b.offset) < 3
        and a.at_top == b.at_top and a.at_bottom == b.at_bottom
        and len(a.rows) == len(b.rows)
        and all(x.id == y.id and abs(x.position - y.position) < 3 and x.selected == y.selected for x, y in zip(a.rows, b.rows))
    )


def choose(bottles, targets, capacity):
    """Keep the verified capacity; preserve priorities and duplicate bottles."""

    def rank(row):
        return (0 if row.id in targets else 2) + (0 if row.source == "new" else 1)

    return sorted(bottles, key=lambda row: (rank(row), row.position))[:capacity]


class OverflowPicker:
    def __init__(self, context):
        self.context = context
        self.controller = context.tasker.controller
        self.confirm_attempts = 0

    def capture(self):
        if self.context.tasker.stopping:
            raise RetryOverflow("任务正在停止")
        image = self.controller.post_screencap().wait().get()
        if not self.context.run_recognition("ProduceKeepDrinkFlag", image).hit:
            raise RetryOverflow("已离开饮料保留页")
        return image

    def stable(self):
        before = None
        reason = "饮料列表仍在滚动"
        for _ in range(5):
            image = self.capture()
            try:
                current = read_view(image)
            except RetryOverflow as error:
                reason = str(error)
                before = None
                time.sleep(0.12)
                continue
            if before is not None and same_view(before, current):
                return image, current
            before = current
            time.sleep(0.12)
        raise RetryOverflow(reason + "，连续截图未稳定")

    def scroll(self, down):
        from .scroll import scroll_list

        self.capture()  # never swipe a page that has disappeared
        end_y = 1000 - getattr(self, "scroll_distance", 480) if down else 1000
        if not scroll_list(self.context, (650, 1000 if down else 500), (650, end_y)):
            raise RetryOverflow("饮料列表滑动未完成")
        time.sleep(0.15)
        return self.stable()

    def top(self):
        image, view = self.stable()
        for _ in range(10):
            if view.at_top:
                return image, view
            previous = view.offset
            image, view = self.scroll(False)
            if view.offset >= previous - 3:
                raise RetryOverflow("列表未滚回顶部")
        raise RetryOverflow("列表超出滚动预算")

    def headings(self, image, offset):
        detail = self.context.run_recognition(
            "ProduceOverflowHeadings",
            image,
            pipeline_override={
                "ProduceOverflowHeadings": {
                    "recognition": "OCR",
                    "roi": [48, TOP, 440, HEIGHT],
                    "expected": [
                        "受け取った.*ドリンク",
                        "手持ちの.*ドリンク",
                        "(?:新|已)?[获獲]得.*[饮飲]料",
                        "(?:持有|持有中|已持有).*?[饮飲]料",
                    ],
                    "threshold": 0.85,
                }
            },
        )
        headings = {}
        for result in detail.filtered_results if detail and detail.hit else []:
            text = re.sub(r"\s", "", result.text)
            kind = "owned" if ("手持ち" in text or "持有" in text) else "new"
            if kind in headings:
                raise RetryOverflow("分组标题不唯一")
            headings[kind] = float(result.box[1] + result.box[3] + offset)
        return headings

    @staticmethod
    def locate(rows, row):
        hits = [(i, other) for i, other in enumerate(rows) if abs(other.position - row.position) < 10]
        if len(hits) != 1 or hits[0][1].id != row.id:
            raise RetryOverflow("滚动后的饮料位置或身份不一致")
        return hits[0]

    @staticmethod
    def overlap_matches(view, next_view, offset):
        """Every fully visible row in the shared region must agree both ways."""
        for origin, target, shift in ((view, next_view, view.offset - offset),
                                      (next_view, view, offset - view.offset)):
            for row in origin.rows:
                y = row.y + shift
                if TOP + 43 <= y < BOTTOM - 43:
                    matches = [other for other in target.rows if abs(other.y - y) <= 3]
                    if len(matches) != 1 or matches[0].id != row.id:
                        return False
        return True

    @classmethod
    def row_offset(cls, view, next_view):
        candidates = []
        for old in view.rows:
            for new in next_view.rows:
                if old.id != new.id:
                    continue
                proposed = old.position - new.y
                if proposed <= view.offset + 3 or not cls.overlap_matches(view, next_view, proposed):
                    continue
                if not any(abs(proposed - value) <= 3 for value in candidates):
                    candidates.append(proposed)
        # A stationary list of three identical bottles with uneven spacing
        # can have exactly one *positive* translation (last row to first).
        # Include zero as a competing explanation until travel rules it out.
        stationary = (len(view.rows) == len(next_view.rows) and
                      all(a.id == b.id and abs(a.y - b.y) <= 3 for a, b in zip(view.rows, next_view.rows)))
        if stationary:
            candidates.append(view.offset)
        if view.scroll_geometry and next_view.scroll_geometry:
            start, end, top, bottom = view.scroll_geometry
            next_start, next_end, next_top, next_bottom = next_view.scroll_geometry
            length, next_length = end - start, next_end - next_start
            # Identical bottles can repeat every row. Use scrollbar travel to
            # distinguish those translations, but only while track and thumb
            # geometry agree (elastic thumb changes are not displacement).
            if (abs(length - next_length) <= 2 and abs(top - next_top) <= 2
                    and abs(bottom - next_bottom) <= 2 and length > 0):
                scale = HEIGHT / ((length + next_length) / 2)
                travel = ((next_start - next_top) - (start - top)) * scale
                uncertainty = 2 * scale + 3
                candidates = [value for value in candidates
                              if abs(value - view.offset - travel) <= uncertainty]
        if len(candidates) != 1 or candidates[0] <= view.offset + 3:
            raise UnclearAlignment("滚动后的实际行位移未唯一核实")
        return candidates[0]

    def scroll_aligned(self, image, view):
        """Align on a heading or the unique translation of the visible rows."""
        old_headings = self.headings(image, 0)
        next_image, next_view = self.scroll(True)
        new_headings = self.headings(next_image, 0)
        anchors = [view.offset + old_headings[key] - new_headings[key]
                   for key in old_headings.keys() & new_headings.keys()]
        if anchors:
            if max(anchors) - min(anchors) > 3:
                raise RetryOverflow("分组标题的实际位移不一致")
            offset = sum(anchors) / len(anchors)
            if not self.overlap_matches(view, next_view, offset):
                raise UnclearAlignment("分组标题位移与重叠饮料行不一致")
        else:
            offset = self.row_offset(view, next_view)
        if offset <= view.offset + 3:
            raise RetryOverflow("列表滚动没有推进")
        next_view.offset = offset
        for row in next_view.rows:
            row.position = row.y + offset
        return next_image, next_view

    def collect(self, require_initial=False):
        image, view = self.top()
        rows = []
        headings = {}
        last = float("-inf")
        for _ in range(12):
            if view.offset <= last + 3:
                raise RetryOverflow("列表滚动没有推进")
            last = view.offset
            for kind, position in self.headings(image, view.offset).items():
                if kind in headings and abs(headings[kind] - position) > 10:
                    raise RetryOverflow("分组标题滚动位置不一致")
                headings[kind] = position
            for row in view.rows:
                near = [r for r in rows if abs(r.position - row.position) < 10]
                if near:
                    if len(near) != 1 or near[0].id != row.id or near[0].selected != row.selected:
                        raise RetryOverflow("跨页饮料身份或勾选状态发生变化")
                else:
                    rows.append(row)
            if view.at_bottom:
                break
            image, view = self.scroll_aligned(image, view)
        else:
            raise RetryOverflow("未核实列表底部")
        if set(headings) != {"new", "owned"} or not headings["new"] < headings["owned"]:
            raise RetryOverflow("未核实新获得/已持有分组")
        rows.sort(key=lambda r: r.position)
        for row in rows:
            if row.position < headings["new"]:
                raise RetryOverflow("饮料行在分组标题之外")
            row.source = "owned" if row.position > headings["owned"] else "new"
        remaining = self.remaining(image)
        capacity = sum(row.selected for row in rows) + remaining
        if capacity not in (3, 4):
            raise RetryOverflow(f"持有上限未核实：已选{sum(row.selected for row in rows)}，剩余可选{remaining}")
        if getattr(self, "capacity", capacity) != capacity:
            raise RetryOverflow("选择过程中饮料持有上限发生变化")
        self.capacity = capacity
        if not capacity < len(rows) <= 12 or not 1 <= sum(r.source == "owned" for r in rows) <= capacity:
            raise RetryOverflow(
                f"完整候选数量未核实：共{len(rows)}瓶，"
                f"新获得{sum(r.source == 'new' for r in rows)}瓶，"
                f"已持有{sum(r.source == 'owned' for r in rows)}瓶"
            )
        if require_initial and remaining:
            # A retry after a partially applied selection is allowed: all rows
            # were independently identified; selection state is not identity.
            logger.info(f"饮料保留：当前未勾满{capacity}瓶，按完整候选重新规划")
        return rows, image, view

    def toggle(self, row, wanted):
        def visible(view):
            # No scrolling occurs inside this operation. Re-check the current
            # screen coordinate and identity rather than the elastic thumb's
            # estimated absolute offset.
            hits = [live for live in view.rows if live.id == row.id and abs(live.y - row.y) < 3]
            if len(hits) != 1:
                raise RetryOverflow("点击前饮料行的位置或身份发生变化")
            return hits[0]

        for _ in range(3):
            image, view = self.stable()
            live = visible(view)
            if live.selected == wanted:
                return
            if self.context.tasker.stopping:
                raise RetryOverflow("任务正在停止")
            self.controller.post_click(630, live.y).wait()
            time.sleep(0.15)
        _, view = self.stable()
        if visible(view).selected != wanted:
            raise RetryOverflow("勾选未生效，保留当前页面重试")

    def apply_pass(self, all_rows, wanted, select):
        image, view = self.top()
        last = float("-inf")
        seen = set()
        for _ in range(12):
            if view.offset <= last + 3:
                raise RetryOverflow("调整勾选时滚动没有推进")
            last = view.offset
            for row in view.rows:
                i, _ = self.locate(all_rows, row)
                seen.add(i)
                desired = i in wanted
                if desired == select and row.selected != desired:
                    self.toggle(row, desired)
            if len(seen) == len(all_rows) or view.at_bottom:
                break
            image, view = self.scroll_aligned(image, view)
        else:
            raise RetryOverflow("调整勾选未到列表底部")
        if len(seen) != len(all_rows):
            raise RetryOverflow("调整勾选时有候选未核实")

    def remaining(self, image):
        detail = self.context.run_recognition(
            "ProduceOverflowRemaining",
            image,
            pipeline_override={
                "ProduceOverflowRemaining": {
                    "recognition": "OCR",
                    "roi": [250, 1185, 245, 50],
                    "expected": ["あと\\s*[0-4]\\s*個選択", "(?:还|還|剩).*?[0-4].*?(?:选|選)",
                                 "(?:还|還|剩).*?(?:选|選).*?[0-4]"],
                    "threshold": 0.85,
                }
            },
        )
        values = set()
        for row in detail.filtered_results if detail and detail.hit else []:
            text = re.sub(r"\s", "", unicodedata.normalize("NFKC", row.text))
            found = re.fullmatch(r"あと([0-4])個選択", text) or re.fullmatch(
                r"(?:还|還|剩(?:余|餘)?)(?:可|需|能)?(?:选择|選擇)?([0-4])(?:个|個)?(?:(?:待|需)?(?:选择|選擇))?", text
            )
            if found:
                values.add(int(found[1]))
        if len(values) != 1:
            raise RetryOverflow("剩余可选饮料数量未唯一核实")
        return values.pop()

    def zero_remaining(self, image):
        return self.remaining(image) == 0

    def confirm(self, image):
        """Submit the current selection, then observe two frames off the dialog."""
        if self.context.tasker.stopping:
            return False
        if not reference_frame(image) or not self.context.run_recognition("ProduceKeepDrinkFlag", image).hit:
            raise RetryOverflow("确认前已不在饮料保留页")
        button = self.context.run_recognition("ProduceDrinkNoButton", image)
        if not button or not button.hit or not button.best_result:
            raise RetryOverflow("保留按钮未核实")
        x, y, w, h = button.best_result.box
        if not (w > 0 and h > 0 and 200 <= x + w // 2 <= 520 and 1100 <= y + h // 2 <= 1200):
            raise RetryOverflow("保留按钮位置不在弹窗底部")
        if self.context.tasker.stopping or self.confirm_attempts >= 2:
            return False
        self.confirm_attempts += 1
        self.controller.post_click(x + w // 2, y + h // 2).wait()
        absent = 0
        for _ in range(10):
            if self.context.tasker.stopping:
                return False
            time.sleep(0.2)
            frame = self.controller.post_screencap().wait().get()
            # A failed/black capture cannot prove the dialog has closed.
            valid = reference_frame(frame) and np.ptp(frame[:, :, :3]) > 20
            absent = absent + 1 if valid and not self.context.run_recognition("ProduceKeepDrinkFlag", frame).hit else 0
            if absent >= 2:
                logger.success("饮料保留：已提交并离开上限选择页")
                return True
        raise RetryOverflow("提交保留后页面尚未退出")

    def keep_current(self):
        """Fallback without bottle ranking: retain ticks, fill known vacancies."""
        from .scroll import scroll_list

        logger.info("饮料保留：改为保留当前勾选")
        image = self.capture()
        # Usually the game has already selected all owned bottles. Read the
        # counter only to repair a partial selection, not to gate confirmation.
        try:
            remaining = self.remaining(image)
        except RetryOverflow:
            remaining = None
        scan_down = False
        for _ in range(8):
            if not remaining:
                break
            ticks = checkboxes(image)
            unchecked = [y for y, selected in ticks if not selected]
            if unchecked:
                if self.context.tasker.stopping:
                    return False
                self.controller.post_click(630, unchecked[0]).wait()
                for _ in range(5):
                    time.sleep(0.12)
                    image = self.capture()
                    after = self.remaining(image)
                    if after == remaining - 1:
                        remaining = after
                        break
                else:
                    raise RetryOverflow("补选饮料后剩余名额未减少")
            else:
                # The only vacancy may be below a fully checked first page.
                # Search back to the top, then reverse once. A repeated page
                # cannot prove the end just because its bottles look alike.
                self.capture()
                start, end = ((650, 1000), (650, 500)) if scan_down else ((650, 500), (650, 1000))
                if not scroll_list(self.context, start, end):
                    raise RetryOverflow("补选饮料时列表未移动")
                time.sleep(0.15)
                image = self.capture()
                after = checkboxes(image)
                if len(ticks) == len(after) and all(abs(a - b) <= 3 and x == y for (a, x), (b, y) in zip(ticks, after)):
                    if scan_down:
                        raise RetryOverflow("补选饮料时列表未再推进")
                    scan_down = True
        if remaining:
            raise RetryOverflow("尚有空位且未找到可补选饮料")
        for _ in range(2 - self.confirm_attempts):
            try:
                return self.confirm(image)
            except RetryOverflow:
                if self.confirm_attempts == 0 or self.confirm_attempts >= 2:
                    raise
                image = self.capture()
        return False

    def run(self):
        logger.info("饮料保留：进入上限选择页，开始核实候选")
        rows, image, _ = self.collect(require_initial=True)
        chosen = choose(rows, set(TARGET_NAMES), self.capacity)
        # The same inventory can be represented by different copies across
        # the two headings. Keep the existing ticks if counts already match.
        current = [row for row in rows if row.selected]
        if Counter(row.id for row in current) == Counter(row.id for row in chosen):
            chosen = current
        wanted = {i for i, r in enumerate(rows) if any(r is c for c in chosen)}
        logger.info(
            "饮料保留：完整识别 "
            + str(len(rows))
            + " 瓶；计划保留 "
            + "/".join(("新获得" if r.source == "new" else "已持有") + ":" + r.name for r in chosen)
        )
        # Free slots before selecting. Never assume a failed click succeeded.
        if any(r.selected and i not in wanted for i, r in enumerate(rows)):
            self.apply_pass(rows, wanted, False)
        if any(not r.selected and i in wanted for i, r in enumerate(rows)):
            self.apply_pass(rows, wanted, True)
        changed = any(row.selected != (i in wanted) for i, row in enumerate(rows))
        final = rows
        if changed:
            final, image, _ = self.collect()
        if len(final) != len(rows):
            raise RetryOverflow("确认前候选数量变化")
        selected = set()
        for row in final:
            i, original = self.locate(rows, row)
            if original.source != row.source:
                raise RetryOverflow("确认前饮料分组变化")
            if row.selected:
                selected.add(i)
        if selected != wanted or len(selected) != self.capacity or not self.zero_remaining(image):
            raise RetryOverflow(f"最终{self.capacity}瓶勾选或剩余名额未核实，不提交")
        return self.confirm(image)


def handle_overflow(context):
    picker = OverflowPicker(context)
    try:
        return picker.run()
    except RetryOverflow as error:
        logger.warning("饮料保留：" + str(error))
    if context.tasker.stopping:
        return False
    try:
        if picker.keep_current():
            return True
    except RetryOverflow as error:
        logger.warning("饮料保留：" + str(error))
    if not context.tasker.stopping:
        logger.error("饮料保留按钮未完成提交，停止任务并保留当前页面")
        context.tasker.post_stop()
    return False
