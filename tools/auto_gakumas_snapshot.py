"""Map captured first-turn panels to the simulator's explicit battle contract."""
import re
import time

import numpy as np
from PIL import Image
from auto_gakumas_hud import read_hif_hud
from auto_gakumas_inventory import compact

ATTRIBUTES = {'ボーカル': 'Vo', 'ダンス': 'Da', 'ビジュアル': 'Vi'}
BUFFS = {'好印象': 'goodImpressionTurns', 'やる気': 'motivation', '好調': 'goodConditionTurns',
         '絶好調': 'perfectConditionTurns', '集中': 'concentration', '消費体力減少': 'halfCostTurns',
         '消費体力増加': 'doubleCostTurns', '低下状態無効': 'nullifyDebuff'}


def turn_schedule(record):
    lines = record['lines']
    headers = [compact(r['text']) for r in lines if r['box'][1] < 180]
    if not any(re.fullmatch('現在1ターン目', text) for text in headers):
        raise ValueError('当前不是已核实的首回合')
    multipliers = {}
    for attr, left, right in (('Vo', 100, 270), ('Da', 300, 460), ('Vi', 490, 660)):
        texts = [r['text'].replace('％', '%').replace(' ', '') for r in lines
                 if left <= r['box'][0]+r['box'][2]/2 <= right and 210 <= r['box'][1] <= 260
                 and '%' in r['text'].replace('％', '%')]
        if len(texts) != 1 or not re.fullmatch(r'\d+(?:\.\d+)?%', texts[0]):
            raise ValueError(f'倍率未确认：{attr}')
        multipliers[attr] = float(texts[0][:-1])/100
    turns = {}
    pages = [record, *record.get('pages', [])]
    for page in pages:
        lines = page['lines']
        for r in lines:
            text = compact(r['text'])
            if r['box'][0] > 180 or r['box'][1] < 300 or r['box'][1]+r['box'][3] > 1110:
                continue
            match = re.fullmatch(r'(\d+)ターン後', text)
            index = 0 if text == '現在のターン' else int(match[1]) if match else None
            if index is None:
                continue
            center = r['box'][1]+r['box'][3]/2
            attrs = [ATTRIBUTES[compact(a['text'])] for a in lines if compact(a['text']) in ATTRIBUTES
                     and 250 <= a['box'][0] <= 300 and abs(a['box'][1]+a['box'][3]/2-center) < 18]
            if len(attrs) != 1:
                raise ValueError('回合顺序未唯一确认')
            entry = {'attribute': attrs[0], 'multiplier': multipliers[attrs[0]]}
            if index in turns and turns[index] != entry:
                raise ValueError('重复读取的回合属性不一致')
            turns[index] = entry
    if not turns or set(turns) != set(range(len(turns))):
        raise ValueError('回合顺序缺失')
    return [turns[index] for index in range(len(turns))]


def active_effects(pages):
    buffs = dict.fromkeys(BUFFS.values(), 0)
    found, seen, extra = {}, set(), 0
    for page in pages:
        lines = page['lines']
        for row in lines:
            x, y, w, h = row['box']
            title = compact(row['text'])
            if not 135 <= x <= 160 or y > 695 or h < 20 or title[:1].isdigit():
                continue
            if title in ('みちなるシグナル', 'メモリーアビリティ'):
                continue  # Modeled by the verified idol item and memory hooks.
            if title not in BUFFS and title != 'スキルカード使用数追加':
                raise ValueError(f'未接入的战斗状态：{title}')
            seen.add(title)
            values = [compact(r['text']) for r in lines if 135 <= r['box'][0] <= 165
                      and y+h-5 <= r['box'][1] <= y+h+25 and r['box'][1]+r['box'][3] <= 735]
            if len(values) != 1:
                continue  # The overlapping next page supplies clipped rows.
            match = re.fullmatch(r'(\d+)(?:ターン|回(?:1ターン)?)?', values[0])
            if not match:
                raise ValueError(f'状态数值未确认：{title} / {values[0]}')
            value = int(match[1])
            if title in found and found[title] != value:
                raise ValueError(f'状态重复读取不一致：{title}')
            found[title] = value
    if missing := seen - found.keys():
        raise ValueError('状态数值缺失：' + '、'.join(sorted(missing)))
    for title, value in found.items():
        if title == 'スキルカード使用数追加':
            extra = value
        else:
            buffs[BUFFS[title]] = value
    if not found:
        raise ValueError('状态列表为空或未读清')
    return buffs, 1+extra


def battle_snapshot(worker, document, record):
    if not record.get('complete') or not record.get('restored'):
        raise ValueError('战斗资料未读完或未返回出牌页')
    from auto_gakumas_frames import reader_for
    reader = reader_for(worker)
    before = np.array(Image.open(record['before']['frame_path']).convert('RGB'))
    after = np.array(Image.open(record['after']['frame_path']).convert('RGB'))
    hud = read_hif_hud(before, reader.ocr)
    end = read_hif_hud(after, reader.ocr)
    if any(hud.get(k) is None or hud.get(k) != end.get(k) for k in ('stamina', 'genki', 'score', 'remaining')):
        raise ValueError('资料读取前后战斗状态不同')
    if hud['score'] != 0:
        raise ValueError('当前已出分，需要本场已确认的操作历史')
    schedule = turn_schedule(record['turns'])
    if len(schedule) != hud['remaining']:
        raise ValueError('回合详情与剩余回合不一致')
    buffs, uses = active_effects(record['effects'])
    drinks = []
    for drink in record['drinks']:
        rows = [dict(r) for r in worker.db.connection.execute('SELECT * FROM drinks')
                if compact(r['name']) == compact(drink['name'])]
        if len(rows) != 1:
            raise ValueError(f'饮料名称未唯一对应：{drink["name"]}')
        drinks.append({'slot': drink['slot'], 'drink_id': rows[0]['id'], 'playable': drink['playable']})
    if document.get('week') not in (7, 9):
        raise ValueError('本战轮次未从当前日程读取')
    result = dict(document)
    result.update(battle_id='live-'+str(time.time_ns()),
        stage={'scenario_id': document['scenario_id'], 'kind': 'exam', 'total_turns': len(schedule),
               'turn_schedule': schedule, 'schedule_source': 'observed'},
        battle_start={'total_turns': len(schedule), 'max_stamina': document['max_stamina'],
                      'buffs': buffs, 'week': document['week'], 'card_uses_remaining': uses,
                      'p_item_remaining_counts': {}, 'drinks': drinks,
                      'provenance': {'source': 'verified_pre_action_first_turn', 'reference': record['turns']['frame_path']}})
    return result
