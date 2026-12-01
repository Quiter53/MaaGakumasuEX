"""Read a complete 720×1280 hand with EX's unchanged Maa detector.

The external planner needs exact variants, including unusable cards. A base
identity inferred from covered artwork/title is insufficient for its simulator.
This module therefore reports incomplete hands instead of returning a subset.
"""
from __future__ import annotations

import dataclasses
import unicodedata

import numpy as np


class HandReadError(ValueError):
    def __init__(self, message, slots=()):
        super().__init__(message)
        self.slots = list(slots)


def title_key(text):
    """Ignore typography, but preserve the upgrade suffix in the identity."""
    normalized = unicodedata.normalize('NFKC', text).casefold()
    # OCR cannot distinguish the identically drawn hiragana/katakana へ/ヘ.
    # Compare kana in one script; catalog collisions still remain ambiguous.
    normalized = ''.join(chr(ord(c) + 0x60) if '\u3041' <= c <= '\u3096' else c for c in normalized)
    return ''.join(c for c in normalized if c.isalnum() or c == '+')


def _catalog(db):
    # Support/signature/generated cards may cross plans. Plan-only filtering
    # incorrectly rejects those acquired during the same produce session.
    cached = getattr(db, '_ex_hand_catalog', None)
    if cached is None:
        rows = {}
        for plan in ('sense', 'logic', 'anomaly'):
            rows.update({int(row['id']): row for row in db.get_cards_for_plan(plan)})
        cached = list(rows.values())
        db._ex_hand_catalog = cached
    return cached


def _slots(ocr, rgb):
    from maa.pipeline import JNeuralNetworkDetect

    node = ocr.resource.get_node_data('ProduceRecognitionCards')['recognition']
    if node['type'] != 'NeuralNetworkDetect' or node['param'].get('model') != 'cards.onnx':
        raise HandReadError('实验手牌读取需要原 ProduceRecognitionCards 检测器')
    fields = {field.name for field in dataclasses.fields(JNeuralNetworkDetect)}
    params = {key: value for key, value in node['param'].items() if key in fields}
    result = ocr.tasker.post_recognition(
        'NeuralNetworkDetect', JNeuralNetworkDetect(**params), np.ascontiguousarray(rgb[:, :, :3][:, :, ::-1])
    ).wait().get()
    if not result or not result.nodes:
        raise HandReadError('原手牌检测器未返回结果')
    rows = sorted(result.nodes[0].recognition.all_results, key=lambda row: float(row.score), reverse=True)
    slots = []
    for row in rows:
        if row.label not in ('cards', 'suggestions', 'useless') or float(row.score) < 0.5:
            continue
        x, y, width, height = map(int, row.box)
        # Same geometry rules as EX hand_identity/frame_geometry, without
        # importing custom.__init__ and registering an extra AgentServer.
        if 220 < width <= 260 and 235 <= height <= 260 and float(row.score) >= 0.8:
            width = 188
        if not (780 <= y <= 1000 and 140 <= width <= 220 and 200 <= height <= 290):
            continue
        if x < 0 or x + width > rgb.shape[1] or y + height > rgb.shape[0]:
            continue
        if any(abs(x - slot['box'][0]) < 30 and abs(y - slot['box'][1]) < 20 for slot in slots):
            continue
        slots.append({'box': [x, y, width, height], 'label': row.label, 'score': float(row.score)})
    return sorted(slots, key=lambda slot: slot['box'][0])


def _resolve_title(lines, catalog, visible_right):
    exact = {}
    possible = set()
    for line in lines:
        key = title_key(line['text'])
        if not key:
            continue
        for row in catalog:
            expected = title_key(row['name'])
            if expected == key:
                # A base name whose final glyph touches a covering card cannot
                # establish that there is no '+' just behind that card.
                bounds = line['bbox']
                suffix_space = max(8, (bounds[3] - bounds[1]) * 0.4)
                if row.get('upgraded_id') and bounds[2] + suffix_space >= visible_right:
                    possible.update((int(row['id']), int(row['upgraded_id'])))
                else:
                    exact[int(row['id'])] = row
            elif len(key) >= 3 and expected.startswith(key):
                possible.add(int(row['id']))
    if len(exact) == 1:
        return next(iter(exact.values())), []
    return None, sorted(set(exact) | possible)


def _one_character_edit(a, b):
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    if len(a) > len(b):
        a, b = b, a
    return len(b) == len(a) + 1 and any(a == b[:i] + b[i + 1:] for i in range(len(b)))


def detail_title_agrees(observed, full, catalog, *, covered=False, clipped_right=False):
    """Cross-check a verified full tooltip against a small OCR title typo.

    The tooltip supplies the exact variant. One-character OCR edits are only
    accepted for long titles unique across card families.
    """
    observed, full = title_key(observed), title_key(full)
    # A tiny '+' is often recognized as 十. Only a separately verified
    # full tooltip may establish that suffix; small-title OCR alone may not.
    if full.endswith('+') and observed.endswith('十'):
        observed = observed[:-1] + '+'
    if observed == full:
        return True
    # OCR may turn a glyph cut by the covering card into another character
    # (コ -> ニ). Compare only the intact prefix when its last OCR glyph
    # touches that actual occlusion boundary. The full tooltip supplies ID.
    if covered and clipped_right and len(observed) >= 4:
        prefix = observed[:-1]
        families = {title_key(row['name']).rstrip('+') for row in catalog
                    if title_key(row['name']).startswith(prefix)}
        if full.startswith(prefix) and families == {full.rstrip('+')}:
            return True
    compared = full[:len(observed)] if covered and len(observed) < len(full) else full
    # Small kana text can lose or gain dakuten. A complete selected tooltip
    # still supplies identity; reject any collision in the catalog prefix.
    def unvoiced(value):
        return ''.join(c for c in unicodedata.normalize('NFD', value) if c not in ('\u3099', '\u309a'))
    if len(observed) >= 3 and unvoiced(observed) == unvoiced(compared):
        families = {title_key(row['name']).rstrip('+') for row in catalog
                    if unvoiced(title_key(row['name'])[:len(observed)] if covered else title_key(row['name'])) == unvoiced(observed)}
        return families == {full.rstrip('+')}
    if min(len(observed), len(compared)) < 6 or not _one_character_edit(observed, compared):
        return False
    families = {title_key(row['name']).rstrip('+') for row in catalog
                if _one_character_edit(observed, title_key(row['name'])[:len(observed)] if covered else title_key(row['name']))}
    return families == {full.rstrip('+')}


def join_title_fragments(lines):
    """Reassemble OCR boxes on one printed line, preserving separate rows."""
    groups = []
    for line in sorted(lines, key=lambda row: (row['bbox'][1] + row['bbox'][3]) / 2):
        left, top, right, bottom = line['bbox']
        center = (top + bottom) / 2
        if groups and abs(groups[-1][0] - center) <= 10:
            groups[-1][1].append(line)
        else:
            groups.append((center, [line]))
    result = []
    for _, group in groups:
        group.sort(key=lambda row: row['bbox'][0])
        result.append({'text': ''.join(row['text'] for row in group),
                       'bbox': [min(row['bbox'][0] for row in group), min(row['bbox'][1] for row in group),
                                max(row['bbox'][2] for row in group), max(row['bbox'][3] for row in group)]})
    return result


def selected_marker_count(ocr, rgb, box):
    """Match the runtime collector's SELECT text inside this card's footer."""
    x, _, width, _ = box
    footer = ocr.recognize_array(rgb[1090:1170, x:x+width])
    return sum('select' in title_key(line['text']) and 0 <= (line['bbox'][0]+line['bbox'][2])/2 <= width
               for line in footer['lines'])


def read_hand(ocr, rgb, db, plan, *, effective_rows=None):
    """Return upstream RecognizedCards only when every detected slot is exact.

    All recognition uses this RGB frame. No controller inputs, artwork identity,
    implicit base variants or partial-hand observations are used.
    """
    from demo.schemas import BoundingBox, RecognizedCard

    if rgb.ndim != 3 or rgb.shape[1] != 720 or rgb.shape[0] not in (1279, 1280):
        raise HandReadError('手牌读取需要 720×1280 游戏原图（允许 1279 高度）')
    if plan not in ('sense', 'logic', 'anomaly'):
        raise HandReadError(f'未知策略类型：{plan}')
    slots = _slots(ocr, rgb)
    if not 1 <= len(slots) <= 5:
        raise HandReadError(f'无法确认完整手牌：检测到 {len(slots)} 个槽位', slots)
    catalog = _catalog(db)
    cards, unknown = [], []
    for index, slot in enumerate(slots):
        x, y, width, height = slot['box']
        top, bottom = y + height - 40, min(rgb.shape[0], y + height + 4)
        # A detector box edge is not an occluding card. Long complete names
        # legitimately reach it; only a neighboring card can hide a '+' suffix.
        visible_right = rgb.shape[1] + 1
        cover_bottom = bottom
        if index + 1 < len(slots):
            nx, ny, nw, nh = slots[index + 1]['box']
            if nx < x + width and ny < bottom and ny + nh > top:
                visible_right = nx
                cover_bottom = ny + nh
        if visible_right < x + width and cover_bottom < bottom:
            # A selected neighbor rises above this title. Only its rectangle
            # covers the card: the suffix below its bottom edge remains visible.
            # Remove the neighbor's pixels, not that entire horizontal column.
            title_pixels = rgb[top:bottom, x:x+width].copy()
            title_pixels[:max(0, cover_bottom-top), visible_right-x:] = 255
        else:
            title_pixels = rgb[top:bottom, x:min(x+width, visible_right)]
        result = ocr.recognize_array(title_pixels)
        lines = []
        for line in result.get('lines', []):
            left, y1, right, y2 = line['bbox']
            if x + (left + right) / 2 >= visible_right:
                continue  # A neighboring title inside the overlapping NN box.
            lines.append({'text': line['text'], 'bbox': [x + left, top + y1, x + right, top + y2]})
        lines = join_title_fragments(lines)
        row, possible = _resolve_title(lines, catalog, visible_right)
        supplied = (effective_rows or {}).get(index)
        if supplied is not None:
            def matches_detail(line):
                observed, full = title_key(line['text']), title_key(supplied['name'])
                # NN boxes locate cards, not the exact painted edge. A clipped
                # glyph can end several pixels before that box. Use the same
                # glyph-sized space as the upgrade-suffix visibility check.
                glyph_space = max(8, (line['bbox'][3] - line['bbox'][1]) * .4)
                return detail_title_agrees(observed, full, catalog, covered=visible_right < rgb.shape[1],
                                           clipped_right=line['bbox'][2] + glyph_space >= visible_right) or (
                    visible_right < rgb.shape[1] and len(observed) >= 3 and full.startswith(observed))
            if not any(matches_detail(line) for line in lines):
                raise HandReadError(f'展开详情与当前手牌名称不同（第 {index + 1} 格）', slots)
            row, possible = supplied, []
        slot['ocr'] = lines
        slot['possible_ids'] = possible
        slot['card_id'] = int(row['id']) if row else None
        if row is None:
            unknown.append(index + 1)
            continue
        playable = slot['label'] != 'useless'
        cards.append(RecognizedCard(
            card_id=int(row['id']), name=row['name'], upgraded=bool(row.get('upgraded')),
            bbox=BoundingBox.from_xywh(x, y, width, height), playable=playable, visual_playable=playable,
            dsl_summary=row.get('description') or '', type=row.get('type') or 'active', rarity=row.get('rarity') or 'N',
        ))
    if unknown:
        raise HandReadError(f'手牌第 {", ".join(map(str, unknown))} 格的完整卡名或强化版本未确认', slots)
    # Selection raises the card and adds a SELECT label beneath it. Preserve it
    # for the caller rather than treating the raised geometry as another slot.
    footer = ocr.recognize_array(rgb[1090:1170, :720])
    for line in footer.get('lines', []):
        if title_key(line['text']) != 'select':
            continue
        left, top, right, bottom = line['bbox']
        cx, cy = (left + right) / 2, 1090 + (top + bottom) / 2
        matches = [card for card in cards if card.bbox.xmin <= cx <= card.bbox.xmax and 0 <= cy - card.bbox.ymax <= 55]
        if len(matches) == 1:
            matches[0].selected = True
    return cards
