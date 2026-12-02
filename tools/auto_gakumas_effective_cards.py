"""Reconcile selected-card effect text with catalog ASTs, without guessing ++.

The owned card and its current effect are separate: support enhancement does
not replace the card in the deck. Only numeric changes explicitly visible in
an otherwise identical description can be applied by this adapter.
"""
from __future__ import annotations

import re
import copy
import json
import dataclasses
import unicodedata


class EffectiveCardError(ValueError):
    pass


def expense_magnitude(text):
    """Read a fixed expense badge; the effect AST supplies resource/direction."""
    text = unicodedata.normalize('NFKC', text).strip()
    if not re.fullmatch(r'-?\d{1,2}', text):
        raise EffectiveCardError('Card expense magnitude is unreadable')
    return int(text.lstrip('-'))


def compact(text):
    text = unicodedata.normalize('NFKC', text)
    return ''.join(c for c in text if c.isalnum() or c in '+-%')


def description_text(text):
    # Lessons call the same score effect パラメータ; exams label it スコア.
    text = compact(text).replace('パラメータ', 'スコア')
    # The Japanese OCR model also emits the Chinese form of 増 in 増加.
    # This spelling normalization changes neither the effect nor its numbers.
    text = text.replace('增加', '増加').replace('消费', '消費')
    # Katakana タ and kanji 夕 share the printed shape; canonicalize the
    # complete turn word, leaving its numeric duration unchanged.
    text = text.replace('夕ーン', 'ターン')
    # The same card uses exam/stage wording in battle and lesson wording in
    # the catalog. Normalize the event name, preserving its timing/effect.
    text = text.replace('試験ステージ開始時', 'レッスン開始時')
    text = text.replace('試験ステージ中', 'レッスン中')
    for footer in ('重複不可', 'レッスン中1回', '試験・ステージ中1回'):
        text = text.replace(compact(footer), '')
    return text


def effect_text_lines(lines, *, box_key='bbox'):
    """Separate OCR'd effect icons from the full text label on the same row.

    A stat icon may be read as a short glyph or '+1'. Its center precedes the
    label; numeric values after labels and numbers on wrapped rows are text.
    """
    labels = ('体力', '好印象', 'やる気', '元気', '好調', '集中', 'スキルカード')

    def bounds(line):
        x, y, a, b = line[box_key]
        return (x, y, x+a, y+b) if box_key == 'box' else (x, y, a, b)

    result = []
    for line in lines:
        x, y, right, bottom = bounds(line)
        # Punctuation marks a wrapped phrase such as 時、, not a glyph icon.
        raw = unicodedata.normalize('NFKC', line['text']).strip()
        # A square stat icon can produce mixed Latin glyphs (e.g. SS, 1S2),
        # even though it occupies one icon box. Its following stat phrase
        # supplies the meaning; Latin prose elsewhere is retained.
        letter_icon = (raw.isascii() and raw.isalnum() and any(c.isalpha() for c in raw)
                       and right-x <= 1.5*(bottom-y))
        # OCR can render the same square glyph as digits (e.g. 155). Only
        # a tightly adjacent, complete stat label establishes this as an
        # icon; a standalone/wrapped number remains part of the effect.
        digit_icon = (len(raw) > 1 and raw.isascii() and raw.isdigit() and right-x <= 1.5*(bottom-y))
        icon_text = len(raw) <= 1 or bool(re.fullmatch(r'\+\d', raw)) or letter_icon or digit_icon
        numeric_icon = bool(re.fullmatch(r'\+?\d', raw))
        # Single-character grammatical continuations can wrap onto the next
        # effect row. They are words even without their original punctuation.
        if raw in ('時', '後', '前', '間', '中', '動', 'に', 'で', 'を', 'が', 'は', 'と', 'の'):
            icon_text = False
        if icon_text and any(
            len(compact(other['text'])) > 1
            and (not (numeric_icon or letter_icon or digit_icon) or compact(other['text']).startswith(labels))
            and (not digit_icon or -.5*(bottom-y) <= bounds(other)[0]-right <= .5*(bottom-y))
            and bounds(other)[0] > (x+right)/2
            and abs((bounds(other)[1]+bounds(other)[3]-y-bottom)/2) <= 12
            for other in lines
        ):
            continue
        result.append(line)
    return result


def detail_body(lines, *, preserve_lines=False):
    """Read the ordered effect rows beneath the selected card's type label."""
    labels = [line for line in lines if compact(line['text']).casefold() in ('mental', 'active', 'trouble')]
    if len(labels) != 1:
        raise EffectiveCardError('Selected card type label is not unique')
    top = labels[0]['bbox'][3]
    groups = []
    for line in sorted(effect_text_lines(lines), key=lambda item: (item['bbox'][1]+item['bbox'][3])/2):
        x, y, right, bottom = line['bbox']
        text = compact(line['text'])
        if y < top-3 or not text or text == '+':
            continue
        center = (y+bottom)/2
        if groups and abs(groups[-1][0]-center) <= 12:
            groups[-1][1].append((x, text))
        else:
            groups.append((center, [(x, text)]))
    return ('\n' if preserve_lines else '').join(''.join(text for _, text in sorted(row)) for _, row in groups)


def independent_card_use_last(row, text):
    """Canonicalize the displayed position of one unconditional extra use.

    The game can render this bullet before delayed effects while the catalog
    places it last. Other effects keep their order, including dependent gains.
    """
    parsed = json.loads(row['parsed_effects_json'])
    if json.dumps(parsed).count('"cardUsesRemaining"') != 1:
        return None
    actions = [action for block in parsed.get('actions', []) if set(block) == {'actions'}
               for action in block['actions']]
    if not any(action.get('lhs') == 'cardUsesRemaining' and action.get('op') == '+='
               and action.get('rhs', {}).get('type') == 'number' for action in actions):
        return None
    lines = text.splitlines()
    matches = [i for i, line in enumerate(lines) if re.fullmatch(r'スキルカード使用数追加\+\d+', compact(line))]
    if len(matches) != 1:
        return None
    index = matches[0]
    # A wrapped condition followed by an effect is not a standalone bullet.
    if index and re.search(r'(場合|とき|時|ターン|後|間)$', compact(lines[index-1])):
        return None
    return '\n'.join([*lines[:index], *lines[index+1:], lines[index]])


_ADDITIONS = {
    '好印象': 'goodImpressionTurns', 'やる気': 'motivation', '元気': 'genki',
    '集中': 'concentration', '好調': 'goodConditionTurns', 'パラメータ': 'score',
    'スコア': 'score', 'スキルカード使用数追加': 'cardUsesRemaining',
}


def _assignments(value, lhs, number):
    result = []
    if isinstance(value, dict):
        if (value.get('type') == 'assignment' and value.get('lhs') == lhs and value.get('op') == '+='
                and value.get('rhs') == {'type': 'number', 'value': number}):
            result.append(value['rhs'])
        for child in value.values():
            result.extend(_assignments(child, lhs, number))
    elif isinstance(value, list):
        for child in value:
            result.extend(_assignments(child, lhs, number))
    return result


def _score_ratios(value, source, number):
    found = []
    if isinstance(value, dict):
        rhs = value.get('rhs', {})
        if (number == 1 and value.get('type') == 'assignment' and value.get('lhs') == 'score'
                and value.get('op') == '+=' and rhs == {'type': 'identifier', 'name': source}):
            # The catalog omits multiplication by one for a printed 100%.
            value['rhs'] = rhs = {'type': 'binary', 'op': '*', 'left': rhs,
                                  'right': {'type': 'number', 'value': 1}}
        if (value.get('type') == 'assignment' and value.get('lhs') == 'score' and value.get('op') == '+='
                and rhs.get('type') == 'binary' and rhs.get('op') == '*'
                and rhs.get('left') == {'type': 'identifier', 'name': source}
                and rhs.get('right') == {'type': 'number', 'value': number}):
            found.append(rhs['right'])
        for child in value.values():
            found.extend(_score_ratios(child, source, number))
    elif isinstance(value, list):
        for child in value:
            found.extend(_score_ratios(child, source, number))
    return found


def _timed_impression_ratios(value, ratio, turns):
    found = []
    if isinstance(value, dict):
        if (value.get('type') == 'call' and value.get('name') == 'setGoodImpressionTurnsEffectBuff'
                and value.get('args') == [{'type': 'number', 'value': ratio}, {'type': 'number', 'value': turns}]):
            found.append(value['args'][0])
        for child in value.values():
            found.extend(_timed_impression_ratios(child, ratio, turns))
    elif isinstance(value, list):
        for child in value:
            found.extend(_timed_impression_ratios(child, ratio, turns))
    return found


def reconcile_description(row, observed, *, allow_leading_addition=True):
    """Return an AST copy whose changed numeric effects/costs are observed.

    Changed conditions and duplicate destinations are rejected. A base cost
    must identify one unconditional subtraction of the same resource. A score ratio
    can change only at its uniquely matched source-stat multiplication.
    A leading unconditional additive effect is read explicitly from the text;
    no effect is inferred from a '+' suffix.
    """
    from auto_gakumas_hand import kana_key
    expected = row['description']
    ordered_expected = independent_card_use_last(row, expected)
    ordered_observed = independent_card_use_last(row, observed)
    if ordered_expected is not None and ordered_observed is not None:
        expected, observed = ordered_expected, ordered_observed
    expected = description_text(expected)
    numbers = list(re.finditer(r'\d+', expected))
    pieces, cursor = [], 0
    for match in numbers:
        pieces.extend((re.escape(kana_key(expected[cursor:match.start()])), r'(\d+)'))
        cursor = match.end()
    pieces.append(re.escape(kana_key(expected[cursor:])))
    match = re.fullmatch(''.join(pieces), kana_key(description_text(observed)))
    if match is None:
        if allow_leading_addition:
            # Support enhancement may prepend a simple effect (e.g. 元気+1),
            # after the displayed cost but before the card's own actions.
            prefix = ''
            for line in row['description'].splitlines():
                line = description_text(line)
                if re.fullmatch(r'(体力|元気|やる気|好印象|集中|好調)消費\d+', line):
                    prefix += line
                else:
                    break
            text = description_text(observed)
            if text.startswith(prefix):
                for label, variable in _ADDITIONS.items():
                    extra = re.match(re.escape(label) + r'\+(\d{1,2})(?![\d%])', text[len(prefix):])
                    if extra is None:
                        continue
                    reduced = prefix + text[len(prefix) + extra.end():]
                    try:
                        parsed, edits = reconcile_description(dict(row, description=expected), reduced, allow_leading_addition=False)
                    except EffectiveCardError:
                        continue
                    value = int(extra[1])
                    parsed['actions'].insert(0, {'actions': [{'type': 'assignment', 'lhs': variable, 'op': '+=',
                                                            'rhs': {'type': 'number', 'value': value}}]})
                    return parsed, [{'variable': variable, 'before': 0, 'after': value, 'kind': 'added'}, *edits]
        raise EffectiveCardError('Observed effect structure does not match the catalog')
    parsed = json.loads(row['parsed_effects_json'])
    edits = []
    for token, observed_value in zip(numbers, match.groups()):
        before, after = int(token.group()), int(observed_value)
        if before == after:
            continue
        prefix = expected[:token.start()]
        cost_resource = re.fullmatch(r'(体力|元気|やる気|好印象|集中|好調)消費', prefix)
        if cost_resource:
            lhs = {'体力': 'stamina', **_ADDITIONS}[cost_resource[1]]
            costs = parsed.get('cost', [])
            if (len(costs) != 1 or costs[0].get('conditions')
                    or len(costs[0].get('actions', [])) != 1):
                raise EffectiveCardError('Observed cost has no unique unconditional AST destination')
            action = costs[0]['actions'][0]
            if action != {'type': 'assignment', 'lhs': lhs, 'op': '-=', 'rhs': {'type': 'number', 'value': before}}:
                raise EffectiveCardError('Observed cost does not match the catalog resource')
            edits.append((action['rhs'], before, after, 'cost:' + lhs))
            continue
        duration = re.match(r'%(\d+)ターン', expected[token.end():])
        if prefix.endswith('好印象強化+') and duration:
            destinations = _timed_impression_ratios(parsed.get('actions', []), before / 100, int(duration[1]))
            if len(destinations) != 1:
                raise EffectiveCardError('Observed timed buff ratio has no unique AST destination')
            edits.append((destinations[0], before / 100, after / 100, 'goodImpressionEffectRatio'))
            continue
        ratio = next((variable for label, variable in _ADDITIONS.items()
                      if prefix.endswith(label + 'の') and expected[token.end():].startswith('%分スコア上昇')), None)
        if ratio is not None:
            destinations = _score_ratios(parsed.get('actions', []), ratio, before / 100)
            if len(destinations) != 1:
                raise EffectiveCardError('Observed score ratio has no unique AST destination')
            edits.append((destinations[0], before / 100, after / 100, 'scoreRatio:' + ratio))
            continue
        names = [name for name in _ADDITIONS if prefix.endswith(name+'+')]
        if len(names) != 1 or expected[token.end():token.end()+1] == '%':
            raise EffectiveCardError('Observed change is not a modeled additive effect')
        lhs = _ADDITIONS[names[0]]
        destinations = _assignments(parsed.get('actions', []), lhs, before)
        if len(destinations) != 1:
            raise EffectiveCardError('Observed numeric change has no unique AST destination')
        edits.append((destinations[0], before, after, lhs))
    # Resolve against the original AST before changing values (3->4, 4->5).
    for target, _, after, _ in edits:
        target['value'] = after
    return parsed, [{'variable': lhs, 'before': before, 'after': after} for _, before, after, lhs in edits]


def effective_config(original, template, parsed, observed_title):
    """Copy effect fields while retaining owned identity and memory hooks."""
    return dataclasses.replace(
        original, name=observed_title, parsed_effects=copy.deepcopy(parsed),
        dsl_actions=template.dsl_actions, dsl_conditions=template.dsl_conditions,
        dsl_cost=template.dsl_cost, dsl_effects=template.dsl_effects,
    )


def resolve_detail_frame(db, owned_ids, ocr, pixels, *, card_box=None):
    lines = ocr.recognize_array(pixels[300:820, 95:630])['lines']
    row, effect = resolve_detail(db, owned_ids, lines)
    if effect is not None:
        from auto_gakumas_hand import _catalog, title_key, canonical_card_title
        names = [card['name'] for card in _catalog(db)]
        titles = [line for line in lines if title_key(canonical_card_title(line['text'], names) or line['text']) == title_key(row['name'])]
        if len(titles) != 1:
            raise EffectiveCardError('Selected effect title position is not unique')
        top = 300 + titles[0]['bbox'][1] - 7
        cost_patch = pixels[top:top+39, 573:618]
        cost = ocr.recognize_array(cost_patch, only_rec=True)
        text = unicodedata.normalize('NFKC', cost.get('text', '')).strip()
        if not text and card_box is not None and (cost_patch.min(axis=2) >= 245).mean() > .98:
            # A base cost of zero has no header badge, but the selected card
            # still prints 0. A discounted nonzero card keeps its header cost.
            x, y, width, height = map(int, card_box)
            if not (0 <= x < x+width <= 720 and 780 <= y < 1000 and 200 <= height <= 290):
                raise EffectiveCardError('Selected zero-cost card position is invalid')
            footer = ocr.recognize_array(pixels[y+height-112:y+height-57, x+width-50:min(720, x+width+10)], only_rec=True)
            from auto_gakumas_hud import integer_line
            if integer_line(footer, 99) == 0:
                text = '-0'
        effect['observed_cost'] = expense_magnitude(text)
        if any(edit['variable'].startswith('cost:') and edit['after'] != effect['observed_cost'] for edit in effect['edits']):
            raise EffectiveCardError('Selected cost text disagrees with its expense badge')
    return row, effect


def bind_hand_copies(db, owned_ids, rows, effects, read_detail):
    """Bind verified current effects to conserved owned-card multiplicities."""
    from collections import Counter
    available = Counter(owned_ids)
    result, overlays = dict(rows), dict(effects)
    for index, row in rows.items():
        if available[row['id']] > 0:
            available[row['id']] -= 1
            continue
        bases = [cid for cid, count in available.items() if count > 0
                 and db.get_card_by_id(cid).get('upgraded_id') == row['id']]
        if len(bases) != 1:
            raise EffectiveCardError('完整手牌数量与持有牌组不一致')
        original, effect = read_detail(index, bases)
        if effect is None or effect['template_id'] != row['id']:
            raise EffectiveCardError('未确认普通副本的当前强化效果')
        result[index], overlays[index] = original, effect
        available[original['id']] -= 1
    return result, overlays


def resolve_detail(db, owned_ids, lines):
    """Resolve the owned variant separately from its previewed effect template."""
    owned = {cid: db.get_card_by_id(cid) for cid in set(owned_ids)}
    labels = [line for line in lines if compact(line['text']).casefold() in ('mental', 'active', 'trouble')]
    if len(labels) != 1:
        raise EffectiveCardError('Selected card type label is not unique')
    type_y = labels[0]['bbox'][1]
    from auto_gakumas_hand import _catalog, title_key, canonical_card_title
    names = [row['name'] for row in _catalog(db)]
    titles = [canonical_card_title(line['text'], names) or line['text']
              for line in lines if line['bbox'][3] <= type_y+3]
    matches = [(row, title) for row in owned.values() for title in titles
               if title_key(row['name']).rstrip('+') == title_key(title).rstrip('+')]
    exact = [(row, title) for row, title in matches if title_key(row['name']) == title_key(title)]
    if exact:
        matches = exact
    elif len(matches) > 1:
        # A support-enhanced 'X++' uses the upgraded X+ template. The deck
        # may contain both X and X+; stripping every plus makes those two
        # catalog variants collide. Keep the observed upgrade tier here,
        # then bind_hand_copies conserves the owned multiplicities below.
        upgraded = [(row, title) for row, title in matches
                    if title.endswith('++') and compact(row['name']).endswith('+')
                    and row.get('upgraded')]
        if len(upgraded) == 1:
            matches = upgraded
    if len(matches) != 1:
        raise EffectiveCardError('Selected title does not uniquely identify an owned variant')
    original, title = matches[0]
    exact_title = title_key(title) == title_key(original['name'])
    body = detail_body(lines, preserve_lines=True)
    templates = [original]
    if not exact_title and original.get('upgraded_id'):
        templates.append(db.get_card_by_id(original['upgraded_id']))
    resolved = []
    for template in templates:
        try:
            parsed, edits = reconcile_description(template, body)
        except EffectiveCardError:
            continue
        resolved.append((len(edits), template, parsed, edits))
    if not resolved:
        raise EffectiveCardError(f'未能核对「{title}」的当前效果')
    _, template, parsed, edits = min(resolved, key=lambda item: item[0])
    if exact_title and not edits:
        return original, None
    row = dict(original, name=title, description=body)
    return row, {'owned_id': original['id'], 'template_id': template['id'], 'name': title,
                 'parsed_effects': parsed, 'edits': edits}
