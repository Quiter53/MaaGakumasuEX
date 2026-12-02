"""Same-frame adapter for EX candidates and the external HIF planner.

Maa remains responsible for input. Upstream vision uses the existing Maa OCR
model here; no ADB or Windows OCR worker is launched. The complete loadout and
initial battle state must be supplied explicitly in the experiment config.
"""
from __future__ import annotations

import json
import hashlib
import tempfile
import unicodedata
from pathlib import Path
from collections import Counter

import numpy as np
from PIL import Image


def key(name):
    return ''.join(unicodedata.normalize('NFKC', name).split()).rstrip('+')


def map_candidates(candidates, cards, *, allow_unread_names=False):
    """Cross-check base identity and geometry; retain the upstream variant ID."""
    result, used = {}, set()
    for candidate in candidates:
        x, y, w, h = candidate['box']
        matches = []
        for n, card in enumerate(cards):
            box = card.bbox
            overlap = max(0, min(x+w, box.xmax)-max(x, box.xmin)) * max(0, min(y+h, box.ymax)-max(y, box.ymin))
            area = min(w*h, box.width*box.height)
            same_slot = max(abs(a-b) for a, b in zip((x, y, w, h),
                            (box.xmin, box.ymin, box.width, box.height))) <= 8
            identity = key(candidate['name']) == key(card.name)
            if allow_unread_names and candidate['name'] in ('', '未知') and same_slot:
                identity = True  # Complete same-frame hand/detail reader supplies identity.
            if identity and area > 0 and overlap / area >= .5:
                matches.append(n)
        if len(matches) != 1 or matches[0] in used:
            raise ValueError(f"候选 {candidate['index']} 的卡名、位置或强化版本未能唯一对应")
        used.add(matches[0])
        result[candidate['index']] = cards[matches[0]]
    return result


class MaaOCR:
    def __init__(self, bundle):
        from maa.tasker import Tasker
        from maa.library import Library
        from maa.toolkit import Toolkit
        from maa.resource import Resource
        from maa.controller import CustomController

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

    def recognize_array(self, rgb, *, only_rec=False):
        from maa.pipeline import JOCR
        image = np.ascontiguousarray(rgb[:, :, :3][:, :, ::-1])
        details = self.tasker.post_recognition('OCR', JOCR(only_rec=only_rec), image).wait().get()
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
                                      scenario_id=worker.loadout['scenario_id'], p_idol_id=worker.loadout['p_idol_id'])
        bundle = Path(__file__).resolve().parents[1] / 'assets/resource/base'
        if not bundle.exists():
            bundle = Path(__file__).resolve().parents[1] / 'resource/base'
        ocr = MaaOCR(bundle)
        reader.ocr = reader.en_ocr = ocr
        # Upstream's 1600p counter ROI lies over HP in EX's 720p layout. Only
        # explicitly located finite-use item counters may populate this field.
        from auto_gakumas_hud import read_item_counters
        reader._parse_right_p_item_counters = lambda frame: read_item_counters(frame, ocr, worker.loadout['p_items'])
        worker._frame_reader = reader
    return worker._frame_reader


def recognize_frame(reader, frame):
    """Use EX's 720p battle anchors when upstream sees a generic SKIP page.

    Upstream's skip-button ROI is below the actual EX exam button. If its
    turn-label OCR also misses, a valid hand becomes a cutscene. Reclassify
    only after the normal EX health/hand and complete exam HUD all agree;
    parse battle effects normally so transient overlays still block input.
    """
    obs = reader.recognize(frame)
    if obs.scene_type != 'skip' or frame.shape[:2] not in ((1279, 720), (1280, 720)):
        return obs
    from auto_gakumas_hud import read_hif_hud
    from auto_gakumas_hand import _slots
    hud = read_hif_hud(frame, reader.ocr)
    if any(hud.get(key) is None for key in ('stamina', 'genki', 'score', 'remaining')):
        return obs
    node = reader.ocr.resource.get_node_object('ProduceRecognitionHealthFlag').recognition
    pixels = np.ascontiguousarray(frame[:, :, ::-1])
    health = reader.ocr.tasker.post_recognition(node.type, node.param, pixels).wait().get()
    if not health.nodes[0].recognition.hit or not _slots(reader.ocr, frame):
        return obs
    lines = reader.ocr.recognize_array(frame)['lines']
    if not any(line['text'].strip().upper() == 'SKIP'
               and 620 <= line['bbox'][0] < line['bbox'][2] <= 710
               and 770 <= line['bbox'][1] < line['bbox'][3] <= 830 for line in lines):
        return obs
    return reader._parse_battle_screen(frame, lines, reader.plan,
                                      reader._parse_week_and_stats(lines, frame))


def initial_state(worker, document, obs, *, continuous=False):
    """Validate an explicitly verified first turn, never a guessed continuation."""
    from auto_gakumas_worker import BUFF_KEYS, BridgeError, require_int, require_list, require_object

    fields = ('total_turns', 'max_stamina', 'buffs', 'week', 'card_uses_remaining',
              'p_item_remaining_counts', 'drinks', 'provenance')
    start = require_object(document.get('battle_start'), 'battle_start', fields)
    evidence = require_object(start['provenance'], 'battle_start.provenance', ('source', 'reference'))
    if evidence['source'] != 'verified_pre_action_first_turn' or not isinstance(evidence['reference'], str) or not evidence['reference'].strip():
        raise BridgeError('missing_provenance', 'battle_start.provenance 需要 verified_pre_action_first_turn 和核实依据 reference')
    for field in ('total_turns', 'max_stamina', 'card_uses_remaining'):
        require_int(start[field], f'battle_start.{field}', 1)
    valid_week = type(start['week']) is int and (1 <= start['week'] <= 99 if continuous else start['week'] in (7, 9))
    if not valid_week or start['week'] != obs.week:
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
    if obs.stamina == 0 and not continuous:
        raise BridgeError('unsupported_initial_state', '上游会把初始体力 0 改为 1，本次不采用该模拟结果')
    if Counter(card.card_id for card in obs.cards) - Counter(document['deck_ids']):
        raise BridgeError('hand_loadout_mismatch', '当前手牌的卡片版本或重复数量不在核实后的完整牌组中')
    if not continuous and (document['card_customizations'] or any(card.customized or card.customization_count for card in obs.cards)):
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
    document_bytes = Path(request['loadout_path']).read_bytes()
    document = json.loads(document_bytes.decode('utf-8-sig'))
    if not document.get('battle_id'):
        if request.get('op') == 'frame_observe':
            from auto_gakumas_worker import BridgeError
            raise BridgeError('missing_battle_id', 'Continuous observation requires an explicit battle_id')
        return _handle_legacy_frame(worker, request)
    return _handle_continuous_frame(worker, request, document, hashlib.sha256(document_bytes).hexdigest())


def _hand_customizations(worker, cards, observed):
    """Carry observed badges across the independently verified exact hand map.

    Badge count identifies neither an effect nor its target. Only the official
    per-card levels in the verified loadout supply those semantics.
    """
    from auto_gakumas_worker import BridgeError
    for card in cards:
        matching = [other for other in observed if other.card_id == card.card_id
                    and abs(other.bbox.xmin-card.bbox.xmin) < 35]
        if len(matching) == 1:
            card.customized = matching[0].customized
            card.customization_count = matching[0].customization_count
        declared = worker.loadout['card_customizations'].get(card.card_id, {})
        levels = declared.get('levels', {})
        if (card.customized or card.customization_count) and not levels:
            raise BridgeError('unverified_customization', f'{card.name} 的专精标记尚未对应到具体效果')
        if card.customization_count and card.customization_count != sum(levels.values()):
            raise BridgeError('customization_mismatch', f'{card.name} 的专精层数与已核实配置不同')


def _continuous_initial(worker, document, obs):
    """Exact stage adapter supports zero HP and explicitly modeled customizations."""
    return initial_state(worker, document, obs, continuous=True)


def _continuous_observation(worker, document, obs):
    from auto_gakumas_worker import BUFF_KEYS, BridgeError
    if not worker.battle_started:
        return _continuous_initial(worker, document, obs)
    sim = worker.agent.battle_planner._sim
    if obs.turns_remaining != sim.turns_remaining:
        raise BridgeError('history_transition_mismatch',
                          f'已确认操作预测剩余 {sim.turns_remaining} 回合，当前画面为 {obs.turns_remaining}')
    if obs.week != document['battle_start']['week']:
        raise BridgeError('loadout_stage', '周次已变化，需要新的 battle_id 与战斗初态')
    raw = obs.model_dump()
    buffs = {key: sim.buffs.get(key, 0) for key in BUFF_KEYS}
    for name, value in obs.buffs.items():
        if name not in BUFF_KEYS:
            raise BridgeError('unmodeled_visible_buff', f'未映射的可见状态 {name}')
        buffs[name] = value
    drinks = [{'drink_id': drink.drink_id, 'name': drink.name, 'playable': sim.can_use_drink(drink),
               'bbox': {'xmin': 27+slot*85, 'ymin': 1160, 'xmax': 97+slot*85, 'ymax': 1240},
               'dsl_summary': drink.description, 'reason': 'verified inventory minus confirmed drink receipts'}
              for slot, drink in enumerate(sim.available_drinks)]
    if Counter(drink.drink_id for drink in obs.drinks) - Counter(drink['drink_id'] for drink in drinks):
        raise BridgeError('drink_history_mismatch', '可见饮料与已确认的使用记录不一致')
    raw.update(turn=sim.turn, max_stamina=sim.max_stamina, card_uses_remaining=sim.card_uses_remaining,
               idol_stats=document['idol_stats'], buffs=buffs, drinks=drinks)
    return raw, {'source': 'confirmed_action_history', 'confirmed_actions': worker._confirmed_action_count,
                 'observed_buffs': sorted(obs.buffs), 'history_buffs': sorted(set(BUFF_KEYS)-set(obs.buffs))}


def _prepare_model(worker, raw):
    from auto_gakumas_state import sync_observation, explicit_battle_model
    from auto_gakumas_worker import BridgeError
    obs = worker.api.Observation(**raw)
    planner = worker.agent.battle_planner
    with explicit_battle_model(worker, raw, worker._continuous_stage):
        if not worker.battle_started:
            worker.tracker.start_new_battle(db=worker.db)
            worker.tracker.update_observation(obs)
            planner._train_for_battle(obs, worker.tracker)
            cfg = planner._battle_cfg
            if (Counter(card.card_id for card in cfg.deck) != Counter(worker.loadout['deck_ids']) or
                    Counter(item.item_id for item in cfg.p_items) != Counter(item['item_id'] for item in worker.loadout['p_items'])):
                planner.reset_battle()
                raise BridgeError('implicit_loadout', 'Upstream changed the verified deck or P-item inventory')
        sync_observation(worker, planner, obs, [])
    verify_model_state(worker, raw)
    worker.battle_started = True


def reward_detail_cards(worker, reader, request):
    from demo.schemas import BoundingBox, RecognizedCard
    from auto_gakumas_hand import _catalog, title_key
    from auto_gakumas_worker import BridgeError

    details = request.get('reward_details', [])
    if len(details) != len(request['candidates']):
        raise BridgeError('missing_reward_details', '小卡奖励需要逐张展开完整卡名后评分')
    result = {}
    for candidate, detail in zip(request['candidates'], details):
        if detail['index'] != candidate['index']:
            raise BridgeError('invalid_reward_details', '奖励详情与候选序号不一致')
        frame = np.asarray(Image.open(detail['frame_path']).convert('RGB'))
        if frame.shape[1] != 720 or frame.shape[0] not in (1279, 1280):
            raise BridgeError('invalid_frame', '奖励详情必须是完整原图')
        top, bottom = (500, 565) if request.get('reward_layout') == 'change' else (485, 545)
        lines = reader.ocr.recognize_array(frame[top:bottom, 100:570])['lines']
        names = {title_key(line['text']) for line in lines}
        matches = [row for row in _catalog(worker.db) if title_key(row['name']) in names]
        unread = candidate['name'] in ('', '未知')
        if (len(matches) != 1 or (not unread and key(matches[0]['name']) != key(candidate['name']))
                or (unread and detail.get('box') != candidate['box'])):
            raise BridgeError('reward_identity_mismatch', f"奖励 {candidate['index']} 的完整卡名或强化状态未确认")
        row = matches[0]
        x, y, w, h = candidate['box']
        result[candidate['index']] = RecognizedCard(card_id=row['id'], name=row['name'],
            upgraded=bool(row['upgraded']), customized=False, dsl_summary=row.get('description') or '',
            bbox=BoundingBox(xmin=x, ymin=y, xmax=x+w, ymax=y+h))
    return result


def _handle_continuous_frame(worker, request, document, digest):
    from auto_gakumas_state import validate_stage
    from auto_gakumas_worker import BridgeError
    op = request.get('op')
    if op not in ('frame_battle', 'frame_reward', 'frame_observe'):
        raise BridgeError('invalid_request', '未知的实验图片请求类型')
    battle_id = document['battle_id']
    if not isinstance(battle_id, str) or not battle_id.strip():
        raise BridgeError('missing_battle_id', 'battle_id must identify this verified battle')
    if worker.pending is not None:
        raise BridgeError('pending_action', '请先回报上次点击是否成功，再读取下一次状态')
    if worker.agent is None or getattr(worker, '_loadout_digest', None) != digest:
        if worker.battle_started and getattr(worker, '_battle_id', None) == battle_id:
            raise BridgeError('changed_loadout', '本场编队文件发生变化；请保留原文件至战斗结束')
        worker._init({'loadout': document})
        worker._loadout_digest = digest
    if worker.battle_started and worker._battle_id != battle_id:
        worker.dispatch({'op': 'reset_battle'})
    path = Path(request['frame_path'])
    frame = np.asarray(Image.open(path).convert('RGB'))
    if frame.shape[1] != 720 or frame.shape[0] not in (1279, 1280):
        raise BridgeError('invalid_frame', '需要 720×1280 游戏原图（允许 1279 高度）')
    reader = reader_for(worker)
    obs = recognize_frame(reader, frame)
    if op == 'frame_reward':
        layout = request.get('reward_layout', 'reward')
        if layout not in ('reward', 'change'):
            raise BridgeError('invalid_reward_layout', '未知奖励布局')
        panel = reader.ocr.resource.get_node_object(
            'ProduceHIFChangeRewardHeader' if layout == 'change' else 'ProduceChooseCardRewardFlag').recognition
        pixels = np.ascontiguousarray(frame[:, :, ::-1])
        verified_panel = reader.ocr.tasker.post_recognition(panel.type, panel.param, pixels).wait().get().nodes[0].recognition.hit
        if not verified_panel:
            raise BridgeError('invalid_scene', f'奖励页未确认：{obs.scene_type}')
        if worker.battle_started and not worker.battle_finished():
            raise BridgeError('active_battle', '奖励评分需要更新已核实的 battle_id；奖励页本身不清除战斗历史')
        mapping = reward_detail_cards(worker, reader, request)
        candidates = [
            {'candidate_id': index, 'card_id': card.card_id, 'title': card.name,
             'desc': card.dsl_summary, 'is_customized': card.customized,
             'bbox': card.bbox.model_dump()} for index, card in mapping.items()]
        controls = request.get('reward_controls')
        if controls is not None and layout != 'reward':
            raise BridgeError('invalid_reward_controls', '换牌页面不能调用奖励再抽选')
        result = worker.reward_decision(candidates, controls) if controls is not None else worker._rank_cards(
            {'candidates': candidates, 'change': layout == 'change'})
        return {**result, 'engine': 'auto_gakumas', 'index': result['choice_id'], 'scope': 'acquisition_rank',
                'mapping': [{'index': index, 'card_id': card.card_id, 'name': card.name,
                             'box': [card.bbox.xmin, card.bbox.ymin, card.bbox.width, card.bbox.height]}
                            for index, card in mapping.items()]}
    # Upstream identifies animated effect labels covering status counters.
    # Reject this transient observation before opening card details or changing
    # the model. The caller will acquire a fresh hand after the toast clears.
    if obs.scene_type == 'battle_turn' and obs.buff_hud_occluded:
        raise BridgeError('transient_battle_frame', '等待出牌效果提示结束')
    stage = validate_stage(document.get('stage'))
    if stage['scenario_id'] != document['scenario_id'] or stage['total_turns'] != document['battle_start']['total_turns']:
        raise BridgeError('stage_mismatch', '剧本或总回合与初态不一致')
    worker._continuous_stage, worker._battle_id = stage, battle_id
    from auto_gakumas_hud import read_hif_hud
    from auto_gakumas_hand import HandReadError, _slots, read_hand, title_key
    prior_cards = obs.cards
    hud = read_hif_hud(frame, reader.ocr, kind=stage['kind'])
    if any(hud.get(field) is None for field in ('stamina', 'genki', 'score', 'remaining')):
        raise BridgeError('incomplete_hud', '体力、元气、分数和剩余回合未能完整确认')
    effective_rows = {}
    from auto_gakumas_state import current_owned_ids
    owned_ids = current_owned_ids(worker)
    worker._observed_effects = {}
    slots = _slots(reader.ocr, frame)
    cached = getattr(worker, '_hand_effect_cache', None)
    if (cached and cached['battle_id'] == battle_id and cached['remaining'] == hud['remaining']
            and cached.get('confirmed_actions') == worker._confirmed_action_count):
        same_slots = len(slots) == len(cached['boxes']) and all(
            max(abs(a-b) for a, b in zip(slot['box'], box)) <= 8 for slot, box in zip(slots, cached['boxes']))
        if same_slots:
            effective_rows = cached['rows']
            worker._observed_effects = cached['effects']
    if request.get('hand_details'):
        from auto_gakumas_effective_cards import resolve_detail_frame
        effective_rows = {}
        worker._observed_effects = {}
        for detail in request['hand_details']:
            index = detail['index']
            if type(index) is not int or not 0 <= index < len(slots) or index in effective_rows:
                raise BridgeError('invalid_hand_detail', '手牌详情序号不一致')
            if detail['box'] != slots[index]['box']:
                raise BridgeError('invalid_hand_detail', '手牌详情位置不一致')
            pixels = np.asarray(Image.open(detail['frame_path']).convert('RGB'))
            x, y, width, height = slots[index]['box']
            from auto_gakumas_hand import selected_marker_count
            if selected_marker_count(reader.ocr, pixels, detail['box']) != 1:
                raise BridgeError('invalid_hand_detail', '手牌详情未显示对应 SELECT 标记')
            row, effect = resolve_detail_frame(worker.db, owned_ids, reader.ocr, pixels, card_box=detail['box'])
            effective_rows[index] = row
            if effect is not None:
                worker._observed_effects[index] = effect
        # Several copies can share a title while only some are permanently
        # upgraded. Bind the whole observed hand to the owned multiplicities;
        # an excess '+' needs its full current effects validated against an
        # available base copy, not a newly fabricated upgraded deck instance.
        from auto_gakumas_effective_cards import bind_hand_copies
        def read_copy(index, bases):
            detail = next(value for value in request['hand_details'] if value['index'] == index)
            pixels = np.asarray(Image.open(detail['frame_path']).convert('RGB'))
            return resolve_detail_frame(worker.db, bases, reader.ocr, pixels, card_box=detail['box'])
        effective_rows, worker._observed_effects = bind_hand_copies(
            worker.db, owned_ids, effective_rows, worker._observed_effects, read_copy)
    # A matching title does not prove the pinned catalog's effect is current.
    # Same-name balance changes and temporary support enhancements must reach
    # the simulator before it compares actions. Reuse only the same observed
    # hand at the same confirmed-action count, never a prior turn's effects.
    if request.get('op') == 'frame_battle' and slots and len(effective_rows) != len(slots):
        failure = BridgeError('hand_details_required', '读取当前手牌效果后计算出牌')
        failure.details = {'slots': [{'index': i, 'box': slot['box']} for i, slot in enumerate(slots)]}
        raise failure
    try:
        obs.cards = read_hand(reader.ocr, frame, worker.db, worker.loadout['plan'], effective_rows=effective_rows)
    except HandReadError as error:
        failure = BridgeError('incomplete_hand' if request.get('hand_details') else 'hand_details_required', str(error))
        if not error.slots:
            error.slots = slots
        failure.details = {'slots': [{'index': i, 'box': slot['box']} for i, slot in enumerate(error.slots)]}
        raise failure from error
    if not effective_rows and any(card.card_id not in owned_ids for card in obs.cards):
        failure = BridgeError('hand_details_required', '当前卡片版本与持有牌组不同，需要读取临时效果')
        failure.details = {'slots': [{'index': i, 'box': list(map(int, slot['box']))}
                                    for i, slot in enumerate(_slots(reader.ocr, frame))]}
        raise failure
    if effective_rows:
        worker._hand_effect_cache = {'battle_id': battle_id, 'remaining': hud['remaining'],
                                    'boxes': [slot['box'] for slot in slots], 'rows': effective_rows,
                                    'effects': worker._observed_effects, 'confirmed_actions': worker._confirmed_action_count}
    _hand_customizations(worker, obs.cards, prior_cards)
    obs.hand_slot_count = len(obs.cards)
    obs.stamina, obs.genki, obs.score = hud['stamina'], hud['genki'], hud['score']
    obs.turns_remaining = hud['remaining']
    if worker.loadout['plan'] == 'logic' and stage['kind'] == 'exam':
        from auto_gakumas_hud import read_logic_buffs
        buffs, buff_evidence = read_logic_buffs(frame, reader.ocr)
        for key in ('goodImpressionTurns', 'motivation'):
            obs.buffs.pop(key, None)
        obs.buffs.update(buffs)
        hud['evidence']['logic_buffs'] = buff_evidence
    if obs.scene_type != 'battle_turn' or obs.buff_hud_occluded:
        raise BridgeError('invalid_scene', '可操作出牌场景或无遮挡状态尚未确认')
    if request.get('remaining') is not None and request['remaining'] != obs.turns_remaining:
        raise BridgeError('turn_mismatch', '两套剩余回合识别不一致')
    # The battle HUD has no day header. Use the round read from the notebook,
    # rather than the recognizer's cached/default week from a previous scene.
    obs.scenario_id = document['scenario_id']
    obs.week = document['battle_start']['week']
    raw, evidence = _continuous_observation(worker, document, obs)
    if op == 'frame_observe':
        _prepare_model(worker, raw)
        result = {'engine': 'auto_gakumas', 'observed': True, 'state': {
            key: raw[key] for key in ('turn', 'turns_remaining', 'stamina', 'genki', 'score')}}
    else:
        mapping = map_candidates(request['candidates'], obs.cards, allow_unread_names=True)
        actions = [{'choice_id': index, 'action_type': 'play_card', 'description': card.name,
                    'bbox': card.bbox.model_dump(), 'payload': {'card_id': card.card_id, 'upgraded': card.upgraded,
                    'hand_slot': obs.cards.index(card)}} for index, card in mapping.items()
                   if card.playable and card.visual_playable is True]
        result = worker._battle({'observation': raw, 'legal_actions': actions})
        verify_model_state(worker, raw)
        result['index'] = result['choice_id']
        result['mapping'] = [{'index': index, 'card_id': card.card_id, 'name': card.name,
                              'customized': card.customized, 'box': [card.bbox.xmin, card.bbox.ymin,
                              card.bbox.width, card.bbox.height]} for index, card in mapping.items()]
    return {**result, 'scope': 'continuous_battle', 'battle_id': battle_id,
            'state_sources': {'visible': 'Maa5.13 OCR + unchanged EX hand detector', 'loadout': digest,
                              'state': evidence, 'hud': hud['evidence']},
            'frame_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def _handle_legacy_frame(worker, request):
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
    obs = recognize_frame(reader, frame)
    if request['op'] == 'frame_battle':
        from auto_gakumas_hud import read_hif_hud
        from auto_gakumas_hand import HandReadError, read_hand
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
