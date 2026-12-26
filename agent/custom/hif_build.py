"""Adapt MaaFramework observations to the HIF qualifier deck policy."""

import json
from dataclasses import replace

from utils import logger

from .params import action_params
from .hif_deck import PLANS, MAKING, ROUTES, NATIONAL, Card, Plan, Target, key
from .card_rules import combo_target, single_copy_cards, cultivation_preset


def settings(context):
    if not hasattr(context, "get_node_data"):
        return {}
    node = context.get_node_data("ProduceHIFSelectionStrategy")
    data = node.get("attach") if isinstance(node, dict) else None
    if not isinstance(data, dict) or data.get("mode") not in ("score", "memory"):
        return {}
    from .hif_selection_route import qualifier_task

    return data if qualifier_task(context) else {}


def _read_targets(value, maximum):
    rows = json.loads(value) if isinstance(value, str) else value
    if not isinstance(rows, list) or len(rows) > maximum or not all(isinstance(row, dict) for row in rows):
        raise ValueError("请检查 HIF 做卡目标")
    return tuple(Target(row.get("name"), row.get("upgrade", "any")) for row in rows)


def current_plan(context, lists=None):
    data = settings(context)
    if not data:
        return None
    if lists is None:
        from .produce.shared import _load_card_lists

        lists = _load_card_lists()

    def enabled(section):
        value = lists.get(section, {})
        return frozenset(value.get("cards", ())) if value.get("enabled") else frozenset()

    preset = cultivation_preset()
    node = context.get_node_data("ProduceChooseNIAEventFlag") or {}
    params = action_params(node.get("action", {}).get("param", {}).get("custom_action_param", node.get("custom_action_param")))
    career = str(params.get("effect", "")).split("·")[-1]
    if career == "温存":
        career = "强气"
    if career not in PLANS:
        career = preset["career"]
    targets, bridge = (), None
    route = "score"
    if data["mode"] == "memory":
        route = data.get("route", "ss")
        if route not in MAKING:
            raise ValueError("未知的做卡路线")
        targets = _read_targets(data.get("targets", "[]"), 6)
        if not targets:
            from .produce.memory.modes import SESSION

            if SESSION.mode in ("card", "deck"):
                targets = _read_targets(SESSION.targets, 64)
        if route != "main" and data.get("bridge") == "custom":
            helper = _read_targets(data.get("helper", "[]"), 1)
            if not helper:
                raise ValueError("已启用指定过渡牌，请选一张牌或改为按职业推荐")
            bridge = helper[0].name
        elif data.get("bridge") == "off":
            bridge = ""
    # An untouched preset has no national rule at all. Respect a user who
    # explicitly cleared the partner or disabled that rule in the editor.
    combo = combo_target(preset) if any(key(rule.get("card")) == NATIONAL for rule in preset["rules"]) else None
    return Plan(
        route,
        career,
        targets,
        enabled("blacklist"),
        enabled("whitelist"),
        combo,
        single_copy_cards(),
        bridge,
        star_first=data.get("star_first", False),
    )


def describe(context):
    plan = current_plan(context)
    if not plan:
        return
    data = settings(context)
    if (
        data.get("review", "auto") not in ("auto", "balanced", "peak")
        or data.get("training", "auto") not in ("auto", "Vo", "Da", "Vi")
        or data.get("course_priority", "review") not in ("review", "sp")
        or type(data.get("shop_delete", True)) is not bool
        or type(data.get("pending", 0)) is not int
        or not 0 <= data.get("pending", 0) <= 6
    ):
        raise ValueError("请检查 HIF 审查类型、主练属性、选课取舍、删牌开关和支援给牌预留")
    names = "、".join(sorted(plan.requested)) or "未指定"
    logger.info(f"HIF 选拔 · {ROUTES[plan.route]} · {plan.career}，目标 {names}，过渡牌 {plan.bridge or '无'}")
    if plan.star_first:
        logger.info("HIF 选拔 · 优先补星，缺星时允许增加外出和眠気、减少咨询删牌")
    if not plan.making and plan.combo:
        logger.info(f"HIF 选拔收牌 · {NATIONAL} 与 {plan.combo} 优先补齐")
    if conflict := plan.requested.intersection(plan.black):
        logger.warning(f"HIF 选拔：目标与黑名单冲突，继续避开 {'、'.join(sorted(conflict))}")


def card_from_tile(item, image=None):
    upgraded = item.get("upgraded")
    if image is not None and upgraded is None and "box" in item:
        from .produce.memory.modes import upgrade_badge

        upgraded = upgrade_badge(image, item["box"])
    return Card(item.get("name_key") or "", upgraded)


def route_day(context):
    from .hif_selection_route import _state

    day = _state(context).get("day")
    return day if type(day) is int and 1 <= day <= 20 else 1


def save_exchange(context, target=None, version=None):
    # Only the constraint survives the page transition. The next step must
    # identify the destination diagram and the source '+' again.
    intent = {"name": target, "upgraded": version} if version is not None else None
    return context.override_pipeline({"ProduceHIFChangeSourceFlag": {"attach": {"hif_version": intent}}})


def resolve_rewards(context, plan, image, items):
    """Read uncertain names and requested versions on the actual selection.

    The three previews are reversible. A changing page, a disagreement or a
    title with no exact match must never authorize spending or accepting.
    """
    from .shop import ocr
    from .removal import read_selected_card
    from .policy_reward import selected_detail
    from .produce.rewards import ProduceChooseRewardAuto

    for item in items:
        if item.get("hif_probed"):
            continue
        name = item.get("name_key")
        if name and plan.exchange_version(name) is None:
            continue
        if context.tasker.stopping or ProduceChooseRewardAuto._reward_kind(context, image) != "card":
            return False
        frame = selected_detail(context, image, items, item)
        if frame is None or ProduceChooseRewardAuto._reward_kind(context, frame) != "card":
            return False
        roi = [100, 485, 470, 60]
        exact = read_selected_card(context, frame, roi=roi)
        if not exact:
            if name:
                return False
            logger.info("选拔奖励详情未能核实牌名，降低该候选的优先级")
        else:
            if name and exact["name_key"] != name:
                logger.warning("选拔奖励的卡图和详情牌名不符，重新识别")
                return False
            item.update(exact)
            if plan.exchange_version(exact["name_key"]) is not None:
                titles = [r.text.strip() for r in ocr(context, frame, roi, [".*"]) if r.score >= 0.90 and key(r.text) == exact["name_key"]]
                if len(titles) != 1:
                    return False
                plus = titles[0].endswith(("+", "＋"))
                badge = card_from_tile(item, frame).upgraded
                if badge is not None and badge is not plus:
                    return False
                item["upgraded"] = plus
            logger.info(f"选拔奖励 · 已核对详情「{item['name']}」")
        item["hif_probed"] = True
    return True


def rank_offers(context, plan, image, items, *, exchange=False, **controls):
    """One inventory read for the whole stable row, never a pick-count cache."""
    from .owned_deck import OwnedDeckReader, drawer_present
    from .frame_geometry import reference_frame
    from .produce.rewards import ProduceChooseRewardAuto

    reader = ProduceChooseRewardAuto
    signature = reader._scene_signature(image, items)
    if not exchange and not resolve_rewards(context, plan, image, items):
        return None

    def same(frame):
        return (
            reference_frame(frame)
            and reader._reward_frames_stable(signature, reader._scene_signature(frame, items))
            and not drawer_present(context, frame)
        )

    day = route_day(context)
    badge_image = image if (plan.making or day <= 6) and not exchange else None
    cards = [card_from_tile(item, badge_image) for item in items]
    versioned = exchange and any(plan.exchange_version(c.name) is not None for c in cards)
    check_sources = not exchange and plan.last_supply(day) and controls.get("refresh", 0) > 0
    sources = []
    held = []
    wanted = {c.name for c in cards if c.facts and c.name not in plan.black}
    if not plan.making and plan.combo and wanted.intersection((plan.combo, NATIONAL)):
        wanted.update((plan.combo, NATIONAL))
    counts = {}
    if wanted:
        inspector = OwnedDeckReader(context)
        # For a reusable, unrestricted change a full series of card-detail
        # probes adds no decision evidence beyond the visual copy counts.
        inspector.visual_only = not (wanted & plan.limited or (exchange and any(c.facts and c.facts.unique for c in cards)))
        if versioned or check_sources:
            from .produce.shared import _load_card_lists

            section = _load_card_lists().get("replacementList", {})
            replacements = set(section.get("cards", [])) if section.get("enabled") else set()

            class ExchangeReader(OwnedDeckReader):
                def resolve_unknowns(self, frame, rows, wanted=None):
                    resolved = super().resolve_unknowns(frame, rows, wanted)
                    for row in resolved:
                        for cell in row:
                            card = card_from_tile(cell, frame)
                            held.append(card)
                            if plan.discard(card, replacement=card.name in replacements, exchange=True) is not None:
                                sources.append(card)
                    return resolved

            gather = ExchangeReader(context)
            gather.visual_only = not versioned and inspector.visual_only
            inspector = gather
        inspection = inspector.inspect(wanted, same)
        if not inspection.restored or context.tasker.stopping:
            return None
        counts = inspection.counts or {}
    if versioned:
        if not sources and not any(c.name in wanted for c in held):
            logger.warning("尚未确认可换出牌，不消耗重抽")
            return None
        cards = plan.exchange_offers(cards, sources, held=held)
    if context.tasker.stopping or not same(context.tasker.controller.post_screencap().wait().get()):
        return None
    if check_sources:
        controls["needs_source"] = bool(held) and not sources
    decision = plan.choose(cards, counts, day=day, exchange=exchange, held=held, **controls)
    if decision.index is None:
        return decision, None
    chosen = items[decision.index]
    if decision.action == "take" and (
        chosen["name_key"] in plan.limited or (exchange and cards[decision.index].facts and cards[decision.index].facts.unique)
    ):
        # Preserve the existing single-copy contract. Never treat unknown as
        # zero. For an exchange, bind the next step to the proven old copy.
        owned = counts.get(chosen["name_key"])
        if owned is None:
            safe = [
                i
                for i, c in enumerate(cards)
                if c.facts and c.name not in plan.black and c.name not in plan.limited and not (exchange and c.facts.unique)
            ]
            if not safe:
                logger.warning("选拔限一或不可重复牌持有数未知，等待重识别")
                return None
            decision = plan.choose([cards[i] for i in safe], counts, day=day, exchange=exchange, held=held, **controls)
            if decision.index is None:
                return decision, None
            decision = replace(decision, index=safe[decision.index])
            chosen = items[decision.index]
        elif exchange and owned and owned > 0:
            chosen = dict(chosen, self_exchange=True)
    if decision.action == "take":
        if versioned and (required := plan.exchange_version(chosen["name_key"])) is not None:
            eligible = [c for c in held if c.name == chosen["name_key"]] if chosen.get("self_exchange") else sources
            if not any(card.upgraded is required and card.name != "眠気" for card in eligible):
                logger.info("做卡换牌未确认有符合强化条件的换出牌，保留页面")
                return None
            chosen = dict(chosen, required_upgrade=required)
        logger.info(f"HIF 选拔 · {ROUTES[plan.route]} · {chosen['name']} · {decision.reason}")
    return decision, chosen
