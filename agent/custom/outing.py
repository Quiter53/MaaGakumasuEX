"""Preview neutral outing rows before committing a choice in ordinary cultivation."""

import re
import time
from dataclasses import dataclass

from utils import logger

from .hif import _ocr, outing_header
from .ocr_text import compact_ocr, normalize_label
from .outing_layout import read_panel, recover_buttons
from .frame_geometry import reference_frame
from .cultivation_hud import read_health, read_points


@dataclass(frozen=True)
class Offer:
    index: int
    cost: int
    trouble: bool
    heal: int
    rewards: tuple
    sleepy: bool = False

    def rank(self, low_health):
        # An upgrade of an owned card differs from drawing a pre-upgraded one.
        benefits = tuple(name in self.rewards for name in (
            "强化已有牌", "删基础牌", "获得强化牌", "获得技能牌", "获得饮料", "概率强化"
        ))
        return (not self.trouble, self.heal if low_health else 0, benefits,
                self.heal, -self.cost, -self.index)

    def summary(self):
        parts = [f"消耗 {self.cost} P" if self.cost else "不扣 P"]
        if self.heal:
            parts.append(f"回复 {self.heal} 体力")
        parts.extend(self.rewards)
        if self.trouble:
            parts.append("追加麻烦牌")
        return "，".join(parts)


def _cost(text):
    match = re.search(r"[-−ー](\d{1,4})(?!\d)", compact_ocr(text))
    return int(match[1]) if match else 0


def _trouble(text):
    return any(word in text for word in ("トラブル", "麻烦", "麻煩", "负面牌", "負面牌"))


def parse_offer(index, badge, text, delta, health):
    """Use the actual HUD change when available, capping recovery at missing HP."""
    text = compact_ocr(text)
    if re.search(r"足りません|不足|不够|不夠", text + badge):
        return None
    recovery = re.search(r"最大[体體]力[の的]?(\d{1,3})%.*?(?:回復|恢复|回复)", text)
    heal = delta
    if recovery and health and not heal:
        heal = round(health[1] * int(recovery[1]) / 100)
    if health:
        heal = min(heal, health[1] - health[0])
    rewards = []
    if re.search(r"カードを(?:選択して)?強化|强化(?:一张|技能卡|所选)|強化(?:一張|技能卡|所選)|技能卡.*?进行强化", text):
        rewards.append("概率强化" if re.search(r"確率|概率|機率", text) else "强化已有牌")
    if re.search(r"基本.*?(?:削除|除去)|(?:删除|刪除|移除).*?(?:基本|基础|基礎)", text):
        rewards.append("删基础牌")
    if re.search(r"強化済|强化过|已强化|已強化|强化后的", text):
        rewards.append("获得强化牌")
    if re.search(r"(?<!強化済みの)スキルカードを(?:選択して)?獲得|(?:获得|獲得)(?:一张|一張)?技能卡", text):
        rewards.append("获得技能牌")
    if re.search(r"カードにチェンジ|替换技能卡|替換技能卡", text):
        rewards.append("替换技能牌")
    if re.search(r"ドリンク|饮料|飲料", text):
        rewards.append("获得饮料")
    if not (recovery or heal or rewards):
        return None
    sleepy = bool(re.search(r"眠気|睡意|困意", text))
    return Offer(index, _cost(badge), _trouble(badge + text) or sleepy, heal, tuple(rewards), sleepy)


def _texts(context, image, roi):
    return sorted(_ocr(context, image, roi, [".*"]), key=lambda row: (row.box[1], row.box[0]))


def _orange(band):
    b, g, r = band.transpose(2, 0, 1)
    return (r >= 240) & (g >= 120) & (g <= 195) & (b <= 110)


def preview_visible(image):
    """Cheap screen-out only. Never turn a band of colour into a click target."""
    if not reference_frame(image):
        return False
    bands = _orange(image[640:960:4, 210:545:8, :3]).mean(axis=1)
    return (bands > .7).sum() >= 12


def recovered_page(context, image):
    """Recover from silhouettes even when normal templates or caption OCR fail."""
    layout = recover_buttons(image)
    if not layout or not outing_header(context, image):
        return None
    boxes, selected = layout
    # A partial highlight must not be interpreted as a fresh choice.
    if selected is None and preview_visible(image):
        return None
    # Names are optional identity checks, never a source of recovery coordinates.
    labels = []
    for x, y, _, h in boxes:
        words = _texts(context, image, [x + 15, y, 420, h])
        labels.append("".join(compact_ocr(row.text) for row in words))
    return boxes, labels, selected


def _read_page(context, image):
    rows, labels = read_panel(context, image)
    if not rows:
        return recovered_page(context, image)
    if len(rows) not in (2, 3) or any(row[0] != "null" for row in rows):
        return None
    boxes = [row[1] for row in rows]
    selected = []
    for index, (_, y, _, h) in enumerate(boxes):
        # The first click fills the whole row orange. A badge alone cannot
        # count as a preview, and two orange rows mean a transition.
        band = image[y + 12:y + h - 12, 210:545, :3]
        if _orange(band).mean() > .7:
            selected.append(index)
    if len(selected) > 1 or (not selected and preview_visible(image)):
        return None
    return boxes, labels, selected[0] if selected else None


def selected_outing_box(context, image):
    """The orange preview obscures the white button templates on resume."""
    if preview_visible(image):
        page = _read_page(context, image)
        if page and page[2] is not None:
            return page[0][page[2]]
    return None


def _preview(context, image, index, badge, health, first_top=661):
    # The insufficient-points notice can extend below the effect panel.
    # The effect panel can extend lower when there are only two choices.
    bottom = first_top - 12
    words = _texts(context, image, [36, 385, 656, bottom - 385])
    changes = _texts(context, image, [150, 48, 136, 117])
    delta = 0
    for row in changes:
        text = compact_ocr(row.text)
        if row.box[1] < 98 and re.fullmatch(r"\+\d{1,3}", text):
            delta = int(text[1:])
        elif row.box[1] >= 98 and _cost(text):
            if _cost(badge) and _cost(text) != _cost(badge):
                return None
            badge = text + badge
    text = "".join(row.text for row in words if row.box[1] + row.box[3] / 2 < bottom)
    return parse_offer(index, badge, text, delta, health)


def choose_outing(context, image, *, prefer_sleep=False, prefer_free=False, recovery=False):
    """A single click previews a row. Only a verified orange row may be submitted."""
    from .produce.shared import _detect_disconnect_screen

    tasker = context.tasker
    read = recovered_page if recovery else _read_page
    page = read(context, image)
    if not page or tasker.stopping:
        return
    boxes, labels, selected = page
    if recovery:
        logger.info(f"外出按按钮轮廓恢复，已核对 {len(boxes)} 项")
    health = read_health(context, image)
    points = read_points(context, image)
    low = bool(health and (health[0] < 8 or health[0] < health[1] * .2))
    hints = _texts(context, image, [420, 620, 280, 290])
    badges = ["".join(compact_ocr(row.text) for row in hints
                      if abs(row.box[1] + row.box[3] / 2 - box[1]) <= 27) for box in boxes]

    def affordable(cost):
        return cost == 0 or (points is not None and cost <= points)

    def title(index):
        return f"第 {index + 1} 项" + (f"「{labels[index]}」" if labels[index] else "")

    def click(index):
        x, y, width, height = boxes[index]
        tasker.controller.post_click(x + width // 2, y + height // 2).wait()

    def observe():
        nonlocal boxes, selected, image
        if tasker.stopping:
            return False
        image = tasker.controller.post_screencap().wait().get()
        if image is None or _detect_disconnect_screen(context, image):
            return False
        current = read(context, image)
        if not current:
            return False
        fresh, names, selected = current
        if len(fresh) != len(boxes) or any(abs(a[1] - b[1]) > 8 for a, b in zip(boxes, fresh)):
            return False
        if any(a and b and normalize_label(a) != normalize_label(b) for a, b in zip(labels, names)):
            return False
        boxes = fresh
        return not tasker.stopping

    def reveal(index):
        if selected != index:
            click(index)
            time.sleep(.4)
            if not observe():
                return False
            if selected != index:
                # A late highlight can belong to the preceding preview. Do
                # not repeat a click that could now submit the new choice.
                time.sleep(.15)
                return observe()
        return True

    if not observe():
        return
    # Inspect a previously highlighted row first, without confirming it.
    offers = []
    for index in sorted(range(len(boxes)), key=lambda i: (i != selected, i)):
        if not affordable(_cost(badges[index])):
            logger.info(f"外出{title(index)}需要 {_cost(badges[index])} P，余额不足或未确认，跳过")
            continue
        if tasker.stopping or not reveal(index):
            return
        if selected != index:
            continue
        offer = _preview(context, image, index, badges[index], health, boxes[0][1])
        if offer and affordable(offer.cost):
            offers.append(offer)
            logger.info(f"外出{title(index)}{offer.summary()}")
        else:
            logger.info(f"外出{title(index)}未确认收益或点数不足，跳过")
    if not offers:
        logger.warning("外出未确认可用奖励，重新识别，不提交选项")
        return

    def hif_sleep(offer):
        # The qualifier's second outing has a trouble badge in the button
        # instead of a card title in the preview. Require the full reward.
        return offer.sleepy or (
            len(boxes) == 3 and offer.index == 1 and offer.trouble and not offer.cost
            and {"获得强化牌", "获得技能牌", "获得饮料"}.issubset(offer.rewards)
        )

    def rank(offer):
        if prefer_free:
            return (offer.heal if low else 0, not offer.cost and not offer.trouble, offer.rank(low))
        if not prefer_sleep:
            return offer.rank(low)
        return (offer.heal if low else 0, hif_sleep(offer), offer.rank(low))

    best = max(offers, key=rank)
    index = best.index
    if not observe() or not reveal(index) or selected != index:
        return
    if _preview(context, image, index, badges[index], health, boxes[0][1]) != best or tasker.stopping:
        logger.info("外出预览已变化，重新识别")
        return
    if len(offers) == 1:
        reason = "唯一确认可用的选项"
    elif prefer_sleep and hif_sleep(best):
        reason = "选拔用眠気补星，争取强化牌"
    elif prefer_free and not best.cost and not best.trouble:
        reason = "副卡精刷保留删牌积分"
    elif any(o.trouble for o in offers) and not best.trouble:
        reason = "避开麻烦牌"
    elif low and best.heal:
        reason = "低体力优先回复"
    else:
        reason = "优先" + best.rewards[0] if best.rewards else "比较实际回复量和消耗"
    logger.info(f"外出选择{title(index)}{best.summary()}（{reason}）")
    click(index)
