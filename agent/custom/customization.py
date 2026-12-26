"""Shared HIF customization observations and per-card completion policy.

Never infer completion from rarity or a dim button alone. The exported menu
limits and current remaining counts must agree before any purchase is offered.
"""

import re
import json
from pathlib import Path
from functools import lru_cache

import numpy as np

from .shop import ocr
from .card_visual import normalize_card_name
from .frame_geometry import reference_frame
from .ocr_text import compact_ocr, match_ocr_label


@lru_cache(maxsize=1)
def catalog():
    root = Path(__file__).resolve().parents[2]
    path = root / "data/card_customizations.json"
    if not path.exists():
        path = root / "assets/data/card_customizations.json"
    data = json.loads(path.read_text("utf8"))["cards"]
    return {normalize_card_name(name): dict(value, name=name) for name, value in data.items()}


def targets(context):
    node = context.get_node_data("ProduceHIFCustomizationPolicy") or {}
    policy = node.get("attach", {})
    if not policy.get("enabled", False):
        return []
    rows = policy.get("targets", "[]")
    rows = json.loads(rows) if isinstance(rows, str) else rows
    if not isinstance(rows, list) or len(rows) > 64:
        raise ValueError("自定义目标配置无效")
    result = []
    for row in rows:
        key = normalize_card_name(row["name"])
        spec = catalog().get(key)
        counts = row.get("counts")
        if (
            not spec
            or not isinstance(counts, list)
            or len(counts) != len(spec["options"])
            or any(type(n) is not int or n < 0 or n > len(o["costs"]) for n, o in zip(counts, spec["options"]))
            or not 0 < sum(counts) <= spec["max"]
            or any(t["key"] == key for t in result)
        ):
            raise ValueError("自定义目标次数或卡牌无效")
        result.append(dict(key=key, name=spec["name"], counts=counts, spec=spec))
    return result


def text(row):
    return compact_ocr(row.text)


def rows(context, image, roi):
    return [r for r in ocr(context, image, roi, [".*"]) if float(r.score) >= 0.85]


_CONTROL_LABELS = {
    "一覧に戻る": ("一覧に戻る",),
    "もどる": ("もどる",),
    "終了": ("終了", "×終了"),
    "カスタマイズ": ("カスタマイズ",),
    "カスタマイズメニュー": ("カスタマイズメニュー",),
    # Status text competes with the button rather than becoming its prefix match.
    "カスタマイズ上限": ("カスタマイズ上限",),
    "実行する": ("実行する",),
    "キャンセル": ("キャンセル",),
}


def unique_control(observed, label):
    label = "終了" if label == "×終了" else label
    found = [list(r.box) for r in observed
             if (match := match_ocr_label(text(r), _CONTROL_LABELS, min_score=.85, min_margin=.12)) and match.value == label]
    return found[0] if len(found) == 1 else None


def same_card_row(first, second):
    """Align fixed-size interior crops when stitching scrolling list rows.

    YOLO box jitter must not scale the artwork differently on every frame.
    Name equality alone is insufficient: several copies can occupy one row.
    """
    if len(first) != len(second):
        return False
    for a, b in zip(first, second):
        if a.get("name_key") and b.get("name_key") and a["name_key"] != b["name_key"]:
            return False
        left, right = a["pixels"].astype(np.int16), b["pixels"].astype(np.int16)
        if left.shape != (64, 64, 3) or right.shape != left.shape:
            return False
        sample = left[6:-6, 6:-6]
        if not any(
            float(np.abs(sample - right[6 + dy : 58 + dy, 6 + dx : 58 + dx]).mean()) <= 9
            and float(np.quantile(np.abs(sample - right[6 + dy : 58 + dy, 6 + dx : 58 + dx]), 0.95)) <= 40
            for dy in range(-5, 6)
            for dx in range(-5, 6)
        ):
            return False
    return True


def count(observed, pattern):
    found = [int(m.group(1)) for r in observed if (m := re.fullmatch(pattern, text(r)))]
    return found[0] if len(found) == 1 else None


def scrollbar(image):
    # Customization's bright thumb is at the outer right edge. The gray
    # section below it is the track, not the thumb used by removal screens.
    from .deck_scan import deck_scrollbar_position

    return deck_scrollbar_position(image, top=550, bottom=1045, stripe=(695, 710), brightness=(220, 250))


def selected_option(image, index):
    """Orange outline outside the menu tile; the colored tile is not selection."""
    x, y, w, h = 26 + 219 * index, 876, 226, 135
    # Match the complete four-sided frame within a small alignment window.
    # The orange option fill alone must never count as a selection outline.
    area = image[y - 4 : y + h + 4, x - 4 : x + w + 4, :3].astype(np.int16)
    b, g, r = area[:, :, 0], area[:, :, 1], area[:, :, 2]
    orange = (r > 225) & (g > 100) & (g < 220) & (b < 130) & (r - g > 35)
    for dy in range(0, 9, 2):
        for dx in range(0, 9, 2):
            aligned = orange[dy : dy + h, dx : dx + w]
            if all(float(strip.mean()) > 0.13 for strip in (aligned[:10, :], aligned[-10:, :], aligned[:, :10], aligned[:, -10:])):
                return True
    return False


def open_button_enabled(image, box):
    """Read the white label of the known list button, not card artwork."""
    if not reference_frame(image) or not box:
        return None
    x, y, w, h = map(int, box)
    if min(x, y) < 0 or min(w, h) <= 0 or x + w > 720 or y + h > 1280:
        return None
    ink = image[y : y + h, x : x + w, :3].min(axis=2)
    if float((ink >= 235).mean()) >= 0.04:
        return True
    if 100 <= np.quantile(ink, 0.98) <= 215:
        return False
    return None


def read_page(context, image, *, guidance=False):
    if not reference_frame(image):
        return None
    # Special guidance has a centered Customize button and a right-edge exit
    # around y=1085. Its quota sits above these controls, unlike the shop.
    footer = [25, 955, 690, 260] if guidance else [40, 1070, 610, 145]
    bottom = rows(context, image, footer)
    back = unique_control(bottom, "一覧に戻る")
    list_back = unique_control(bottom, "もどる")
    # A shop's dimmed exit stays visible behind the card list. Only a
    # foreground exit on the same row as Customize belongs to guidance.
    guide_exit = None
    open_button = unique_control(bottom, "カスタマイズ")
    quota_pattern = r"カスタマイズ可能(?:スキルカード|枚数)あと(\d+)枚" if guidance else r"カスタマイズ可能スキルカードあと(\d+)枚"
    quota = count(bottom, quota_pattern)
    if guidance and not back and not list_back and open_button and quota is not None:
        x, y, w, h = open_button
        exit_label = unique_control(bottom, "終了")
        if exit_label and abs(exit_label[1] + exit_label[3] / 2 - y - h / 2) <= 20:
            guide_exit = exit_label
        # The exit icon can be read as a standalone X. Accept the existing
        # exit template only alongside a verified quota and centered button.
        if not guide_exit and 300 <= x + w / 2 <= 420 and 1040 <= y + h / 2 <= 1110:
            detail = context.run_recognition("ProduceGuideExit", image)
            if detail and detail.hit and detail.best_result:
                box = list(detail.best_result.box)
                if box[0] >= 540 and abs(box[1] + box[3] / 2 - y - h / 2) <= 20:
                    guide_exit = box
        list_back = guide_exit
    if not (back or (list_back and open_button and quota is not None)):
        return None
    title_rows = rows(context, image, [185, 100, 490, 110])
    known = [(normalize_card_name(text(r)), text(r)) for r in title_rows if normalize_card_name(text(r)) in catalog()]
    names = {key for key, _ in known}
    name = next(iter(names)) if len(names) == 1 else None
    upgraded = any(raw.endswith(("+", "＋")) for key, raw in known if key == name)
    page = dict(stage="menu" if back else "list", back=back or list_back, open=open_button, quota=quota, name=name, upgraded=upgraded)
    if not back:
        page["guidance"] = bool(guide_exit)
        page["open_enabled"] = open_button_enabled(image, open_button)
        page["capped"] = False
        if name and upgraded:
            preview = rows(context, image, [30, 385, 650, 160])
            # The list already shows the selected card's customization menu.
            # A disabled entry alone is NOT proof of completion (budget/selection
            # can disable it too). Require the explicit cap in every column.
            if unique_control(preview, "カスタマイズメニュー"):
                page["capped"] = all(
                    any(text(r) == "カスタマイズ上限" and 35 + 219 * i <= r.box[0] + r.box[2] / 2 < 250 + 219 * i for r in preview)
                    for i in range(len(catalog()[name]["options"]))
                )
        return page
    observed = rows(context, image, [30, 815, 650, 220])
    if not unique_control(observed, "カスタマイズメニュー"):
        return None
    page.update(execute=unique_control(bottom, "実行する"), total=count(bottom, r"合計あと(\d+)回"), options=[])
    if name is None:
        return page
    for index, option in enumerate(catalog()[name]["options"]):
        # Columns are retained when an option is disabled; never renumber them.
        left = 35 + index * 219
        local = [r for r in observed if left <= r.box[0] + r.box[2] / 2 < left + 215]
        capped = any(text(r) == "カスタマイズ上限" for r in local)
        remaining = count(local, r"あと(\d+)回")
        price_rows = [r for r in local if 950 <= r.box[1] <= 980]
        price = count(price_rows, r"(?:P)?(\d+)")
        page["options"].append(
            dict(
                remaining=0 if capped else remaining,
                capped=capped,
                price=price,
                selected=selected_option(image, index),
                box=[left + 8, 900, 195, 85],
            )
        )
    if all(o["capped"] for o in page["options"]):
        page["total"] = 0
    return page


def next_purchase(target, page, points):
    """Return (status, option index). Unreadable is distinct from completed."""
    if page is None or page.get("stage") != "menu" or page.get("name") != target["key"] or not page.get("upgraded"):
        return "unknown", None
    spec = target["spec"]
    options = page.get("options", [])
    total = page.get("total")
    if total == 0:
        return "capped", None
    if total is None or len(options) != len(spec["options"]) or not 0 <= total <= spec["max"]:
        return "unknown", None
    done = []
    for option, base in zip(options, spec["options"]):
        remaining = option["remaining"]
        if remaining is None or not 0 <= remaining <= len(base["costs"]):
            return "unknown", None
        done.append(len(base["costs"]) - remaining)
    if sum(done) != spec["max"] - total:
        return "unknown", None
    for i, (desired, actual) in enumerate(zip(target["counts"], done)):
        if actual >= desired:
            continue
        price = spec["options"][i]["costs"][actual]
        if options[i]["price"] != price or points is None:
            return "unknown", None
        return ("buy" if points >= price else "budget"), i
    return "done", None


def entry(context, image):
    if not reference_frame(image):
        return None
    observed = rows(context, image, [310, 880, 270, 130])
    box = unique_control(observed, "カスタマイズ")
    quota = count(observed, r"カスタマイズ可能枚数あと(\d+)枚")
    return dict(box=box, quota=quota) if box and quota is not None and 0 <= quota <= 2 else None


def purchase_progress(before, after, index):
    """Verify menu progress, including the global cap hiding unused counts."""
    if (
        not after
        or after.get("stage") != "menu"
        or after.get("name") != before["name"]
        or not after.get("upgraded")
        or after.get("total") != before["total"] - 1
        or len(after.get("options", [])) != len(before["options"])
    ):
        return False
    # On the last customization ALL options display the global cap, even
    # options never purchased. Their zeroes are not individual usage counts.
    if before["total"] == 1 and all(o.get("capped") and o["remaining"] == 0 for o in after["options"]):
        return True
    return all(a["remaining"] == b["remaining"] - (i == index) for i, (a, b) in enumerate(zip(after["options"], before["options"])))


def receipt(context, image, expected):
    for row in rows(context, image, [30, 950, 660, 150]):
        value = text(row)
        if value.endswith("をカスタマイズしました"):
            name = value.removesuffix("をカスタマイズしました")
            # Native OCR confuses the identical-looking final ヘ/へ glyph.
            if normalize_card_name(name).replace("ヘ", "へ") == expected.replace("ヘ", "へ"):
                return list(row.box)
    return None
