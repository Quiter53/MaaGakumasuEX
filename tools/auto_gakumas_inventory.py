"""Build policy inventory from captured live panels, without game input."""
from __future__ import annotations

import re
import json
import argparse
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from PIL import Image
from auto_gakumas_hand import _catalog, title_key, canonical_card_title


def compact(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text) if c.isalnum() or c == '+')


def joined(lines):
    groups = []
    for line in sorted(lines, key=lambda r: r['box'][1]+r['box'][3]/2):
        x, y, w, h = line['box']
        center = y+h/2
        if groups and abs(groups[-1][0]-center) <= 12:
            groups[-1][1].append((x, line['text']))
        else:
            groups.append((center, [(x, line['text'])]))
    return ''.join(text for _, group in groups for _, text in sorted(group))


def exact_card(db, title):
    catalog = _catalog(db)
    canonical = canonical_card_title(title, [row['name'] for row in catalog])
    matches = [row for row in catalog if canonical is not None and title_key(row['name']) == title_key(canonical)]
    if len(matches) != 1:
        raise ValueError(f'卡片版本未唯一确认：{title}')
    return matches[0]


def owned_cost(record):
    """Read the magnitude from the fixed expense field of an owned card.

    OCR may omit the tiny minus over the heart/diamond. The effect AST
    identifies the spent resource and direction; this field supplies its
    numeric magnitude, never a signed effect or a guessed catalog value.
    """
    from auto_gakumas_effective_cards import expense_magnitude

    texts = [r['text'] for r in record['cost']]
    if len(texts) != 1:
        raise ValueError('持有牌费用数值未确认')
    return expense_magnitude(texts[0])


def inventory_card(db, record):
    """Separate an owned upgraded card from its current support enhancement.

    The drawer prints extra '+' characters for a current effect, not another
    catalog ID. Verify its full effect before retaining the upgraded identity;
    the hand adapter reads and applies the current cost/effect before search.
    """
    title = record['title']
    if not title.endswith('++'):
        return exact_card(db, title)
    row = exact_card(db, title.rstrip('+') + '+')
    effect = record.get('current_effect')
    if not effect or effect.get('source') != 'owned_effect':
        raise ValueError('当前强化卡缺少完整效果：' + title)
    from auto_gakumas_effective_cards import reconcile_description
    parsed, edits = reconcile_description(row, joined(owned_effect_lines(effect)))
    cost = owned_cost(effect)
    if any(edit['variable'].startswith('cost:') and edit['after'] != cost for edit in edits):
        raise ValueError('当前强化卡的费用正文与数值栏不一致：' + title)
    actions = parsed.get('cost', [])
    if len(actions) != 1 or len(actions[0].get('actions', [])) != 1:
        raise ValueError('当前强化卡费用结构未接入：' + title)
    assignment = actions[0]['actions'][0]
    if assignment.get('op') != '-=' or assignment.get('rhs', {}).get('type') != 'number':
        raise ValueError('当前强化卡费用结构未接入：' + title)
    return row


def customization_levels(db, row, record):
    if record.get('source') == 'owned_effect':
        return customization_from_owned_effect(db, row, record)
    rgb = np.array(Image.open(record['frame_path']).convert('RGB'))
    available = json.loads(row['available_customization_ids_json'])
    levels = {}
    for cid in available:
        spec = db.get_customization_by_id(cid)
        labels = [line for line in record['lines'] if compact(line['text']) == compact(spec['name'])]
        if len(labels) != 1:
            raise ValueError(f'专精选项未完整读取：{row["name"]} / {spec["name"]}')
        x, y, w, h = labels[0]['box']
        left = 35 + int((x+w/2-35)//220)*220
        patch = rgb[y+h:y+h+55, left+150:left+212].astype('int16')
        r, g, b = (patch[:, :, i] for i in range(3))
        checked = ((b > 210) & (g > 120) & (g < 235) & (r < 90)).sum() >= 100
        if checked:
            if spec['max_level'] != 1:
                raise ValueError(f'多层专精需要读取等级：{spec["name"]}')
            levels[str(cid)] = 1
    counts = [re.search(r'カスタマイズ可能数(\d+)(\d+)$', compact(line['text'])) for line in record['lines']]
    counts = [match for match in counts if match]
    if len(counts) != 1 or int(counts[0][1]) != sum(levels.values()):
        raise ValueError('专精已勾选效果与界面总层数不一致')
    return {'levels': levels, 'evidence': record['frame_path']}


def owned_effect_lines(record):
    from auto_gakumas_effective_cards import effect_text_lines
    return effect_text_lines(record['lines'], box_key='box')


def customization_from_owned_effect(db, row, record):
    """Match the complete visible effect to one official option combination."""
    from itertools import product

    from demo.sim.battle_simulator import _make_card_config
    from auto_gakumas_effective_cards import reconcile_description
    counts = [compact(r['text']) for r in record['count']]
    if len(counts) != 1 or not re.fullmatch(r'[1-9]', counts[0]):
        raise ValueError('持有牌专精层数未确认')
    count = int(counts[0])
    parsed, _ = reconcile_description(row, joined(owned_effect_lines(record)))
    cost = owned_cost(record)
    if len(parsed.get('cost', [])) != 1 or len(parsed['cost'][0].get('actions', [])) != 1:
        raise ValueError('持有牌专精费用未确认')
    assignment = parsed['cost'][0]['actions'][0]
    if assignment.get('op') != '-=' or assignment.get('rhs', {}).get('type') != 'number':
        raise ValueError('持有牌费用结构未接入')
    assignment['rhs']['value'] = cost
    options = [db.get_customization_by_id(cid) for cid in json.loads(row['available_customization_ids_json'])]
    matches = []
    for levels in product(*(range(int(option['max_level'])+1) for option in options)):
        if sum(levels) != count:
            continue
        chosen = {option['id']: level for option, level in zip(options, levels) if level}
        cfg = _make_card_config(db, row['id'], customizations=chosen)
        if (cfg.parsed_effects == parsed and cfg.force_initial_hand == bool(row['force_initial_hand'])
                and cfg.limit_count == row['limit_count']):
            matches.append(chosen)
    if len(matches) != 1:
        raise ValueError('当前完整效果未唯一对应专精选项')
    return {'levels': {str(k): v for k, v in matches[0].items()}, 'evidence': record['frame_path']}


def memory_hooks(db, pages):
    hooks = {}
    for page in pages:
        lines = page['lines']
        starts = [line for line in lines if compact(line['text']).startswith('試験ごとに')]
        for line in starts:
            y = line['box'][1]
            endings = [r for r in lines if y < r['box'][1] < y+170 and 'HIF専用' in compact(r['text'])]
            if not endings:
                continue  # Read the full block on its overlapping next page.
            end = min(r['box'][1] for r in endings)
            text = compact(joined([r for r in lines if y-8 <= r['box'][1] <= end+5]))
            match = re.fullmatch(r'試験ごとに以降(\d+)回まで(.+?)使用後スキルカード使用数追加\+(\d+)スキルカードを引くHIF専用重複発動不可', text)
            if match is None or match[3] != '1':
                raise ValueError(f'未接入的回忆触发效果：{text}')
            card = exact_card(db, match[2])
            value = {'free_extra_use_first_play': True, 'extra_use_limit': int(match[1]), 'draw_on_play': 1}
            prior = hooks.setdefault(str(card['id']), value)
            if prior != value:
                raise ValueError('重复读取的回忆效果不一致')
    return hooks


def profile_state(db, profile):
    lines = profile['lines']
    titles = {title_key(line['text']) for line in lines}
    idols = [row for row in db.get_p_idols() if title_key(row['title']) in titles and title_key(row['idol_name']) in titles]
    if len(idols) != 1:
        raise ValueError('编成页偶像和卡名未唯一确认')
    stats = {}
    for name, left, right in (('vocal', 190, 305), ('dance', 350, 450), ('visual', 455, 610), ('max_stamina', 625, 690)):
        values = [re.search(r'(\d+)$', compact(line['text'])) for line in lines
                  if left <= line['box'][0]+line['box'][2]/2 <= right
                  and 335 <= line['box'][1]+line['box'][3]/2 <= 380 and '%' not in line['text']]
        values = [int(value[1]) for value in values if value]
        if len(values) != 1 or not 1 <= values[0] <= (99 if name == 'max_stamina' else 3200):
            raise ValueError(f'编成页属性未确认：{name}')
        stats[name] = values[0]
    return idols[0], stats


def schedule_state(record):
    lines = record['lines']
    stats = {}
    # Each numeric field starts after its coloured attribute icon. Testing a
    # line's centre included icon OCR (e.g. the visual icon read as "93").
    for key, left, right in (('vocal', 140, 285), ('dance', 320, 455), ('visual', 500, 625)):
        values = [re.search(r'(\d+)$', compact(r['text'])) for r in lines
                  if left <= r['box'][0] and r['box'][0]+r['box'][2] <= right
                  and 270 <= r['box'][1]+r['box'][3]/2 <= 310 and '%' not in r['text']]
        values = [int(match[1]) for match in values if match]
        if len(values) != 1 or not 1 <= values[0] <= 3200:
            raise ValueError(f'日程当前属性未确认：{key}')
        stats[key] = values[0]
    header = compact(joined([r for r in lines if r['box'][0] < 215 and r['box'][1] < 150]))
    match = re.search(r'ラウンド([12])', header)
    if match:
        week = 7 if match[1] == '1' else 9
    elif 'インターバル' in header:
        week = 8
    else:
        # Read the day field below its heading. The blue separator between
        # them can be recognized as X; it is not part of either field.
        days = [re.fullmatch(r'([1-6])日', compact(r['text'])) for r in lines
                if r['box'][0]+r['box'][2]/2 < 180 and 85 <= r['box'][1]+r['box'][3]/2 < 145]
        days = [int(match[1]) for match in days if match]
        if '本戦まで' not in header or len(days) != 1:
            raise ValueError(f'HIF 日程轮次未确认：{header}')
        week = 7-days[0]
    return stats, week


SUPPORT_ITEMS = ('寝心地は良好', '迷子のゆくえ', '天川ラーメン巡り')
PREPARATION_ITEMS = ('花ロボ（黄）',)


def item_inventory(api, pages):
    catalog = {item.name: cid for cid, item in api.known_p_items.items()}
    names = [*catalog, *SUPPORT_ITEMS, *PREPARATION_ITEMS]
    observed = {}
    for page in pages:
        rgb = np.array(Image.open(page['frame_path']).convert('RGB'))
        white = (rgb[:, 24, :3].min(1) > 180) & (rgb[:, 690, :3].min(1) > 180)
        transitions = np.flatnonzero(np.diff(np.r_[False, white[105:990], False]))
        for start, end in zip(transitions[::2], transitions[1::2]):
            start, end = int(start)+105, int(end)+105
            if start <= 110 or end >= 990 or end-start < 80:
                continue
            titles = [line for line in page['lines'] if 185 <= line['box'][0] <= 220 and start <= line['box'][1] <= start+25]
            if len(titles) != 1:
                raise ValueError('P 道具完整条目的标题未确认')
            text = titles[0]['text']
            query = compact(text).replace('口ボ', 'ロボ')
            ranked = sorted(((SequenceMatcher(None, query, compact(name), autojunk=False).ratio(), name) for name in names), reverse=True)
            if ranked[0][0] < .8 or (ranked[0][0] < 1 and ranked[0][0]-ranked[1][0] < .1) or ranked[0][0] == ranked[1][0]:
                raise ValueError(f'未接入或未读清的 P 道具：{text}')
            name = ranked[0][1]
            observed[name] = {'name': name, 'evidence': page['frame_path'],
                'description': joined([line for line in page['lines'] if start+25 < line['box'][1] < end-5])}
    return {'p_items': [{'item_id': catalog[name]} for name in observed if name in catalog],
            'observed_support_items': [{k: row[k] for k in ('name', 'evidence')} for name, row in observed.items() if name in SUPPORT_ITEMS],
            'preparation_items': [row for name, row in observed.items() if name in PREPARATION_ITEMS],
            'all_items': list(observed.values())}


def build_inventory(api, db, inventory, profile):
    if not inventory.get('complete') or not inventory.get('restored') or not profile.get('complete') or not profile.get('restored'):
        raise ValueError('实机资料读取未完成或未返回原页')
    rows = [inventory_card(db, item) for item in inventory['cards']]
    idol, stats = profile_state(db, profile['profile'])
    customizations = {}
    for row, record in zip(rows, inventory['cards']):
        if 'customization' in record:
            value = customization_levels(db, row, record['customization'])
            if str(row['id']) in customizations and customizations[str(row['id'])] != value:
                raise ValueError('同名副本有不同专精，当前模拟接口需要逐副本建模')
            customizations[str(row['id'])] = value
    items = item_inventory(api, inventory['items'])
    current_stats, week = schedule_state(profile['schedule']) if 'schedule' in profile else (
        {key: stats[key] for key in ('vocal', 'dance', 'visual')}, None)
    return {'scenario_id': 'hif_honsen', 'plan': idol['plan'], 'p_idol_id': idol['id'],
            'recommended_effect': idol['recommended_effect'], 'deck_ids': [row['id'] for row in rows],
            'idol_stats': current_stats, 'week': week, 'max_stamina': stats['max_stamina'],
            'p_items': items['p_items'], 'observed_support_items': items['observed_support_items'],
            'card_memory_hooks': memory_hooks(db, profile['abilities']), 'card_customizations': customizations,
            'memory_slots': [], 'memory_passives': [],
            'provenance': {'source': 'automatic_live_inventory', 'reference': profile['profile']['frame_path'],
                           'items': items['all_items'], 'preparation_items': items['preparation_items']}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'inventory', 'profile', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    args = parser.parse_args()
    from auto_gakumas_worker import load_upstream
    api = load_upstream(args.source)
    db = api.DB(str(args.source / 'gakumas_library.db'))
    result = build_inventory(api, db, json.loads(args.inventory.read_text('utf-8')), json.loads(args.profile.read_text('utf-8')))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'idol': result['p_idol_id'], 'cards': len(result['deck_ids']), 'customizations': result['card_customizations'],
                      'memory_hooks': result['card_memory_hooks'], 'p_items': result['p_items']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
