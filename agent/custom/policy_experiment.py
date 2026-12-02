"""Opt-in HIF policy comparison through an isolated upstream worker.

EX owns recognition gates, card input, drinks and scene routing. The worker
receives real frames and must reject incomplete state rather than invent it.
"""

import os
import json
import time
import queue
import atexit
import threading
import subprocess
from pathlib import Path

from loguru import logger

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config/policy_experiment.json"
DEFAULT_CACHE = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "MaaGakumasuEX/policy-cache/370758b72b42d962d90edbbbd83320bf68aba4d0"
_session = None


class PolicyWorker:
    def __init__(self, config, output):
        self.config = config
        self.output = output
        self.process = None
        self.responses = queue.Queue()
        self.serial = 0
        self.stderr = None

    def _start(self):
        if self.process is not None:
            return
        command = [self.config["python"], self.config["worker"],
                   "--source-dir", self.config["source_dir"],
                   "--cache-dir", str(self.config.get("cache_dir", DEFAULT_CACHE)),
                   "--ppo-episodes", str(self.config.get("ppo_episodes", 2000)),
                   "--ismcts-simulations", str(self.config.get("ismcts_simulations", 64))]
        self.output.mkdir(parents=True, exist_ok=True)
        self.stderr = (self.output / "worker.log").open("a", encoding="utf-8")
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=self.stderr, text=True, encoding="utf-8", bufsize=1,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        process = self.process

        def read_lines():
            try:
                for line in process.stdout:
                    self.responses.put(line)
            finally:
                self.responses.put(None)

        threading.Thread(target=read_lines, daemon=True).start()

    def request(self, op, payload, stopped):
        if stopped():
            raise InterruptedError("任务已停止")
        self._start()
        self.serial += 1
        request = {"id": self.serial, "op": op, "loadout_path": self.config["loadout_path"], **payload}
        self.process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        deadline = time.monotonic() + self.config.get("timeout_seconds", 180)
        while True:
            if stopped():
                self.close()
                raise InterruptedError("任务已停止")
            if time.monotonic() >= deadline:
                self.close()
                raise TimeoutError("实验策略计算超时")
            try:
                line = self.responses.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                raise RuntimeError("实验策略进程已退出")
            reply = json.loads(line)
            if not isinstance(reply, dict) or reply.get("id") != self.serial:
                raise ValueError("实验策略回复序号不一致")
            return reply

    def close(self):
        process, self.process = self.process, None
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            for stream in (process.stdin, process.stdout):
                if stream:
                    stream.close()
        if self.stderr:
            self.stderr.close()
            self.stderr = None


class ExperimentSession:
    def __init__(self, config, output, worker=None, task_id=None):
        self.config = config
        self.mode = config["mode"]
        self.output = Path(output)
        self.worker = worker or PolicyWorker(config, self.output)
        self.failed = False
        self.sequence = 0
        self.last_battle = None
        self.last_message = None
        self.task_id = task_id
        self.battle_invalid_reason = None
        self.battle_decided = False
        self.continuous = config.get("continuous", False) is True
        self.strict = config.get("strict", False) is True
        self.prepared = False
        self.battle_prepared = False
        self.waiting_for_observation = False
        self.observation_wait_started = None

    def transient_observation(self, context, reply):
        self.waiting_for_observation = (reply or {}).get('error', {}).get('code') in (
            'transient_battle_frame', 'incomplete_hud')
        if not self.waiting_for_observation:
            self.observation_wait_started = None
            return False
        if self.observation_wait_started is None:
            self.observation_wait_started = time.monotonic()
            logger.info('auto-gakumas：当前帧状态未读全，重新取帧确认')
        elif time.monotonic() - self.observation_wait_started >= 15:
            self.stop(context, '连续 15 秒未能完整读取战斗状态')
            self.waiting_for_observation = False
        return True

    def prepare_inventory(self, context, *, battle=False):
        from custom.shop import ocr
        from custom.policy_profile import PolicyProfileReader
        from custom.policy_inventory import PolicyInventoryReader

        try:
            logger.info('auto-gakumas：读取当前偶像、回忆能力、持有牌组、专精和 P 道具')
            profile = PolicyProfileReader(context, self.output / 'profile').read()
            profile['complete'] = True
            reader = PolicyInventoryReader(context, self.output / f'inventory-{self.sequence}',
                                           prior_cards=getattr(self, 'inventory_cards', ()) if battle else ())
            def source_same(image):
                if battle:
                    hit = context.run_recognition('ProduceRecognitionSkipRound', image)
                    return bool(hit and hit.hit)
                return bool(ocr(context, image, [150, 820, 440, 90], ['行動.*選択']))
            result = reader.inspect(set(), source_same)
            inventory = {'complete': result.counts is not None, 'restored': result.restored,
                         'cards': reader.deck, 'items': reader.items}
            reply = self._call(context, 'inventory', {'profile': profile, 'inventory': inventory})
            if not reply or not reply.get('ok'):
                raise ValueError((reply or {}).get('error', {}).get('message', '编队采集未完成'))
            self.prepared = True
            self.profile = profile
            self.inventory_cards = reader.deck
            if not battle:
                from custom.produce.policy_preparation import preparation_day
                self.prepared_day = preparation_day(context, context.tasker.controller.post_screencap().wait().get())
            self.inventory_dirty = False
            logger.info(f'auto-gakumas：已读取 {len(reader.deck)} 张持有卡，继续本战')
            return True
        except (InterruptedError, ValueError, RuntimeError, OSError) as error:
            self.stop(context, str(error))
            return False

    def refresh_reward_inventory(self, context, layout):
        from custom.policy_inventory import PolicyInventoryReader
        node = 'ProduceHIFChangeRewardHeader' if layout == 'change' else 'ProduceChooseCardRewardFlag'
        def source_same(image):
            result = context.run_recognition(node, image)
            return bool(result and result.hit)
        reader = PolicyInventoryReader(context, self.output / f'reward-inventory-{self.sequence}')
        result = reader.inspect(set(), source_same)
        inventory = {'complete': result.counts is not None, 'restored': result.restored,
                     'cards': reader.deck, 'items': reader.items}
        reply = self._call(context, 'inventory', {'profile': self.profile, 'inventory': inventory})
        if not reply or not reply.get('ok'):
            self.stop(context, (reply or {}).get('error', {}).get('message', '奖励评分前未读到完整牌组'))
            return False
        self.inventory_dirty = False
        self.inventory_cards = reader.deck
        return True

    @property
    def controls_cards(self):
        return self.mode == "apply" and self.continuous

    def stop(self, context, reason):
        if self.failed:
            return
        self.failed = True
        logger.error(f"auto-gakumas 策略已停止任务：{reason}")
        self._record({"op": "stop", "reason": reason, "engine": "auto_gakumas"})
        # Do not wait for post_stop inside a running CustomAction callback.
        context.tasker.post_stop()

    def close(self):
        self.worker.close()

    def _record(self, record):
        self.output.mkdir(parents=True, exist_ok=True)
        with (self.output / "decisions.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _call(self, context, op, payload):
        if self.failed:
            return None
        try:
            return self.worker.request(op, payload, lambda: bool(context.tasker.stopping))
        except (OSError, ValueError, RuntimeError, TimeoutError, InterruptedError) as error:
            self.worker.close()
            if self.strict:
                self.stop(context, str(error))
                return None
            self.failed = True
            logger.warning(f"实验策略本次任务已停用：{error}；继续 EX 策略")
            self._record({"op": op, "status": "worker_error", "reason": str(error)})
            return None

    def _frame_call(self, context, op, image, payload):
        from PIL import Image

        self.sequence += 1
        self.output.mkdir(parents=True, exist_ok=True)
        frame_path = self.output / f"frame-{self.sequence}.png"
        Image.fromarray(image[:, :, :3][:, :, ::-1]).save(frame_path)
        try:
            request = {"frame_path": str(frame_path), **payload}
            reply = self._call(context, op, request)
            error = (reply or {}).get('error') or {}
            if op in ('frame_battle', 'frame_observe') and error.get('code') == 'hand_details_required':
                details = self._read_current_card_details(context, error.get('details', {}).get('slots', []))
                if details is None:
                    return None
                reply = self._call(context, op, {**request, 'hand_details': details})
            return reply
        finally:
            if not self.config.get("save_frames", False):
                frame_path.unlink(missing_ok=True)

    def _read_current_card_details(self, context, slots):
        """Select each card once, verify its SELECT marker, then dismiss preview."""
        from PIL import Image
        from custom.shop import ocr

        if not 1 <= len(slots) <= 5:
            self.stop(context, '未取得可核对的手牌位置')
            return None
        details = []
        for row in slots:
            if context.tasker.stopping:
                return None
            x, y, width, height = row['box']
            if not (0 <= x < x+width <= 720 and 780 <= y < 1000 and 200 <= height <= 290):
                self.stop(context, '手牌详情位置超出当前手牌区')
                return None
            frame = context.tasker.controller.post_screencap().wait().get()
            selected = ocr(context, frame, [x, 1090, width, 80], ['SELECT'])
            if not selected:
                context.tasker.controller.post_click(x+width//2, y+height//2).wait()
            selected = []
            for _ in range(5):
                if context.tasker.stopping:
                    return None
                time.sleep(.2)
                frame = context.tasker.controller.post_screencap().wait().get()
                selected = ocr(context, frame, [x, 1090, width, 80], ['SELECT'])
                if selected:
                    break
            if not selected:
                self.stop(context, '手牌预览未确认 SELECT，停止本次详情读取')
                return None
            path = self.output / f'hand-{self.sequence}-{row["index"]}.png'
            Image.fromarray(frame[:, :, :3][:, :, ::-1]).save(path)
            details.append({**row, 'frame_path': str(path)})
        # The character area above the tooltip is an inert deselection target.
        context.tasker.controller.post_click(360, 400).wait()
        time.sleep(.25)
        frame = context.tasker.controller.post_screencap().wait().get()
        if ocr(context, frame, [0, 1090, 720, 80], ['SELECT']):
            self.stop(context, '手牌预览尚未关闭')
            return None
        return details

    def begin_battle(self, context, image=None):
        # ProduceCardsAuto can re-enter the same battle after scene recovery.
        # Only a confirmed reward scene reopens the next battle's experiment.
        self.discard_pending(context)
        if self.continuous:
            if self.config.get('automatic_state') and not self.battle_prepared:
                from custom.policy_battle import PolicyBattleReader
                if not self.prepare_inventory(context, battle=True):
                    return
                try:
                    snapshot = PolicyBattleReader(context, self.output / f'battle-{self.sequence}').read()
                    reply = self._call(context, 'battle_setup', {'snapshot': snapshot})
                    if not reply or not reply.get('ok'):
                        raise ValueError((reply or {}).get('error', {}).get('message', '战斗资料未确认'))
                    self.battle_prepared = True
                    image = context.tasker.controller.post_screencap().wait().get()
                except (InterruptedError, ValueError, RuntimeError, OSError) as error:
                    self.stop(context, str(error))
                    return
            # The worker keys the battle by the verified loadout's battle_id;
            # re-entering this action after a popup must retain its history.
            if image is not None:
                reply = self._frame_call(context, "frame_observe", image, {})
                if self.transient_observation(context, reply):
                    return
                if reply is not None and reply.get("ok") is not True:
                    self.stop(context, (reply.get("error") or {}).get("message", "战斗初态未确认"))
            return
        self._call(context, "reset_battle", {})

    def finish_round(self, context):
        """Called only after the HIF standings page has been observed."""
        reply = self._call(context, 'reset_battle', {})
        if not reply or not reply.get('ok'):
            self.stop(context, (reply or {}).get('error', {}).get('message', '本战结算状态未确认'))
            return False
        self.last_battle = None
        self.battle_prepared = False
        self.battle_decided = False
        self.battle_invalid_reason = None
        self.waiting_for_observation = False
        self.observation_wait_started = None
        self.inventory_dirty = True
        self._record({'op': 'round_finished', 'source': 'hif_standings'})
        return True

    def invalidate_battle(self, context, reason):
        self.discard_pending(context)
        if self.continuous:
            self.stop(context, reason)
            return
        if self.battle_invalid_reason is None:
            self.battle_invalid_reason = reason
            self._record({"op": "battle_state", "status": "invalidated", "reason": reason})
            logger.info(f"实验出牌本场结束：{reason}；后续由 EX 出牌")

    def discard_pending(self, context):
        last, self.last_battle = self.last_battle, None
        if last is not None:
            self._call(context, "submitted", {"decision_id": last["decision_id"], "index": last["index"], "confirmed": False})

    def action_receipt(self, context, kind, *, name=None, confirmed=True):
        if not self.continuous:
            self.invalidate_battle(context, f"EX 已执行 {kind}，首手对照结束")
            return
        self.discard_pending(context)
        reply = self._call(context, "action_receipt", {"kind": kind, "name": name, "confirmed": confirmed})
        if reply is not None and reply.get("ok") is not True:
            self.stop(context, (reply.get("error") or {}).get("message", f"{kind} 状态未确认"))

    def choose(self, context, image, candidates, baseline, *, kind, remaining=None, reward_layout=None, reward_controls=None):
        if self.failed or not candidates or context.tasker.stopping:
            return None
        if kind == "battle" and not self.continuous and (self.battle_invalid_reason is not None or self.battle_decided):
            if self.last_battle is not None:
                self.invalidate_battle(context, "首个决策未确认执行，已结束本场对照")
            return None
        # A previous suggestion may never have reached submission (animation,
        # named drink, held card or failed selection). Never advance its sim.
        self.discard_pending(context)
        if self.failed:
            return None
        rows = [{"index": i, "name": item.get("rule_name") or item.get("name", ""),
                 "box": [int(v) for v in item["box"]]} for i, item in enumerate(candidates)]
        baseline_index = next((i for i, item in enumerate(candidates) if item is baseline), None)
        start = time.monotonic()
        details = []
        if kind == "reward" and self.continuous:
            from PIL import Image
            from custom.removal import selected_card_box_matches

            if self.config.get('automatic_state') and getattr(self, 'inventory_dirty', False):
                if not self.refresh_reward_inventory(context, reward_layout):
                    return None

            self.output.mkdir(parents=True, exist_ok=True)
            for row in rows:
                if context.tasker.stopping:
                    return None
                x, y, w, h = row['box']
                frame = context.tasker.controller.post_screencap().wait().get()
                if not selected_card_box_matches(frame, row['box']):
                    context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()
                time.sleep(0.35)
                frame = context.tasker.controller.post_screencap().wait().get()
                if not selected_card_box_matches(frame, row['box']):
                    self.stop(context, "奖励卡选中位置未确认")
                    return None
                detail_path = self.output / f"reward-{self.sequence + 1}-{row['index']}.png"
                Image.fromarray(frame[:, :, :3][:, :, ::-1]).save(detail_path)
                details.append({'index': row['index'], 'box': row['box'], 'frame_path': str(detail_path)})
        reply = self._frame_call(context, "frame_" + kind, image, {
            "candidates": rows, "remaining": remaining, "ex_index": baseline_index,
            **({'reward_layout': reward_layout} if reward_layout is not None else {}),
            **({'reward_controls': reward_controls} if reward_controls is not None else {}),
            **({'reward_details': details} if details else {}),
        })
        if not self.config.get('save_frames', False):
            for detail in details:
                Path(detail['frame_path']).unlink(missing_ok=True)
        if reply is None:
            return None
        if kind == 'battle' and self.transient_observation(context, reply):
            return None
        result = reply.get("result") or {}
        if not isinstance(result, dict):
            result = {}
        if kind == 'reward' and result.get('reward_action') == 'reroll' and reply.get('ok') is True:
            permitted = (self.continuous and isinstance(reward_controls, dict)
                         and reward_controls.get('reroll_remaining', 0) > 0
                         and reward_controls.get('reroll_attempts', 3) < 3)
            if not permitted:
                self.stop(context, '策略请求再抽选，但当前次数未确认')
                return None
            applied = self.mode == 'apply' and not context.tasker.stopping
            self._record({'op': kind, 'mode': self.mode, 'candidates': rows, 'reply': reply,
                          'applied': applied, 'scope': 'acquisition_decision'})
            logger.info(f"auto-gakumas 选牌：再抽选（{'采用' if applied else '仅对照'}）")
            return {'policy_action': 'reroll'} if applied else None
        index = result.get("index")
        valid_index = type(index) is int and 0 <= index < len(candidates)
        if reply.get('ok') is True and self.continuous:
            for proof in result.get('mapping', []):
                slot = proof.get('index')
                if type(slot) is not int or not 0 <= slot < len(rows) or rows[slot]['name'] not in ('', '未知'):
                    continue
                box, name = proof.get('box'), proof.get('name')
                if (isinstance(name, str) and name.strip() and isinstance(box, list) and len(box) == 4
                        and all(type(v) in (int, float) for v in box)
                        and max(abs(a-b) for a, b in zip(box, rows[slot]['box'])) <= 8):
                    rows[slot]['name'] = name.rstrip('+')
                    candidates[slot]['name'] = candidates[slot]['rule_name'] = rows[slot]['name']
        known = valid_index and isinstance(rows[index]["name"], str) and rows[index]["name"] not in ("", "未知")
        decision_id = result.get("decision_id")
        has_receipt = kind != "battle" or isinstance(decision_id, str) and bool(decision_id)
        accepted = reply.get("ok") is True and known and has_receipt and not context.tasker.stopping
        applied = accepted and self.mode == "apply"
        self._record({"op": kind, "mode": self.mode, "candidates": rows, "ex_index": baseline_index,
                      "reply": reply, "applied": applied, "seconds": time.monotonic() - start,
                      "scope": ("continuous_battle" if self.continuous else "first_battle_decision") if kind == "battle" else "acquisition_ranking"})
        if accepted:
            logger.info(f"auto-gakumas {('出牌' if kind == 'battle' else '选牌')}：{rows[index]['name']}"
                        f"（{'采用' if applied else '仅对照'}；{time.monotonic() - start:.2f} 秒）")
            if kind == "battle":
                self.battle_decided = True
                self.last_battle = {"decision_id": result.get("decision_id"), "index": index, "candidates": rows}
            elif kind == "reward":
                if reward_layout == 'change':
                    self.exchange_target_id = next((proof['card_id'] for proof in result.get('mapping', [])
                                                    if proof.get('index') == index), None)
                self.battle_invalid_reason = None
                self.battle_decided = False
                self.battle_prepared = False
                self.inventory_dirty = applied
            return candidates[index] if applied else None
        reason = (reply.get("error") or {}).get("message") or result.get("reason", "回复未提供有效的已识别候选")
        if self.strict:
            self.stop(context, reason)
            return None
        if reason != self.last_message:
            logger.info(f"实验策略未参与本次{kind}选择：{reason}；采用 EX 策略")
            self.last_message = reason
        return None

    def submitted(self, context, name, box):
        last, self.last_battle = self.last_battle, None
        if last is None:
            self.invalidate_battle(context, "EX 已执行未纳入实验记录的出牌")
            return
        matches = [row for row in last["candidates"] if row["name"] == name and row["box"] == list(box)]
        confirmed = len(matches) == 1 and matches[0]["index"] == last["index"]
        reply = self._call(context, "submitted", {"decision_id": last["decision_id"], "index": last["index"], "confirmed": confirmed})
        if self.continuous:
            if not confirmed or (reply is not None and reply.get("ok") is not True):
                self.stop(context, "实际出牌与策略决策不一致，停止并保留本场记录")
            return
        self.invalidate_battle(context, "首个出牌决策已完成" if confirmed else "EX 执行了另一张牌，实验状态未继续推演")

    def exchange_ranking(self, context):
        target = getattr(self, 'exchange_target_id', None)
        if type(target) is not int:
            self.stop(context, '换入牌身份未记录，请从换入目标页继续')
            return None
        reply = self._call(context, 'rank_exchange_sources', {'target_id': target})
        ranking = (reply or {}).get('result', {}).get('ranking')
        if (reply or {}).get('ok') is not True or not ranking:
            self.stop(context, (reply or {}).get('error', {}).get('message', '换出评分未返回候选'))
            return None
        self._record({'op': 'exchange_ranking', 'target_id': target, 'reply': reply})
        return ranking


def configure(context, path=None, params=None):
    """Called once at Produce entry; never affects non-HIF cultivation."""
    global _session
    if _session is not None:
        _session.close()
    _session = None
    from custom.params import action_params

    engine = action_params(params).get("policy_engine")
    if engine == "ex":
        logger.info("出牌与选牌策略：EX")
        return True
    explicit = engine == "auto_gakumas"
    path = Path(path or CONFIG_PATH)
    if not path.exists():
        if explicit:
            logger.error("auto-gakumas 尚未配置：请先安装策略并设置 config/policy_experiment.json")
            return False
        return True
    try:
        config = json.loads(path.read_text("utf-8"))
        if not isinstance(config, dict):
            raise ValueError("策略配置必须是 JSON 对象")
        if explicit:
            config.update(mode="apply", continuous=True, strict=True)
        mode = config.get("mode", "off")
        if mode == "off":
            return True
        if mode not in ("observe", "apply"):
            raise ValueError("mode 必须为 off、observe 或 apply")
        from custom.hif import _next_targets
        entry = context.get_node_data("ProduceEntryFlag") or {}
        scenario = context.get_node_data("ProduceChooseScenario") or {}
        templates = scenario.get("recognition", {}).get("param", {}).get("template", scenario.get("template", []))
        is_hif = "ProduceEntryHIF" in _next_targets(entry.get("next", [])) or "produce/produce_mainpage_hif.png" in templates
        if not is_hif:
            if explicit:
                raise ValueError("当前剧本不是 HIF，不能启用 auto-gakumas")
            logger.info("实验策略仅用于 HIF，本次使用 EX 策略")
            return True
        for key in ("python", "worker", "source_dir", "loadout_path"):
            if not isinstance(config.get(key), str) or not Path(config[key]).is_absolute() or not Path(config[key]).exists():
                raise ValueError(f"{key} 需要已存在的绝对路径")
        if "cache_dir" in config and (not isinstance(config["cache_dir"], str) or not Path(config["cache_dir"]).is_absolute()):
            raise ValueError("cache_dir 需要绝对路径")
        for key, default, minimum, maximum in (("timeout_seconds", 180, 1, 600),
                                              ("ppo_episodes", 2000, 1, 10000),
                                              ("ismcts_simulations", 64, 1, 512)):
            value = config.get(key, default)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{key} 范围为 {minimum}–{maximum}")
        output = ROOT / "debug/policy-experiment" / str(time.time_ns())
        _session = ExperimentSession(config, output, task_id=_task_id(context))
        scope = "连续出牌与选牌" if config.get("continuous") else "首个出牌决策对照"
        logger.info(f"HIF auto-gakumas：{mode}，{scope}；饮料继续按当前配置执行")
        return True
    except (OSError, ValueError, TypeError) as error:
        if explicit:
            logger.error(f"auto-gakumas 配置不可用：{error}")
            return False
        logger.warning(f"实验策略配置未启用：{error}；本次使用 EX 策略")
        return True


def _task_id(context):
    getter = getattr(context, "get_task_job", None)
    if getter is None:
        return None
    job_id = getter().job_id
    return job_id if type(job_id) is int else None


def current(context=None):
    # Produce's session must not leak into a subsequent IdolRoad or other task
    # that also uses ProduceCardsAuto without passing through Produce entry.
    if _session is not None and getattr(_session, "task_id", None) is not None:
        if context is None or _task_id(context) != _session.task_id:
            return None
    return _session


@atexit.register
def close():
    if _session is not None:
        _session.close()
