"""Detect outing buttons before reading their captions or the separate effect panel."""

import numpy as np

from .ocr_text import compact_ocr, normalize_label
from .frame_geometry import reference_frame

# The same bottom-aligned controls are used with two and three choices.
CENTERS = (696, 798, 900)


def _highlights(image):
    highlighted = []
    # Read the whole caption band. A highlight needs orange at the sides
    # and a continuous body, but white caption strokes are part of the button.
    b, g, r = image[640:960, 62:570, :3].transpose(2, 0, 1)
    orange = (r >= 240) & (g >= 120) & (g <= 190) & (b <= 110)
    body = orange[:, 22:]
    rail = (orange[:, :16].mean(axis=1) > .7) | (orange[:, -40:].mean(axis=1) > .7)
    white = (r >= 240) & (g >= 220) & (b >= 220)
    active = rail & ((body | white[:, 22:]).mean(axis=1) > .7)
    edges = np.diff(np.r_[False, active, False].astype(np.int8))
    for top, bottom in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
        if not 55 <= bottom - top <= 100:
            continue
        # Solid orange scanlines above and below the text establish the fill.
        # A percentage over the entire box would depend on the glyph density.
        solid = body[top:bottom, :400].mean(axis=1) > .85  # exclude the cost badge
        if solid[:20].sum() >= 7 and solid[-20:].sum() >= 7:
            highlighted.append([52, 640 + int(top), 616, int(bottom - top)])
    return highlighted


def _neutral(pixels):
    return (pixels.min(axis=2) >= 185) & (np.ptp(pixels, axis=2) <= 55)


def _upper_slot(image):
    """A rounded button ends above its centre. A wide panel continues past that edge."""
    y = CENTERS[0]
    edge = _neutral(image[y - 60:y + 16, 62:78])
    if edge[-32:].mean() < .85:
        return "empty"
    # Use continuity through the inter-row gap, not the brightness of a single patch.
    # A short rectangular effect box can fit in one slot. Its left edge still
    # occupies both corners where the rounded button would curve away.
    corners = _neutral(image[y - 31:y + 32, 55:61])
    straight = corners[:5].mean() > .9 and corners[-5:].mean() > .9 and np.median(image[y - 15:y + 15, 62:78]) >= 235
    if (edge.mean(axis=1) >= .8).mean() > .95 or straight:
        return "panel"
    return "button"


def _aligned(box, center):
    return abs(box[1] + box[3] / 2 - center) <= 12


def read_panel(context, image):
    """Return (rows, captions). A caption can confirm a slot but never add one."""
    from .hif import _ocr, outing_header
    from .reco.options_fallback import read_fallback_options

    if not outing_header(context, image):
        return [], []
    rows = read_fallback_options(context, image)
    if rows and any(row[0] != "null" for row in rows):
        return rows, []
    if rows:
        anchors = [row[1] for row in rows]
    else:
        detail = context.run_recognition("ProduceWorkOptionsTemplate", image, pipeline_override={
            "ProduceWorkOptionsTemplate": {"template": "produce/choose_null.png", "threshold": .84}})
        anchors = [list(row.box) for row in getattr(detail, "all_results", []) if row.score >= .84]
    selected = _highlights(image)
    if len(selected) > 1 or not anchors:
        return [], []
    if selected and not any(_aligned(selected[0], y) for y in CENTERS):
        return [], []
    upper = _upper_slot(image)
    if upper == "panel" and selected and not _aligned(selected[0], CENTERS[0]):
        # A plain rectangular panel may itself score as a neutral template.
        anchors = [box for box in anchors if not _aligned(box, CENTERS[0])]
    anchors.extend(selected)
    matched = [any(_aligned(box, y) for box in anchors) for y in CENTERS]
    if sum(matched) < 2:
        return [], []
    centers = CENTERS if matched[0] or upper == "button" else CENTERS[1:]
    if len(centers) == 2 and (not all(matched[1:]) or (upper == "panel" and not selected)):
        return [], []
    top = centers[0] - 48
    labels = _ocr(context, image, [68, top, 500, 960 - top], [".*"])
    result, titles = [], []
    for center in centers:
        words = [row for row in labels if 68 <= row.box[0] <= 180 and 20 <= row.box[3] <= 60
                 and row.box[2] >= 40 and len(normalize_label(row.text)) >= 2
                 and abs(row.box[1] + row.box[3] / 2 - center) <= 15]
        if len(words) != 1:
            return [], []
        word = words[0]
        # A badge can obscure a third template. Require the actual button surface there.
        if not any(_aligned(box, center) for box in anchors):
            if _neutral(image[center - 14:center + 14, 62:78]).mean() < .85:
                return [], []
        result.append(("null", [53, center - 40, 614, 80], float(word.score)))
        titles.append(compact_ocr(word.text))
    return result, titles


def _rounded_button(image, y):
    """Independent recovery evidence: curved left edge and a full-width interior."""
    band = image[y - 36:y + 36, 32:680]
    b, g, r = band.transpose(2, 0, 1)
    orange = (r >= 240) & (g >= 120) & (g <= 195) & (b <= 110)
    # The label can cover the centre. Test the two long borders and the
    # curved end independently of the primary reader's caption/fill test.
    selected = orange[26:46, 30:46].mean() > .7
    fill = orange if selected else _neutral(band)
    if any(strip.mean() < .7 for strip in (fill[8:15, 80:460], fill[-15:-8, 80:460], fill[27:45, 502:544])):
        return None
    left = fill[:, :65]
    start = np.where(left.any(axis=1), left.argmax(axis=1), 65)
    mid = np.median(start[28:44])
    if not 5 <= mid <= 27:
        return None
    if not all(mid + 7 <= np.median(part) <= mid + 31 for part in (start[3:9], start[-9:-3])):
        return None
    return selected


def recover_buttons(image):
    """Require a complete pair or trio. No templates, caption OCR or inferred missing rows."""
    if not reference_frame(image):
        return None
    # Cheap rejection before scanning the full controls on unrelated frames.
    strip = image[890:910:3, 62:76:3]
    if _neutral(strip).mean() < .8 and (strip[:, :, 2] >= 240).mean() < .8:
        return None
    states = [_rounded_button(image, y) for y in CENTERS]
    if None in states[1:] or states.count(True) > 1:
        return None
    centers = CENTERS
    if states[0] is None:
        # A cut-off top choice or a transitioning highlight is not a two-row page.
        cap = image[682:710, 62:78]
        if _neutral(cap).mean() > .3:
            # Recovery requires an uninterrupted vertical panel edge. A partially
            # visible third row cannot be skipped on the basis of a bright corner.
            edge = _neutral(image[666:726, 55:61])
            if True not in states or edge.mean() < .95 or np.median(cap) < 235:
                return None
        elif (cap[:, :, 2] >= 240).mean() > .5:
            return None
        centers, states = CENTERS[1:], states[1:]
    boxes = [[53, y - 40, 614, 80] for y in centers]
    return boxes, states.index(True) if True in states else None
