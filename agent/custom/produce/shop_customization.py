"""Bounded customization transactions, called between healing and drinks."""

import time

from utils import logger
from custom import customization as vision
from custom.removal import selected_card_box_matches
from custom.deck_scan import same_deck_view, deck_scroll_distance, normalize_deck_boxes
from custom.owned_deck import RowCounts
from custom.card_visual import normalize_card_name
from custom.frame_geometry import reference_frame
from custom.square_identity import match
from custom.strategy_result import report

from . import shared


def customization_grid(image, boxes, guidance):
    """Keep detector coordinates. Guidance has larger tiles than the shop list."""
    large = []
    if guidance:
        for box in boxes:
            x, y, width, height = map(int, box)
            if not (128 <= width <= 152 and 128 <= height <= 152 and abs(width - height) <= 12
                    and 32 <= x and x + width <= 688 and 560 <= y and y + height <= 998):
                continue
            if not any(abs(x - other[0]) <= 12 and abs(y - other[1]) <= 12 for other in large):
                large.append([x, y, width, height])
    if large:
        # The four column centres are 120, 280, 440 and 600. A wide detection
        # spanning two rows is not a tile. Never fill holes from the pitch.
        tiles, pitch = large, 160
    else:
        tiles, pitch = normalize_deck_boxes(image, boxes, top=560, bottom=1050), 146
    rows = []
    for box in sorted(tiles, key=lambda b: b[1]):
        if not rows or abs(rows[-1][0][1] - box[1]) >= 10:
            rows.append([])
        rows[-1].append(box)
    for row in rows:
        row.sort(key=lambda box: box[0])
    if not rows or any(len(row) != 4 for row in rows[:-1]) or len(rows[-1]) > 4:
        raise InterruptedError("自定义牌库未完整识别，行内卡数不足")
    if any(abs(b[0] + b[2] / 2 - (360 + (i - 1.5) * pitch)) > 16 for row in rows for i, b in enumerate(row)):
        raise InterruptedError("自定义牌库列位置不一致")
    if any(abs(b[0][1] - a[0][1] - pitch) > 15 for a, b in zip(rows, rows[1:])):
        raise InterruptedError("自定义牌库行间距异常")
    return rows


class CustomizationSession:
    MAX_PAGES = 12

    def __init__(self, context, shop, *, recovery=False):
        self.context, self.shop = context, shop
        self.deadline = time.monotonic() + 180
        self.rules = [] if recovery else vision.targets(context)
        self.by_name = {t["key"]: t for t in self.rules}
        self.reported_capped = set()
        self.finished = False
        self.awaiting_refresh = False
        self.last_menu = None
        self.guidance = False
        self.balance = None
        self.balance_frame = None
        self.balance_pending = False
        self.jobs = None
        self.scan_incomplete = False
        self.deferred_menu = None

    def read_page(self, image):
        if self.guidance:
            return vision.read_page(self.context, image, guidance=True)
        return vision.read_page(self.context, image)

    def capture(self):
        if self.context.tasker.stopping:
            raise InterruptedError("任务已停止")
        if time.monotonic() >= self.deadline:
            raise InterruptedError("自定义观察超过时间上限")
        image = self.context.tasker.controller.post_screencap().wait().get()
        if shared._detect_disconnect_screen(self.context, image):
            self.shop._disconnect_detected = True
            raise InterruptedError("连接中断")
        return image

    def click(self, box):
        if not box or self.context.tasker.stopping:
            raise InterruptedError("按钮未确认")
        x, y, w, h = map(int, box)
        self.context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()
        time.sleep(0.25)

    def stable(self, stage=None, name=None, *, card_box=None, option_index=None):
        previous = None
        for _ in range(12 if self.guidance else 5):
            image = self.capture()
            page = self.read_page(image)
            # A stable old selection can linger while the new card/option
            # animates in. Wait for the requested state without clicking again.
            if self.guidance and page:
                if page["stage"] == "list" and not page.get("guidance"):
                    page = None
                elif card_box is not None and not selected_card_box_matches(image, card_box):
                    page = None
                elif option_index is not None:
                    options = page.get("options", [])
                    if option_index >= len(options) or not options[option_index]["selected"]:
                        page = None
            if page and (stage is None or page["stage"] == stage) and (name is None or page["name"] == name):
                signature = {k: v for k, v in page.items() if k not in ("back", "open", "execute")}
                if signature == previous:
                    return image, page
                previous = signature
            else:
                previous = None
            time.sleep(0.15)
        expected = {"list": "选卡列表", "menu": "卡牌菜单"}.get(stage, "列表或菜单")
        raise InterruptedError(f"自定义页面未稳定，等待{expected}")

    def grid(self):
        image, page = self.stable("list")
        detail = self.context.run_recognition("ProduceRecognitionCards", image)
        boxes = [list(r.box) for r in (detail.all_results or [])] if detail else []
        rows = customization_grid(image, boxes, self.guidance)
        grouped = []
        for row in rows:
            group = []
            for box in row:
                x, y, w, h = box
                art = match(image, box)
                cx, cy = round(x + w / 2), round(y + h / 2)
                group.append(dict(
                    box=box,
                    name_key=normalize_card_name(art["name"]) if art else None,
                    pixels=image[cy - 32 : cy + 32, cx - 32 : cx + 32, :3].copy(),
                ))
            grouped.append(group)
        badges = vision.rows(self.context, image, [60, 560, 600, 490])
        for group in grouped:
            for cell in group:
                x, y, w, h = cell["box"]
                cell["customized"] = any(
                    vision.text(row) == "カスタマイズ済"
                    and x <= row.box[0] + row.box[2] / 2 <= x + w
                    and y <= row.box[1] + row.box[3] / 2 <= y + h
                    for row in badges
                )
        return image, page, grouped

    def scroll(self, forward, current):
        from custom.scroll import scroll_list

        if self.context.tasker.stopping:
            raise InterruptedError
        boxes = [cell["box"] for row in current[2] for cell in row]
        if self.guidance and boxes and all(b[2] >= 128 for b in boxes):
            # Drag within the actual list, above the quota and action buttons.
            # Two complete rows advance by one, keeping one row for stitching.
            distance = max(60, min(160, max(b[1] for b in boxes) - 635))
            start, end = (912, 912 - distance) if forward else (650, 650 + distance)
        else:
            distance = deck_scroll_distance(boxes, top=560, overlap=True)
            start, end = (1035, 1035 - distance) if forward else (580, 580 + distance)
        # Keep a complete overlap row. Releasing a fast drag immediately lets
        # Unity inertia skip that row even when the requested distance is small.
        if not scroll_list(self.context, (665, start), (665, end)):
            raise InterruptedError("自定义牌库滑动未完成")
        time.sleep(0.35)

    def rewind(self):
        current = self.grid()
        stationary = 0
        for _ in range(self.MAX_PAGES):
            thumb = vision.scrollbar(current[0])
            if thumb is not None and thumb[0] <= 580:
                return current
            self.scroll(False, current)
            following = self.grid()
            stationary = stationary + 1 if self.same_view(current, following) else 0
            current = following
            if stationary >= 2:
                thumb = vision.scrollbar(current[0])
                if thumb is None or thumb[0] <= 580:
                    return current
                raise InterruptedError("自定义牌库尚未回到顶部")
        raise InterruptedError("自定义牌库顶部未确认")

    @staticmethod
    def same_view(first, second):
        return same_deck_view(
            first[0], second[0], [c["box"] for row in first[2] for c in row], [c["box"] for row in second[2] for c in row], top=560
        )

    def open_card(self, cell):
        self.click(cell["box"])
        image, page = self.stable("list", card_box=cell["box"])
        if not selected_card_box_matches(image, cell["box"]):
            raise InterruptedError("选中卡牌位置未确认")
        if cell["name_key"] and page["name"] and cell["name_key"] != page["name"]:
            raise InterruptedError("卡图与卡名不一致")
        if not page["name"]:
            raise InterruptedError("选中卡名称未确认")
        if page["name"] not in self.by_name or not page["upgraded"]:
            return page, None
        if page.get("capped"):
            if page["name"] not in self.reported_capped:
                logger.info(f"{self.by_name[page['name']]['name']}已达自定义上限，跳过")
                self.reported_capped.add(page["name"])
            return page, None
        if page.get("open_enabled") is not True:
            raise InterruptedError("自定义入口未启用，不点击灰色按钮")
        self.click(page["open"])
        _, menu = self.stable("menu", page["name"])
        return page, menu

    def scan(self, wanted=None):
        current = self.rewind()
        tracker = RowCounts(None, self.by_name, row_match=vision.same_card_row)
        stationary = 0
        for _ in range(self.MAX_PAGES):
            image, _, groups = current
            for group in groups:
                for cell in group:
                    if cell.get("customized"):
                        continue
                    if cell["name_key"] and cell["name_key"] not in (self.by_name if wanted is None else {wanted}):
                        continue
                    try:
                        page, menu = self.open_card(cell)
                    except InterruptedError as error:
                        # Unknown artwork may be an unrelated or disabled card.
                        # It cannot authorize spending, but must not invalidate
                        # the other positively identified jobs in this scan.
                        if cell["name_key"] is not None or str(error) != "选中卡名称未确认":
                            raise
                        self.scan_incomplete = True
                        logger.debug("自定义跳过未能确认名称的卡牌；不据此安排付费刷新")
                        continue
                    cell["name_key"] = page["name"]
                    if menu is None:
                        continue
                    if wanted is not None and menu["name"] != wanted:
                        self.click(menu["back"])
                        self.stable("list")
                        continue
                    target = self.by_name[menu["name"]]
                    status, index = vision.next_purchase(target, menu, 10**9)
                    if status == "unknown":
                        raise InterruptedError("卡牌自定义次数未核实")
                    if status == "buy":
                        if wanted is not None:
                            return target, menu
                        cell["work"] = dict(target=target, menu=menu)
                    self.click(menu["back"])
                    self.stable("list")
            tracker.add(groups)
            if not tracker.valid:
                raise InterruptedError("牌库翻页重叠未确认")
            thumb = vision.scrollbar(image)
            if thumb is not None and thumb[1] >= 1030:
                if wanted is not None:
                    return None
                jobs = [cell["work"] for row in tracker.rows for cell in row if cell.get("work")]
                order = {t["key"]: i for i, t in enumerate(self.rules)}
                return sorted(jobs, key=lambda job: order[job["target"]["key"]])
            self.scroll(True, current)
            following = self.grid()
            stationary = stationary + 1 if self.same_view(current, following) else 0
            if stationary >= 2:
                if wanted is not None:
                    return None
                jobs = [cell["work"] for row in tracker.rows for cell in row if cell.get("work")]
                order = {t["key"]: i for i, t in enumerate(self.rules)}
                return sorted(jobs, key=lambda job: order[job["target"]["key"]])
            current = following
        raise InterruptedError("自定义牌库扫描达到上限")

    def leave(self):
        """Only use the two customization-specific back controls."""
        for _ in range(5):
            if self.context.tasker.stopping:
                return None
            image = self.context.tasker.controller.post_screencap().wait().get()
            if shared._detect_disconnect_screen(self.context, image):
                self.shop._disconnect_detected = True
                return None
            page = self.read_page(image)
            if page:
                try:
                    self.click(page["back"])
                except InterruptedError:
                    return None
            elif self.shop._is_shop_scene(self.context, image):
                return self.shop._wait_shop_ready(self.context)
            else:
                time.sleep(0.25)
        return None

    def purchase(self, target, menu):
        image, menu = self.stable("menu", target["key"])
        # Shop menus obscure the HUD. Carry the last verified shop balance
        # through this card's options; guidance keeps its separate reader.
        points = self.shop._recognize_points(self.context, image) if self.guidance else self.balance
        status, index = vision.next_purchase(target, menu, points)
        if status != "buy":
            return status
        option = menu["options"][index]
        logger.info(f"开始自定义：{target['name']}，选项 {index + 1}")
        self.click(option["box"])
        image, selected = self.stable("menu", target["key"], option_index=index)
        current_points = self.shop._recognize_points(self.context, image) if self.guidance else self.balance
        if (
            vision.next_purchase(target, selected, current_points) != ("buy", index)
            or current_points != points
            or selected["total"] != menu["total"]
            or [o["remaining"] for o in selected["options"]] != [o["remaining"] for o in menu["options"]]
            or not selected["options"][index]["selected"]
            or sum(o["selected"] for o in selected["options"]) != 1
        ):
            raise InterruptedError("自定义预览未确认")
        # Persist before input: an unconfirmed receipt never triggers a retry.
        self.shop._visit_state(self.context, custom_pending=True, custom_blocked=True)
        self.click(selected["execute"])
        seen_receipt = False
        confirmed = 0
        skip_count = 0
        for _ in range(12):
            image = self.capture()
            toast = vision.receipt(self.context, image, target["key"])
            if toast:
                seen_receipt = True
                self.click([20, 20, 5, 5])
                continue
            page = self.read_page(image)
            decremented = vision.purchase_progress(menu, page, index)
            returned = page is None and self.shop._is_shop_scene(self.context, image)
            expected = points - option["price"]
            # Exact named option progress proves the operation inside a menu.
            # Read actual currency only on the unobscured shop after returning.
            after = self.shop._recognize_points(self.context, image) if self.guidance or returned else None
            valid = (
                (after == expected and (decremented or (seen_receipt and returned)))
                if self.guidance
                else (decremented or (seen_receipt and returned and after == expected))
            )
            confirmed = confirmed + 1 if valid else 0
            if confirmed >= 2:
                self.balance = expected
                self.balance_pending = not self.guidance and not returned
                if not self.balance_pending:
                    self.shop._visit_state(self.context, custom_pending=False, custom_blocked=False)
                self.last_menu = page if decremented else None
                if self.balance_pending:
                    report("自定义", "待确认", f"{target['name']} 选项 {index + 1} 效果已确认，回商店核对扣款")
                else:
                    report("自定义", "成功", f"{target['name']} 选项 {index + 1} 已核对效果和扣款，剩余 {after} P")
                return "bought"
            # Same neutral corner used for shop acquisition/reveal animations.
            # Only this submitted transaction owns the taps; never tap menus,
            # the returned shop, stopped/disconnected or invalid-size frames.
            if page is None and not returned and reference_frame(image) and skip_count < 3:
                self.click([20, 20, 5, 5])
                skip_count += 1
            time.sleep(0.3)
        raise InterruptedError("自定义扣款结果未确认")

    def customize_card(self, target, menu):
        """Finish this physical card before leaving its menu; quota counts cards."""
        bought = False
        for _ in range(target["spec"]["max"] + 1):
            status, _ = vision.next_purchase(target, menu, 10**9)
            if status in ("done", "capped"):
                return "bought" if bought else status
            if status != "buy":
                raise InterruptedError("卡牌自定义进度未确认")
            self.last_menu = None
            outcome = self.purchase(target, menu)
            if outcome != "bought":
                if outcome == "unknown":
                    raise InterruptedError("卡牌自定义价格或进度未确认")
                return outcome
            bought = True
            # Do not leave/reselect between options. The first operation takes
            # one card slot; subsequent operations on this card take no slots.
            if self.last_menu is None:
                # A named receipt plus exact debit may return directly to the
                # shop. Advance only the confirmed option, not an imagined UI.
                # If this fulfills the target, there is no reason to reopen it.
                from copy import deepcopy

                advanced = deepcopy(menu)
                _, index = vision.next_purchase(target, menu, 10**9)
                advanced["total"] -= 1
                advanced["options"][index]["remaining"] -= 1
                for option, spec in zip(advanced["options"], target["spec"]["options"]):
                    used = len(spec["costs"]) - option["remaining"]
                    option["price"] = spec["costs"][used] if used < len(spec["costs"]) else None
                status, _ = vision.next_purchase(target, advanced, 10**9)
                if status in ("done", "capped"):
                    return "bought"
                if self.guidance:
                    raise InterruptedError("特别指导自定义后未返回菜单")
                image = self.leave()
                if image is None:
                    raise InterruptedError("自定义返回商店未确认")
                self.confirm_shop_balance(image)
                self.deferred_menu = advanced
                return "deferred"
            else:
                menu = self.last_menu
        raise InterruptedError("单卡自定义次数超过上限")

    def budget_end(self):
        self.finished = True
        logger.info("积分不足，保留已完成的自定义，继续商店饮料流程")
        image = self.leave()
        if image is not None and self.balance_pending:
            image = self.confirm_shop_balance(image)
        return image, None

    def confirm_shop_balance(self, image, *, allow_unknown=False):
        """Read currency only on the shop, settling any menu-confirmed debit."""
        confirmed = 0
        attempts = 4 if allow_unknown else 6
        for attempt in range(attempts):
            self.balance_frame = image
            if self.context.tasker.stopping:
                raise InterruptedError("任务已停止")
            if self.read_page(image) is None and self.shop._is_shop_scene(self.context, image):
                actual = self.shop._recognize_points(self.context, image)
                if actual is not None and (not self.balance_pending or actual == self.balance):
                    confirmed += 1
                    if not self.balance_pending or confirmed >= 2:
                        self.balance = actual
                        if self.balance_pending:
                            self.shop._visit_state(self.context, custom_pending=False, custom_blocked=False)
                            self.balance_pending = False
                            report("自定义", "成功", f"效果与扣款已确认，商店余额 {actual} P")
                        return image
                else:
                    confirmed = 0
            else:
                confirmed = 0
            if attempt < attempts - 1:
                time.sleep(0.25)
                image = self.capture()
        if allow_unknown and not self.balance_pending:
            return None
        raise InterruptedError("商店余额或自定义扣款未确认")

    def run_guidance(self):
        """Special guidance owns two card slots, no refresh or drink actions."""
        self.guidance = True
        try:
            if not self.rules:
                report("特别指导自定义", "跳过", "未启用或未配置目标卡")
                return
            if self.shop._visit_state(self.context).get("custom_blocked"):
                return
            _, initial = self.stable()
            if initial["stage"] == "menu":
                self.click(initial["back"])
            _, page = self.stable("list")
            if page["quota"] is None or not 0 <= page["quota"] <= 2:
                raise InterruptedError("特别指导剩余名额未确认")
            # A complete scan includes distinct physical copies in list order.
            # Missing/capped/already-satisfied targets are not pending jobs.
            jobs = self.scan() if page["quota"] > 0 else []
            if not jobs:
                if not page["quota"]:
                    report("特别指导自定义", "跳过", "名额已用完")
                elif self.scan_incomplete:
                    report("特别指导自定义", "未确认", "有卡牌未读清，未确认可自定义目标")
                else:
                    report("特别指导自定义", "跳过", "没有需要自定义的目标卡")
                return
            for job in jobs:
                if page["quota"] == 0:
                    break
                found = self.scan(job["target"]["key"])
                if not found:
                    continue
                target, menu = found
                outcome = self.customize_card(target, menu)
                # Keep already completed operations if the next one is costly.
                if outcome == "budget":
                    report("特别指导自定义", "跳过", "积分不足，保留已完成进度")
                    break
                image, menu = self.stable("menu", target["key"])
                self.click(menu["back"])
                _, following = self.stable("list")
                if following["quota"] not in (page["quota"], page["quota"] - 1):
                    raise InterruptedError("特别指导剩余名额变化未确认")
                page = following
        except (InterruptedError, ValueError, KeyError, TypeError) as error:
            if not self.context.tasker.stopping:
                self.shop._visit_state(self.context, custom_blocked=True)
                report("特别指导自定义", "未完成", f"{error}，保留进度，不重复扣款")
        finally:
            # Return from a card menu via its observed control. The existing
            # guidance exit node owns leaving the event, never a shop refresh.
            if not self.context.tasker.stopping:
                image = self.context.tasker.controller.post_screencap().wait().get()
                if not shared._detect_disconnect_screen(self.context, image):
                    page = self.read_page(image)
                    if page and page["stage"] == "menu":
                        try:
                            self.click(page["back"])
                        except InterruptedError:
                            pass  # A manual stop between the read and click.

    def run(self, image):
        """Return (shop frame, minimum next cost), or (None, None) on recovery."""
        if self.finished or not self.rules or self.shop._visit_state(self.context).get("custom_blocked"):
            return image, None
        self.deadline = time.monotonic() + 180
        try:
            observed = self.confirm_shop_balance(image, allow_unknown=True)
            if observed is None:
                logger.warning("自定义积分暂未读清，本批暂缓自定义，继续商店流程")
                image = self.balance_frame
                if self.read_page(image) is not None or not self.shop._is_shop_scene(self.context, image):
                    image = self.leave()
                return image, None
            image = observed
            points = self.balance
            floor = min(price for t in self.rules for n, option in zip(t["counts"], t["spec"]["options"]) if n for price in option["costs"])
            if points < floor:
                self.finished = True
                return image, None
            gate = vision.entry(self.context, image)
            if self.awaiting_refresh and (not gate or gate["quota"] != 2):
                raise InterruptedError("刷新后的自定义名额未恢复，不重复刷新")
            self.awaiting_refresh = False
            if not gate or gate["quota"] == 0:
                return image, None
            in_list = False
            if self.jobs is None:
                self.click(gate["box"])
                self.stable("list")
                logger.info("确认本店待自定义卡牌，按设置顺序建立待办")
                self.jobs = self.scan()
                in_list = True
            while self.jobs:
                job = self.jobs[0]
                target, old = job["target"], job["menu"]
                status, index = vision.next_purchase(target, old, 10**9)
                if status != "buy":
                    self.jobs.pop(0)
                    continue
                next_cost = old["options"][index]["price"]
                if not in_list:
                    gate = vision.entry(self.context, image)
                if gate is None:
                    raise InterruptedError("自定义可用次数未确认")
                if self.balance < next_cost:
                    return self.budget_end()
                if gate["quota"] == 0:
                    if in_list:
                        image = self.leave()
                        if image is None:
                            raise InterruptedError("自定义返回商店未确认")
                        image = self.confirm_shop_balance(image)
                    self.awaiting_refresh = True
                    return image, next_cost
                if not in_list:
                    self.click(gate["box"])
                    self.stable("list")
                in_list = True
                found = self.scan(target["key"])
                if not found:
                    self.jobs.pop(0)
                    image = self.leave()
                    if image is None:
                        raise InterruptedError("自定义返回商店未确认")
                    image = self.confirm_shop_balance(image)
                    in_list = False
                    continue
                target, actual = found
                outcome = self.customize_card(target, actual)
                if outcome == "budget":
                    return self.budget_end()
                if outcome == "deferred":
                    job["menu"] = self.deferred_menu
                    _, index = vision.next_purchase(target, self.deferred_menu, 10**9)
                    self.awaiting_refresh = True
                    return self.leave(), self.deferred_menu["options"][index]["price"]
                if outcome != "bought":
                    return self.leave(), None
                self.jobs.pop(0)
                image = self.leave()
                if image is None:
                    raise InterruptedError("自定义返回商店未确认")
                image = self.confirm_shop_balance(image)
                in_list = False
                next_gate = vision.entry(self.context, image)
                if not next_gate or next_gate["quota"] not in (gate["quota"], gate["quota"] - 1):
                    raise InterruptedError("自定义完成后的额度未确认")
            self.finished = True
            logger.info("已确认的自定义待办全部完成，继续商店饮料流程")
            if self.scan_incomplete:
                logger.info("另有卡牌身份未确认，已跳过，不为未知目标刷新")
            if in_list:
                image = self.leave()
            return image, None

        except (InterruptedError, ValueError, KeyError, TypeError) as error:
            if self.context.tasker.stopping:
                return None, None
            self.shop._visit_state(self.context, custom_blocked=True)
            report("商店自定义", "未确认", f"{error}，保留进度并返回商店")
            return self.leave(), None
