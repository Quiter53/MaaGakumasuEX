"""Same-frame adapter for EX candidates and the external HIF planner.

Maa remains responsible for input. Upstream vision uses the existing Maa OCR
model here; no ADB or Windows OCR worker is launched. The complete loadout and
initial battle state must be supplied explicitly in the experiment config.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import tempfile
import unicodedata

import numpy as np
from PIL import Image


def key(name):
    return ''.join(unicodedata.normalize('NFKC', name).split()).rstrip('+')


def map_candidates(candidates, cards):
    """Cross-check base identity and geometry; retain the upstream variant ID."""
    result, used = {}, set()
    for candidate in candidates:
        x, y, w, h = candidate['box']
        matches = []
        for n, card in enumerate(cards):
            box = card.bbox
            overlap = max(0, min(x+w, box.xmax)-max(x, box.xmin)) * max(0, min(y+h, box.ymax)-max(y, box.ymin))
            area = min(w*h, box.width*box.height)
            if key(candidate['name']) == key(card.name) and area > 0 and overlap / area >= .5:
                matches.append(n)
        if len(matches) != 1 or matches[0] in used:
            raise ValueError(f"候选 {candidate['index']} 的卡名、位置或强化版本未能唯一对应")
        used.add(matches[0])
        result[candidate['index']] = cards[matches[0]]
    return result


class MaaOCR:
    def __init__(self, bundle):
        from maa.controller import CustomController
        from maa.library import Library
        from maa.resource import Resource
        from maa.tasker import Tasker
        from maa.toolkit import Toolkit

        if not Library.version().startswith('v5.13.') and not Library.version().startswith('5.13.'):
            raise RuntimeError('实验 OCR 必须使用 MaaFramework 5.13')
        Toolkit.init_option(str(Path(tempfile.gettempdir()) / 'MaaGakumasuEX-policy-ocr'))

        class Offline(CustomController):
            def connect(self): return True
            def request_uuid(self): return 'policy-frame-offline'
            def get_features(self): return 0
            def screencap(self): return np.zeros((1280, 720, 3), dtype=np.uint8)
            def click(self, *args): raise RuntimeError('OCR controller cannot send input')
            def swipe(self, *args): raise RuntimeError('OCR controller cannot send input')

        self.controller = Offline()
        if not self.controller.post_connection().wait().succeeded:
            raise RuntimeError('离线 OCR 控制器初始化失败')
        self.resource = Resource()
        self.resource.use_cpu()
        if not self.resource.post_bundle(str(bundle)).wait().succeeded:
            raise RuntimeError('OCR 资源装载失败')
        self.tasker = Tasker()
        if not self.tasker.bind(self.resource, self.controller):
            raise RuntimeError('OCR 资源绑定失败')

    def recognize_array(self, rgb):
        from maa.pipeline import JOCR
        image = np.ascontiguousarray(rgb[:, :, :3][:, :, ::-1])
        details = self.tasker.post_recognition('OCR', JOCR(), image).wait().get()
        reco = details.nodes[0].recognition
        lines = []
        for result in reco.all_results:
            x, y, w, h = result.box
            lines.append({'text': result.text, 'raw_text': result.text,
                          'bbox': [x, y, x+w, y+h], 'words': []})
        return {'text': '\n'.join(x['text'] for x in lines), 'lines': lines}


def reader_for(worker):
    if getattr(worker, '_frame_reader', None) is None:
        from demo.vision.live_adb_recognizer import LiveScreenRecognizer
        reader = LiveScreenRecognizer(db=worker.db, plan=worker.loadout['plan'],
                                      scenario_id='hif_honsen', p_idol_id=worker.loadout['p_idol_id'])
        bundle = Path(__file__).resolve().parents[1] / 'assets/resource/base'
        if not bundle.exists():
            bundle = Path(__file__).resolve().parents[1] / 'resource/base'
        ocr = MaaOCR(bundle)
        reader.ocr = reader.en_ocr = ocr
        worker._frame_reader = reader
    return worker._frame_reader


def initial_state(worker, document, obs):
    """Validate an explicitly verified first turn, never a guessed continuation."""
    from auto_gakumas_worker import BUFF_KEYS, BridgeError, require_int, require_object, require_list

    fields = ('total_turns', 'max_stamina', 'buffs', 'week', 'card_uses_remaining',
              'p_item_remaining_counts', 'drinks', 'provenance')
    start = require_object(document.get('battle_start'), 'battle_start', fields)
    evidence = require_object(start['provenance'], 'battle_start.provenance', ('source', 'reference'))
    if evidence['source'] != 'verified_pre_action_first_turn' or not isinstance(evidence['reference'], str) or not evidence['reference'].strip():
        raise BridgeError('missing_provenance', 'battle_start.provenance 需要 verified_pre_action_first_turn 和核实依据 reference')
    for field in ('total_turns', 'max_stamina', 'card_uses_remaining'):
        require_int(start[field], f'battle_start.{field}', 1)
    if type(start['week']) is not int or start['week'] not in (7, 9) or start['week'] != obs.week:
        raise BridgeError('loadout_stage', '编队数据与当前本战轮次不同，需要核实本轮编队')
    if obs.turns_remaining != start['total_turns']:
        raise BridgeError('missing_history', '只测试未执行任何出牌或饮料操作的首回合')
    buffs = require_object(start['buffs'], 'battle_start.buffs', BUFF_KEYS)
    if set(buffs) != set(BUFF_KEYS):
        raise BridgeError('unsupported_initial_state', '起始状态只能包含已接入的八项状态；其他效果需要单独映射')
    for key, value in buffs.items():
        require_int(value, f'battle_start.buffs.{key}')
    for key, value in obs.buffs.items():
        if key not in buffs or value != buffs[key]:
            raise BridgeError('initial_state_mismatch', f'当前状态 {key}={value} 与核实的首回合记录不一致')
    counts = require_object(start['p_item_remaining_counts'], 'battle_start.p_item_remaining_counts')
    for key, value in counts.items():
        if not str(key).isdigit():
            raise BridgeError('invalid_state', 'P 道具计数的键需要非负整数')
        require_int(value, f'p_item_remaining_counts.{key}')
    canonical_counts = {str(key): value for key, value in counts.items()}
    for key, value in obs.p_item_remaining_counts.items():
        if canonical_counts.get(str(key)) != value:
            raise BridgeError('initial_state_mismatch', f'当前 P 道具计数 {key} 与首回合记录不一致')
    if obs.stamina > start['max_stamina']:
        raise BridgeError('invalid_state', '当前体力高于记录的体力上限')
    # The upstream builder clamps initial HP to one, so zero is not an exact
    # modeled starting state even if a buff-cost card is visually playable.
    if obs.stamina == 0:
        raise BridgeError('unsupported_initial_state', '上游会把初始体力 0 改为 1，本次不采用该模拟结果')
    if Counter(card.card_id for card in obs.cards) - Counter(document['deck_ids']):
        raise BridgeError('hand_loadout_mismatch', '当前手牌的卡片版本或重复数量不在核实后的完整牌组中')
    if document['card_customizations'] or any(card.customized or card.customization_count for card in obs.cards):
        raise BridgeError('unverified_customization', '实验手牌尚未核实专精标记，不能把专精卡当作基础卡计算')

    supplied = require_list(start['drinks'], 'battle_start.drinks')
    if len(supplied) > 4:
        raise BridgeError('invalid_drinks', '最多记录四个实际饮料槽位')
    slots, drinks = set(), []
    for value in supplied:
        drink = require_object(value, 'battle_start.drink', ('slot', 'drink_id', 'playable'))
        slot = require_int(drink['slot'], 'drink.slot', 0, 3)
        did = require_int(drink['drink_id'], 'drink.drink_id', 1)
        if slot in slots or type(drink['playable']) is not bool:
            raise BridgeError('invalid_drinks', '饮料槽位不能重复，playable 必须显式为布尔值')
        slots.add(slot)
        row = worker.db.get_drink_by_id(did)
        if row is None:
            raise BridgeError('unknown_drink', f'未收录的饮料 #{did}')
        x = 27 + slot * 85
        drinks.append({'drink_id': did, 'name': row['name'], 'playable': drink['playable'],
                       'bbox': {'xmin': x, 'ymin': 1160, 'xmax': x+70, 'ymax': 1240},
                       'dsl_summary': row.get('description') or '', 'reason': 'explicit verified slot'})
    if Counter(drink.drink_id for drink in obs.drinks) - Counter(drink['drink_id'] for drink in drinks):
        raise BridgeError('drink_loadout_mismatch', '画面中的饮料与明确提供的实际饮料记录不一致')
    raw = obs.model_dump()
    raw.update(idol_stats=document['idol_stats'], max_stamina=start['max_stamina'], turn=1,
               buffs=dict(buffs), card_uses_remaining=start['card_uses_remaining'],
               p_item_remaining_counts=dict(counts), drinks=drinks)
    return raw, evidence


def verify_model_state(worker, raw):
    """Reject upstream floors/substitutions before allowing its selected action."""
    from auto_gakumas_worker import BridgeError

    sim = getattr(worker.agent.battle_planner, '_sim', None)
    if sim is None:
        raise BridgeError('unverified_model_state', '模拟器没有可核对的初始状态')
    for key in ('stamina', 'genki', 'score', 'max_stamina', 'card_uses_remaining', 'turns_remaining'):
        if getattr(sim, key, None) != raw[key]:
            raise BridgeError('model_state_mismatch', f'上游修改了当前 {key}：{raw[key]} → {getattr(sim, key, None)}')
    for key, value in raw['buffs'].items():
        if sim.buffs.get(key, 0) != value:
            raise BridgeError('model_state_mismatch', f'上游修改了当前状态 {key}：{value} → {sim.buffs.get(key, 0)}')


def handle_frame(worker, request):
    from auto_gakumas_worker import BridgeError

    if request.get('op') not in ('frame_battle', 'frame_reward'):
        raise BridgeError('invalid_request', '未知的实验图片请求类型')
    loadout_path = Path(request['loadout_path'])
    loadout_bytes = loadout_path.read_bytes()
    document = json.loads(loadout_bytes.decode('utf-8-sig'))
    digest = hashlib.sha256(loadout_bytes).hexdigest()
    if worker.agent is None:
        worker._init({'loadout': document})
        worker._loadout_digest = digest
    elif getattr(worker, '_loadout_digest', None) != digest:
        raise BridgeError('changed_loadout', '编队文件已变化，请重新启动任务')
    attempted = getattr(worker, '_frame_battle_attempts', set())
    battle_key = digest  # exact explicit loadout includes the current round
    if request['op'] == 'frame_battle' and (battle_key in attempted or worker.battle_started):
        raise BridgeError('first_decision_only', '本场首个出牌决策已测试，不能使用未跟踪的后续状态继续推演')
    # A previously selected card may have failed to submit. Never advance it here.
    if worker.pending is not None:
        decision_id, action = worker.pending
        worker._executed({'decision_id': decision_id, 'choice_id': action.choice_id, 'confirmed': False})
    path = Path(request['frame_path'])
    frame = np.asarray(Image.open(path).convert('RGB'))
    if frame.shape[1] != 720 or frame.shape[0] not in (1279, 1280):
        raise BridgeError('invalid_frame', '需要 720×1280 游戏原图（允许 1279 高度），不能传桌面截图')
    reader = reader_for(worker)
    obs = reader.recognize(frame)
    if request['op'] == 'frame_battle':
        from auto_gakumas_hand import HandReadError, read_hand
        from auto_gakumas_hud import read_hif_hud
        if any(card.customized or card.customization_count for card in obs.cards):
            raise BridgeError('unverified_customization', '画面存在专精卡，实验手牌尚未核实对应专精效果')
        try:
            obs.cards = read_hand(reader.ocr, frame, worker.db, worker.loadout['plan'])
        except HandReadError as error:
            raise BridgeError('incomplete_hand', str(error)) from error
        obs.hand_slot_count = len(obs.cards)
        hud = read_hif_hud(frame, reader.ocr)
        if any(hud[field] is None for field in ('stamina', 'genki', 'score')):
            raise BridgeError('incomplete_hud', '体力、元气和当前玩家分数未能完整确认')
        obs.stamina, obs.genki, obs.score = hud['stamina'], hud['genki'], hud['score']
    mapping = map_candidates(request['candidates'], obs.cards)
    proof = [{'index': index, 'card_id': card.card_id, 'name': card.name,
              'upgraded': card.upgraded, 'customized': card.customized} for index, card in mapping.items()]
    if request['op'] == 'frame_reward':
        if obs.scene_type != 'card_reward':
            raise BridgeError('invalid_scene', f'奖励页未确认：{obs.scene_type}')
        if worker.battle_started:
            worker.dispatch({'op': 'reset_battle'})
        candidates = [{'candidate_id': index, 'card_id': card.card_id, 'title': card.name,
                       'desc': card.dsl_summary, 'is_customized': card.customized} for index, card in mapping.items()]
        result = worker._rank_cards({'candidates': candidates})
        return {**result, 'index': result['choice_id'], 'mapping': proof, 'reason': '上游拿卡规则评分'}
    if obs.scene_type != 'battle_turn' or obs.week not in (7, 9):
        raise BridgeError('invalid_scene', '仅在 HIF 本战两场试镜使用实验出牌')
    if obs.buff_hud_occluded or obs.hand_slot_count != len(obs.cards):
        raise BridgeError('incomplete_frame', '状态被遮挡或手牌身份不完整')
    if request.get('remaining') != obs.turns_remaining:
        raise BridgeError('turn_mismatch', '两套剩余回合识别不一致')
    raw, state_evidence = initial_state(worker, document, obs)
    actions = [{'choice_id': index, 'action_type': 'play_card', 'description': card.name,
                'bbox': card.bbox.model_dump(), 'payload': {'card_id': card.card_id, 'upgraded': card.upgraded}}
               for index, card in mapping.items() if card.playable and card.visual_playable is True]
    # Persist across reset_battle: recovery or direct protocol calls cannot
    # turn this first-decision experiment into an untracked multi-step run.
    worker._frame_battle_attempts = attempted | {battle_key}
    result = worker._battle({'observation': raw, 'legal_actions': actions})
    try:
        verify_model_state(worker, raw)
    except BridgeError:
        if worker.pending is not None:
            decision_id, action = worker.pending
            worker._executed({'decision_id': decision_id, 'choice_id': action.choice_id, 'confirmed': False})
        raise
    return {**result, 'index': result['choice_id'], 'mapping': proof,
            'scope': 'first_battle_decision',
            'state_sources': {'visible': 'Maa5.13 OCR + unchanged EX hand detector', 'loadout': digest,
                              'initial_state': state_evidence, 'hud': hud['evidence']},
            'frame_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
