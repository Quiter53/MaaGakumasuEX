"""Read the 720x1280 exam HUD without upstream's 1600p layout assumptions.

Input is RGB, as required by MaaOCR.recognize_array. Missing, contradictory or
unanchored numbers remain None; this module does not supply previous/default
values. Player score is isolated by the active portrait frame, not rank or max.
"""
from __future__ import annotations

import re
import unicodedata

import numpy as np
from PIL import Image

HP_ROI = (578, 207, 95, 44)
GENKI_ROI = (610, 165, 110, 48)


def integer_line(result, maximum):
    values = []
    for line in result.get('lines', []):
        text = unicodedata.normalize('NFKC', str(line.get('text', ''))).strip()
        # These crops contain only one numeric field. Ignore nonnumeric OCR
        # from the animated background; the same number must still agree at
        # native and enlarged resolution. A numeric-context O is zero.
        text = text.strip('♡♥❤\ufe0f ').replace('O', '0').replace('o', '0')
        if not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', text):
            continue
        value = int(text.replace(',', ''))
        if not 0 <= value <= maximum:
            return None
        values.append(value)
    return values[0] if len(values) == 1 else None


def read_number(ocr, rgb, roi, maximum):
    x, y, w, h = roi
    patch = np.ascontiguousarray(rgb[y:y+h, x:x+w, :3])
    native = ocr.recognize_array(patch)
    larger = np.asarray(Image.fromarray(patch).resize((w*3, h*3), Image.Resampling.BICUBIC))
    scaled = ocr.recognize_array(larger)
    a, b = integer_line(native, maximum), integer_line(scaled, maximum)
    return (a if a is not None and a == b else None), {'roi': list(roi), 'native': native, 'scaled': scaled}


def player_score_roi(rgb):
    """Find the wide white frame around the player's portrait in the rank strip.

    Rival portraits are narrow and not white-framed. Its two vertical sides and
    bottom-right corner must all be present. Large score digits can cover most
    of the bottom border, while the unfilled right end of the bar stays visible.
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
    columns = sorted(x + 210 for x, top, right, bottom in components if right - x <= 4)
    # Glyph/portrait edges within the same left/right border cluster must not
    # create a second possible player. Some layouts also draw a separator just
    # left of the player; the inner sides locate the actual portrait border.
    groups = []
    for x in columns:
        if groups and x - groups[-1][-1] <= 15:
            groups[-1].append(x)
        else:
            groups.append([x])
    choices = []
    for left_group, right_group in zip(groups, groups[1:]):
        left, right = left_group[-1], right_group[0]
        if not 110 <= right - left <= 145:
            continue
        bottom = np.all(rgb[145:170, right-20:right+2, :3] >= 230, axis=2).mean(axis=1)
        rows = np.flatnonzero(bottom >= .90)
        if rows.size:
            y = 145 + int(rows[-1])
            choices.append((max(0, left-1), y-44, right-left+6, 48))
    return choices[0] if len(choices) == 1 else None


def read_hif_hud(rgb, ocr):
    if not isinstance(rgb, np.ndarray) or rgb.ndim != 3 or rgb.shape[1] != 720 or rgb.shape[0] not in (1279, 1280):
        raise ValueError('HIF HUD requires an RGB 720x1280 game frame')
    roi = player_score_roi(rgb)
    # No active rank frame means this is not a supported exam HUD. Never read
    # plausible numbers from a Home, schedule or lesson page as battle state.
    if roi is None:
        return {'stamina': None, 'genki': None, 'score': None, 'evidence': {'reason': 'active player frame not found'}}
    hp, hp_evidence = read_number(ocr, rgb, HP_ROI, 99)
    genki, genki_evidence = read_number(ocr, rgb, GENKI_ROI, 99999)
    score, score_evidence = read_number(ocr, rgb, roi, 99999999)
    return {'stamina': hp, 'genki': genki, 'score': score,
            'evidence': {'stamina': hp_evidence, 'genki': genki_evidence, 'score': score_evidence}}
