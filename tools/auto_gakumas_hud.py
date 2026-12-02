"""Read the 720x1280 exam HUD without upstream's 1600p layout assumptions.

Input is RGB, as required by MaaOCR.recognize_array. Missing, contradictory or
unanchored numbers remain None; this module does not supply previous/default
values. Player score is isolated by the active portrait frame, not rank or max.
"""
from __future__ import annotations

import re
import unicodedata

import numpy as np

# The one/two-digit stamina field ends at x=626. The wider crop included
# stage lettering to its right, concatenating e.g. 9 with 人 or 1.
HP_ROI = (578, 207, 48, 44)
GENKI_ROI = (610, 165, 110, 48)
# The rotating rim pointer can enter the old crop at x=15 and OCR as a
# leading 7 (8 -> 78). The center still contains both digits of 10..15.
TURN_ROI = (32, 68, 62, 48)


def read_logic_buffs(rgb, ocr):
    """Read the two fixed Logic exam counters in EX's 720p layout.

    Upstream's proportional 1600p grid can sample another status row here.
    The two counters keep their slots even at zero (inactive gray icons).
    Require the active cyan icon and isolate its outlined integer; an unread
    number stays unknown, rather than taking a digit from another status.
    """
    if rgb.shape[:2] not in ((1279, 720), (1280, 720)):
        return {}, {}
    values, evidence = {}, {}
    for key, cy, y in (('goodImpressionTurns', 261, 263), ('motivation', 323, 325)):
        icon = rgb[cy-18:cy+18, 25:63, :3]
        red, green, blue = (icon[:, :, i].astype('int16') for i in range(3))
        cyan = (blue > 180) & (green > 110) & (red < 135) & (blue-red >= 55)
        if cyan.mean() < .25:
            continue
        value, proof = read_number(ocr, rgb, (57, y, 70, 27), 999, white_text=True, outlined_text=True)
        evidence[key] = proof
        if value is not None:
            values[key] = value
    return values, evidence


def read_item_counters(rgb, ocr, items):
    """Read verified counter badges by item ID, never from the nearby HP field.

    A missing badge is unknown. Its prior confirmed value is retained by the
    state tracker; this reader does not turn an absent digit into zero.
    """
    result = {}
    for item in items:
        roi = item.get('counter_roi')
        if roi is None:
            continue
        if (not isinstance(roi, list) or len(roi) != 4 or any(type(v) is not int for v in roi)):
            raise ValueError('P-item counter_roi must be four integer pixels')
        x, y, w, h = roi
        # Right-side item badges are below the entire stamina/genki HUD.
        if not (630 <= x < 720 and 250 <= y < 700 and 0 < w <= 70 and 0 < h <= 65
                and x+w <= 720 and y+h <= rgb.shape[0]):
            raise ValueError('P-item counter ROI is outside the right-side item badge strip')
        count, _ = read_number(ocr, rgb, roi, 99)
        if count is not None:
            result[int(item['item_id'])] = count
    return result


def integer_line(result, maximum):
    values = []
    for line in result.get('lines', []):
        text = unicodedata.normalize('NFKC', str(line.get('text', ''))).strip()
        # These crops contain only one numeric field. Ignore nonnumeric OCR
        # from the animated background. A numeric-context O is zero.
        text = text.strip('♡♥❤\ufe0f ').replace('O', '0').replace('o', '0')
        # The located field displays one unsigned integer. A trailing dot or
        # comma is OCR punctuation, not a digit or a thousands separator.
        # Internal separators still need the explicit grouping check below.
        text = re.sub(r'(?<=\d)[.,。，]$', '', text)
        # A fixed numeric field can include an adjacent icon or border glyph.
        # Remove only edge decoration; retain signs, %, separators and words.
        def decoration(char):
            return char not in '-+%/.,' and unicodedata.category(char) in ('So', 'Ps', 'Pe', 'Pi', 'Pf', 'Po')
        while text and decoration(text[0]):
            text = text[1:]
        while text and decoration(text[-1]):
            text = text[:-1]
        if not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', text):
            continue
        value = int(text.replace(',', ''))
        if not 0 <= value <= maximum:
            return None
        values.append(value)
    return values[0] if len(values) == 1 else None


def outlined_digit_mask(patch, *, min_height=0):
    """Keep white glyph components supported by the HUD's dark text outline.

    Stage lights and the idol's skin can share the white fill color, but do
    not have the dark one-pixel outline surrounding the counter glyphs.
    """
    white = patch.min(axis=2) >= 245
    dark = patch.max(axis=2) < 180
    height, width = white.shape
    seen = np.zeros_like(white)
    keep = np.zeros_like(white)
    for y, x in zip(*np.nonzero(white)):
        if seen[y, x]:
            continue
        stack = [(y, x)]
        seen[y, x] = True
        points, border = [], set()
        while stack:
            cy, cx = stack.pop()
            points.append((cy, cx))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = cy+dy, cx+dx
                    if not (0 <= ny < height and 0 <= nx < width):
                        continue
                    if not white[ny, nx]:
                        border.add((ny, nx))
                    elif not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        left = min(x for _, x in points)
        right = max(x for _, x in points)
        # A narrow "1" has less perimeter than rounded digits. Check both
        # sides of the outline instead of requiring a dark-pixel proportion.
        center = (left+right)/2
        left_outline = sum(bool(dark[y, x]) for y, x in border if x < center)
        right_outline = sum(bool(dark[y, x]) for y, x in border if x > center)
        # Rim fragments and portrait highlights can have dark neighbors too,
        # but are much shorter than the integer font in these located fields.
        glyph_height = max(y for y, _ in points) - min(y for y, _ in points) + 1
        if left_outline and right_outline and glyph_height >= min_height:
            for y, x in points:
                keep[y, x] = True
    return keep


def read_number(ocr, rgb, roi, maximum, *, white_text=False, outlined_text=False, min_glyph_height=0):
    x, y, w, h = roi
    patch = np.ascontiguousarray(rgb[y:y+h, x:x+w, :3])
    if white_text:
        # The score is white text drawn over the moving idol portrait. Isolate
        # that font color before recognition; its dark outline is background.
        foreground = outlined_digit_mask(patch, min_height=min_glyph_height) if outlined_text else patch.min(axis=2) >= 245
        patch = np.repeat(np.where(foreground, 0, 255)[:, :, None], 3, axis=2).astype(np.uint8)
    # These ROIs already locate one number. Running a text detector again
    # splits outlined digits into their holes (26 -> 6, 78 -> 0/O).
    # Use Maa's line recognizer directly, without scaling or guessed digits.
    result = ocr.recognize_array(patch, only_rec=True)
    return integer_line(result, maximum), {'roi': list(roi), 'white_text': white_text,
                                          'outlined_text': outlined_text, 'line_recognition': result}


def player_score_roi(rgb):
    """Find the wide white frame around the player's portrait in the rank strip.

    Rival portraits are narrow and not white-framed. Require two vertical sides
    and a horizontal edge. Large score digits can cover the bottom corner;
    the top edge then anchors the fixed-height portrait instead.
    """
    white = np.all(rgb[40:125, 210:720, :3] >= 230, axis=2)
    # Extract long vertical runs using NumPy; the product Python environment
    # does not include OpenCV. Merge neighboring runs only when they overlap.
    components = []
    for x in range(white.shape[1]):
        transitions = np.diff(np.r_[False, white[:, x], False].astype(np.int8))
        for top, bottom in zip(np.flatnonzero(transitions == 1), np.flatnonzero(transitions == -1)):
            if bottom - top < 65:
                continue
            previous = next((part for part in reversed(components)
                             if part[2] == x and max(part[1], top) < min(part[3], bottom)), None)
            if previous is None:
                components.append([x, int(top), x+1, int(bottom)])
            else:
                previous[1], previous[2], previous[3] = min(previous[1], int(top)), x+1, max(previous[3], int(bottom))
    # Stage lights can touch a portrait border and widen its white component.
    # Its inner edge is still visible; use component edges and retain the
    # paired width + horizontal-border checks below.
    columns = sorted({edge + 210 for x, top, right, bottom in components
                      for edge in ((x,) if right-x <= 4 else (x, right-1))})
    # Glyph/portrait edges within the same left/right border cluster must not
    # create a second possible player. Some layouts also draw a separator just
    # left of the player; the inner sides locate the actual portrait border.
    groups = []
    for x in columns:
        if groups and x - groups[-1][-1] <= 15:
            groups[-1].append(x)
        else:
            groups.append([x])
    def border_rows(profile):
        # A horizontal border is a thin white run with an outer edge on both
        # sides. A solid light filling the whole probe is a surface, not a line.
        white = profile >= .90
        transitions = np.diff(np.r_[False, white, False].astype(np.int8))
        return [end - 1 for start, end in zip(np.flatnonzero(transitions == 1), np.flatnonzero(transitions == -1))
                if 0 < start < end < len(white) and end - start <= 4]

    choices = []
    for left_group, right_group in zip(groups, groups[1:]):
        left, right = left_group[-1], right_group[0]
        if not 110 <= right - left <= 145:
            continue
        # Two edges of one solid stage-light region are not two portrait
        # borders. A portrait has a non-white interior between its sides.
        if any(x + 210 <= left and right < end + 210 for x, _, end, _ in components):
            continue
        # The rank label covers the left of the top edge, but its right
        # corner is exposed. Anchor here first: a white score digit can look
        # like a lower corner and shift the crop upward, truncating the score.
        top = np.all(rgb[:30, right-28:right-4, :3] >= 230, axis=2).mean(axis=1)
        top_rows = np.flatnonzero(top >= .90)
        if top_rows.size:
            choices.append((max(0, left-1), int(top_rows[-1])+112, right-left+6, 48))
            continue
        # When the top is hidden, require the actual bottom-right corner.
        bottom = np.all(rgb[145:170, right-8:right+2, :3] >= 230, axis=2).mean(axis=1)
        rows = border_rows(bottom)
        if rows:
            y = 145 + int(rows[-1])
            choices.append((max(0, left-1), y-44, right-left+6, 48))
    return choices[0] if len(choices) == 1 else None


def read_bonus_turns(rgb, ocr):
    """The cyan +N pill adds turns to the main disc (e.g. 私がスター)."""
    roi = [90, 118, 70, 45]
    x, y, w, h = roi
    patch = rgb[y:y+h, x:x+w, :3].astype(np.int16)
    r, g, b = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    cyan = (b > 180) & (g > 125) & (r < 150) & (b-r > 65)
    if cyan.sum() < 12 or (patch.min(2) > 225).mean() <= .20:
        return 0, {'roi': roi, 'pill': False}
    # Verify the capsule's four white inner edges, outside its blue text.
    # Its white fill can merge with animated stage lights, so connected
    # component bounds are not a reliable way to locate this fixed widget.
    white = patch.min(2) > 225
    edges = ((24, 4, 48, 8), (24, 33, 48, 36), (10, 14, 15, 25), (59, 14, 62, 25))
    if any(white[top:bottom, left:right].mean() < .90 for left, top, right, bottom in edges):
        return 0, {'roi': roi, 'pill': False}
    result = ocr.recognize_array(rgb[y:y+h, x:x+w], only_rec=True)
    text = ''.join(unicodedata.normalize('NFKC', result.get('text', '')).split())
    value = int(text[1:]) if re.fullmatch(r'\+[1-9][0-9]?', text) else None
    return value, {'roi': roi, 'pill': True, 'line_recognition': result}


def read_hif_hud(rgb, ocr, *, kind='exam'):
    if not isinstance(rgb, np.ndarray) or rgb.ndim != 3 or rgb.shape[1] != 720 or rgb.shape[0] not in (1279, 1280):
        raise ValueError('HIF HUD requires an RGB 720x1280 game frame')
    if kind != 'exam':
        return {'stamina': None, 'genki': None, 'score': None, 'evidence': {'reason': 'lesson HUD requires calibrated actual frame'}}
    roi = player_score_roi(rgb)
    # No active rank frame means this is not a supported exam HUD. Never read
    # plausible numbers from a Home, schedule or lesson page as battle state.
    if roi is None:
        return {'stamina': None, 'genki': None, 'score': None, 'evidence': {'reason': 'active player frame not found'}}
    hp, hp_evidence = read_number(ocr, rgb, HP_ROI, 99)
    genki, genki_evidence = read_number(ocr, rgb, GENKI_ROI, 99999, white_text=True)
    # Score glyphs are about 30px tall; shorter outlined fragments belong to
    # the portrait/frame. Small buff-counter glyphs use their own mask above.
    score, score_evidence = read_number(ocr, rgb, roi, 99999999, white_text=True, outlined_text=True, min_glyph_height=16)
    remaining, turn_evidence = read_number(ocr, rgb, TURN_ROI, 99)
    extra, bonus_evidence = read_bonus_turns(rgb, ocr)
    turn_evidence.update(base=remaining, bonus=extra, bonus_evidence=bonus_evidence)
    remaining = remaining + extra if remaining is not None and extra is not None else None
    return {'stamina': hp, 'genki': genki, 'score': score,
            'remaining': remaining,
            'evidence': {'stamina': hp_evidence, 'genki': genki_evidence, 'score': score_evidence, 'remaining': turn_evidence}}
