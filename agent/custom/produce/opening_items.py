"""Evidence for the HIF opening P item. Never infer absence from a missed OCR."""

import json
from enum import Enum
from pathlib import Path
from functools import cache
from dataclasses import dataclass

import numpy as np
from custom.hif import _ocr
from custom.ocr_text import compact_ocr, normalize_label
from custom.owned_deck import close_box
from custom.hif_preview import white_ratio
from custom.frame_geometry import reference_frame

TARGET = "ふわふわでもこもこ"
PATCH = "H.I.Fワッペン"


class ItemState(Enum):
    FOUND = "found"
    MISSING = "missing"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ItemPage:
    titles: tuple[str, ...]
    top: bool
    bottom: bool
    complete: bool


@cache
def known_titles():
    data = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
    return frozenset(compact_ocr(name) for name in data["titles"])


def valid_title(name):
    # HIF creates the pouch/mascot names at runtime, so those complete
    # labels aren't in the support and idol item table.
    from custom.hif_selection_route import item_name

    return name in known_titles() or item_name(name) is not None


def exact_box(rows, text, y1=0, y2=1280):
    matched = [tuple(map(int, r.box)) for r in rows if r.score >= 0.90 and compact_ocr(r.text) == text and y1 <= r.box[1] + r.box[3] / 2 <= y2]
    return matched[0] if len(matched) == 1 else None


def item_tab(context, image):
    return exact_box(_ocr(context, image, [420, 1000, 230, 95], [".*"]), "Pアイテム")


def event_panel(image):
    """Cheap prompt to capture the second frame of a brief SR animation."""
    if not reference_frame(image):
        return False
    b, g, r = image[842:912, 81:639].transpose(2, 0, 1)
    return ((r >= 210) & (g >= 128) & (b < 170)).mean() >= 0.32 and white_ratio(image[906:985, 90:630]) >= 0.60


def _event_card(context, image):
    """SR item animation: centered title on gold, then its effect on white.

    The support detail screen also includes the name and the same effect.
    Never match it by a substring, the icon alone, or a generic drink reward.
    """
    if not event_panel(image):
        return False
    # Exclude the P-item badge to the left. During a flash, suppress
    # the yellow gradient and re-read the exact title at the same threshold.
    title_roi = [268, 843, 228, 55]
    box = exact_box(_ocr(context, image, title_roi, [".*"]), TARGET, 840, 910)
    if not box:
        contrast = image.copy()
        red = image[843:898, 268:496, 2].astype(np.float32)
        contrast[843:898, 268:496] = np.clip((red - 95) * 255 / 160, 0, 255).astype(np.uint8)[:, :, None]
        box = exact_box(_ocr(context, contrast, title_roi, [".*"]), TARGET, 840, 910)
    if not box or abs(box[0] + box[2] // 2 - 360) > 52 or not 15 <= box[3] <= 53:
        return False
    # The dialogue behind the card is visible immediately below line 2.
    # The first line includes the trigger, the second gives the quantity.
    for region, label in (
        ([84, 910, 304, 35], "ダンスSPレッスン終了時"),
        ([130, 942, 435, 48], "ランダムなPドリンクを2つ獲得"),
    ):
        rows = _ocr(context, image, region, [".*"])
        if len(rows) != 1 or rows[0].score < 0.90 or normalize_label(rows[0].text) != normalize_label(label):
            return False
    return True


def acquired(context, image):
    """A named receipt can prove a hit before the lesson changes the HUD.

    Do not accept the bare name in a tooltip, selection or event preview.
    A missed animation is harmless because the owned list is checked too.
    """
    if not reference_frame(image):
        return False
    if _event_card(context, image):
        return True
    rows = _ocr(context, image, [15, 90, 690, 1040], [TARGET, "Pアイテムを獲得"])
    texts = [compact_ocr(row.text) for row in rows if row.score >= 0.93]
    for mark in (TARGET, f"「{TARGET}」"):
        for suffix in ("を獲得", "を獲得しました"):
            if any(t.rstrip("!。") in (mark + suffix, "Pアイテム" + mark + suffix) for t in texts):
                return True
    if TARGET not in texts:
        return False
    titles = [r for r in rows if r.score >= 0.93 and compact_ocr(r.text) == TARGET]
    return len(titles) == 1 and any(
        row.score >= 0.93
        and compact_ocr(row.text).rstrip("!。") in ("Pアイテム獲得", "Pアイテムを獲得", "Pアイテムを獲得しました")
        and 15 <= titles[0].box[1] - row.box[1] <= 320
        for row in rows
    )


def item_panel(context, image):
    if not reference_frame(image):
        return False
    header = exact_box(_ocr(context, image, [20, 20, 350, 80], [".*"]), "所持Pアイテム")
    return bool(header and item_tab(context, image) and close_box(context, image))


def panels(image):
    """Locate the white, rounded panels of the expanded layout by both edges.

    Clipped rows are *kept*, so clipped content can never prove a negative.
    Gaps are small and regular. A large gap or an unread row invalidates the
    whole negative, even when a subsequent row is easy to recognize.
    """
    if not reference_frame(image):
        return []
    edges = image[105:1002, (24, 690), :3].astype(np.int16)
    light = (edges.min(2) > 180) & (np.ptp(edges, axis=2) <= 40)
    transitions = np.flatnonzero(np.diff(np.r_[False, light.all(1), False])) + 105
    return [(int(y), int(end)) for y, end in zip(transitions[::2], transitions[1::2]) if end - y >= 12]


def page(context, image):
    if not item_panel(context, image) or not (rows := panels(image)):
        return None
    top = 115 <= rows[0][0] <= 129
    bottom = rows[-1][1] < 978
    contiguous = all(4 <= b[0] - a[1] <= 29 for a, b in zip(rows, rows[1:]))
    texts = _ocr(context, image, [185, 105, 510, 895], [".*"])
    titles = []
    for i, (start, end) in enumerate(rows):
        if (i == 0 and start < 115) or (i == len(rows) - 1 and end >= 978):
            # A clipped panel can still give a positive full title. Its
            # partial content must never be counted towards a negative.
            if end - start >= 70 and start >= 115 and exact_box(texts, TARGET, start + 10, start + 50):
                titles.append(TARGET)
            continue
        candidates = [r for r in texts if 185 <= r.box[0] <= 220 and start <= r.box[1] <= start + 25]
        if len(candidates) != 1 or candidates[0].score < 0.90:
            candidates = _ocr(context, image, [185, start + 2, 510, 48], [".*"])
            candidates = [r for r in candidates if 185 <= r.box[0] <= 220 and start <= r.box[1] <= start + 25]
        if len(candidates) == 1 and candidates[0].score < 0.90:
            # A narrow title crop can clip full-width parentheses. Require
            # the same name and the original confidence on a padded crop.
            title = compact_ocr(candidates[0].text)
            padded = _ocr(context, image, [174, start - 2, 540, 55], [".*"])
            if len(padded) == 1 and start <= padded[0].box[1] <= start + 25 and compact_ocr(padded[0].text) == title:
                candidates = padded
        if end - start < 150 or len(candidates) != 1 or candidates[0].score < 0.90:
            contiguous = False
            continue
        title = compact_ocr(candidates[0].text)
        if not valid_title(title):
            contiguous = False
        titles.append(title)
    return ItemPage(tuple(titles), top, bottom, bool(contiguous and titles))


def classify(pages):
    """A positive is local. A negative needs an unbroken top-to-bottom read."""
    if any(p and TARGET in p.titles for p in pages):
        return ItemState.FOUND
    if not pages or any(not p or not p.complete for p in pages) or not pages[0].top or not pages[-1].bottom:
        return ItemState.UNKNOWN
    titles = list(pages[0].titles)
    for old, new in zip(pages, pages[1:]):
        overlap = [n for n in range(1, min(len(old.titles), len(new.titles)) + 1) if old.titles[-n:] == new.titles[:n]]
        if len(overlap) != 1 or old.bottom or new.top:
            return ItemState.UNKNOWN
        titles.extend(new.titles[overlap[0] :])
    # The day-2 state must include the scenario patch and at least one
    # additional verified P item. A regular drink icon cannot satisfy this.
    if len(titles) < 2 or len(set(titles)) != len(titles) or PATCH not in titles or not all(map(valid_title, titles)):
        return ItemState.UNKNOWN
    return ItemState.MISSING
