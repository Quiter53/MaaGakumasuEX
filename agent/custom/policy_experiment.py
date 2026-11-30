"""Opt-in HIF policy comparison through an isolated upstream worker.

EX owns recognition gates, card input, drinks and scene routing. The worker
receives real frames and must reject incomplete state rather than invent it.
"""

import atexit
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time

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
            self.failed = True
            self.worker.close()
            logger.warning(f"实验策略本次任务已停用：{error}；继续 EX 策略")
            self._record({"op": op, "status": "worker_error", "reason": str(error)})
            return None

    def begin_battle(self, context):
        # ProduceCardsAuto can re-enter the same battle after scene recovery.
        # Only a confirmed reward scene reopens the next battle's experiment.
        self.discard_pending(context)
        self._call(context, "reset_battle", {})

    def invalidate_battle(self, context, reason):
        self.discard_pending(context)
        if self.battle_invalid_reason is None:
            self.battle_invalid_reason = reason
            self._record({"op": "battle_state", "status": "invalidated", "reason": reason})
            logger.info(f"实验出牌本场结束：{reason}；后续由 EX 出牌")

    def discard_pending(self, context):
        last, self.last_battle = self.last_battle, None
        if last is not None:
            self._call(context, "submitted", {"decision_id": last["decision_id"], "index": last["index"], "confirmed": False})

    def choose(self, context, image, candidates, baseline, *, kind, remaining=None):
        if self.failed or not candidates or context.tasker.stopping:
            return None
        if kind == "battle" and (self.battle_invalid_reason is not None or self.battle_decided):
            if self.last_battle is not None:
                self.invalidate_battle(context, "首个决策未确认执行，已结束本场对照")
            return None
        # A previous suggestion may never have reached submission (animation,
        # named drink, held card or failed selection). Never advance its sim.
        self.discard_pending(context)
        if self.failed:
            return None
        from PIL import Image

        rows = [{"index": i, "name": item.get("rule_name") or item.get("name", ""),
                 "box": [int(v) for v in item["box"]]} for i, item in enumerate(candidates)]
        self.sequence += 1
        self.output.mkdir(parents=True, exist_ok=True)
        frame_path = self.output / f"frame-{self.sequence}.png"
        Image.fromarray(image[:, :, :3][:, :, ::-1]).save(frame_path)
        baseline_index = next((i for i, item in enumerate(candidates) if item is baseline), None)
        start = time.monotonic()
        try:
            reply = self._call(context, "frame_" + kind, {
                "frame_path": str(frame_path), "candidates": rows, "remaining": remaining,
                "ex_index": baseline_index,
            })
        finally:
            if not self.config.get("save_frames", False):
                frame_path.unlink(missing_ok=True)
        if reply is None:
            return None
        result = reply.get("result") or {}
        if not isinstance(result, dict):
            result = {}
        index = result.get("index")
        valid_index = type(index) is int and 0 <= index < len(candidates)
        known = valid_index and isinstance(rows[index]["name"], str) and rows[index]["name"] not in ("", "未知")
        decision_id = result.get("decision_id")
        has_receipt = kind != "battle" or isinstance(decision_id, str) and bool(decision_id)
        accepted = reply.get("ok") is True and known and has_receipt and not context.tasker.stopping
        applied = accepted and self.mode == "apply"
        self._record({"op": kind, "mode": self.mode, "candidates": rows, "ex_index": baseline_index,
                      "reply": reply, "applied": applied, "seconds": time.monotonic() - start,
                      "scope": "first_battle_decision" if kind == "battle" else "acquisition_ranking"})
        if accepted:
            logger.info(f"实验{('首个出牌决策' if kind == 'battle' else '拿卡')}：{rows[index]['name']}"
                        f"（{'采用' if applied else '仅对照'}；{time.monotonic() - start:.2f} 秒）")
            if kind == "battle":
                self.battle_decided = True
                self.last_battle = {"decision_id": result.get("decision_id"), "index": index, "candidates": rows}
            elif kind == "reward":
                self.battle_invalid_reason = None
                self.battle_decided = False
            return candidates[index] if applied else None
        reason = (reply.get("error") or {}).get("message") or result.get("reason", "回复未提供有效的已识别候选")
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
        self._call(context, "submitted", {"decision_id": last["decision_id"], "index": last["index"], "confirmed": confirmed})
        self.invalidate_battle(context, "首个出牌决策已完成" if confirmed else "EX 执行了另一张牌，实验状态未继续推演")


def configure(context, path=None):
    """Called once at Produce entry; never affects non-HIF cultivation."""
    global _session
    if _session is not None:
        _session.close()
    _session = None
    path = Path(path or CONFIG_PATH)
    if not path.exists():
        return
    try:
        config = json.loads(path.read_text("utf-8"))
        mode = config.get("mode", "off")
        if mode == "off":
            return
        if mode not in ("observe", "apply"):
            raise ValueError("mode 必须为 off、observe 或 apply")
        from custom.hif import _next_targets
        entry = context.get_node_data("ProduceEntryFlag") or {}
        if "ProduceEntryHIF" not in _next_targets(entry.get("next", [])):
            logger.info("实验策略仅用于 HIF，本次使用 EX 策略")
            return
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
        logger.info(f"HIF 实验策略：{mode}；每场仅测试首个出牌决策，保留 EX 饮料策略")
    except (OSError, ValueError, TypeError) as error:
        logger.warning(f"实验策略配置未启用：{error}；本次使用 EX 策略")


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
