"""Confirm a selected HIF action only in the column just requested."""

import re

import numpy as np

from .hif import _ocr, _attribute_masks
from .hif_exam import COURSES, lesson_stars
from .ocr_text import compact_ocr
from .frame_geometry import reference_frame


def white_ratio(pixels):
    return float(((pixels.min(2) >= 210) & (np.ptp(pixels, axis=2) < 40)).mean())


def _projected_gain(context, image, attribute, sp=True):
    # Before entering an SP lesson the three bubbles are projections. The
    # actual result has a lesson heading, wider gauges and a separate receipt.
    columns = {"star": 70, "Vo": 215, "Da": 360, "Vi": 505}
    gains = {}
    for row in _ocr(context, image, [10, 490, 571, 127], [".*"]):
        text = compact_ocr(row.text)
        if row.score < 0.90 or not re.fullmatch(r"\+[1-9]\d{0,2}", text):
            continue
        x, y, w, h = map(int, row.box)
        name = next((key for key, center in columns.items() if abs(x + w // 2 - center) <= 55), None)
        if not name or name in gains:
            return False
        gains[name] = int(text[1:]), y + h // 2
    if len(gains) != 3 or "star" not in gains or attribute not in gains:
        return False
    heights = [row[1] for row in gains.values()]
    if max(heights) - min(heights) > 17:
        return False
    secondary = next(value for key, (value, _) in gains.items() if key not in ("star", attribute))
    amounts = (gains["star"][0], gains[attribute][0], secondary)
    # A regular qualifier may deliberately repair a deficit with a
    # normal lesson. The opening task only accepts the SP projection.
    return any(amounts == (lesson_stars(2, special), *COURSES[2][int(special)]) for special in ((True, False) if sp is None else (sp,)))


def selected_opening(context, image, day, box, attribute=None, *, sp=True):
    """Check a pending first-day supply or day-two lesson, never infer a new route.

    Some clients enter the activity immediately. Others raise the selected
    tile and show a white help bubble, which needs a second tap. Never retry
    the coordinate on a loading screen, event, unselected grid or result.
    """
    if not reference_frame(image) or not box or day not in (1, 2):
        return False
    x, y, width, height = map(int, box)
    center = x + width // 2
    if not 130 <= center <= 590 or not 930 <= y + height // 2 <= 1130:
        return False
    if white_ratio(image[800:880, 158:544]) < 0.54:
        return False
    tile = image[940:1030, center - 58 : center + 58].astype(np.int16)
    if day == 1:
        if attribute is not None or abs(center - 360) > 28:
            return False
        b, g, r = tile.transpose(2, 0, 1)
        if ((r >= 210) & (g >= 75) & (g <= 186) & (b < 145)).mean() < 0.27:
            return False
        # On the raised gift the other two icons fade and their saturated
        # green fill disappears. The normal prompt must never be tapped here.
        for offset in (-162, 162):
            other = image[946:1046, center + offset - 50 : center + offset + 50].astype(np.int16)
            if (other[:, :, 1] - other[:, :, 2] > 90).mean() > 0.20:
                return False
    elif attribute not in ("Vo", "Da", "Vi") or _attribute_masks(tile)[attribute].mean() < 0.46:
        return False
    countdown = _ocr(context, image, [18, 55, 158, 114], [".*"])
    if [compact_ocr(row.text) for row in countdown if row.score >= 0.93] != [f"{7 - day}日"]:
        return False
    return day == 1 or _projected_gain(context, image, attribute, sp)
