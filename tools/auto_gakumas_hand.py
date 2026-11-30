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


def read_hand(ocr, rgb, db, plan):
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
        visible_right = x + width
        if index + 1 < len(slots):
            nx, ny, nw, nh = slots[index + 1]['box']
            if ny < bottom and ny + nh > top:
                visible_right = min(visible_right, nx)
        result = ocr.recognize_array(rgb[top:bottom, x:x + width])
        lines = []
        for line in result.get('lines', []):
            left, y1, right, y2 = line['bbox']
            if x + (left + right) / 2 >= visible_right:
                continue  # A neighboring title inside the overlapping NN box.
            lines.append({'text': line['text'], 'bbox': [x + left, top + y1, x + right, top + y2]})
        row, possible = _resolve_title(lines, catalog, visible_right)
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
