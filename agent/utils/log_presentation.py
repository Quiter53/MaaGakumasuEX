"""Console presentation only. Full original records remain in the debug log."""

import re
import json
from pathlib import Path

_cached = (None, False)


def detailed_logs_enabled():
    global _cached
    path = Path("config/card_lists.json")
    try:
        stat = path.stat()
        stamp = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
        if stamp != _cached[0]:
            doc = json.loads(path.read_text(encoding="utf8"))
            _cached = (stamp, isinstance(doc, dict) and doc.get("detailedLogsEnabled") is True)
        return _cached[1]
    except (OSError, ValueError, TypeError):
        _cached = (None, False)
        return False


def concise_message(message, level):
    if level in ("DEBUG", "TRACE"):
        return None
    # These are bookkeeping, repeated probes and framework internals.
    if any(word in message for word in ("AgentServer", "已加载修订", "pip", "奖励操作预算", "已保存低置信度卡牌现场", "保存卡牌现场失败")):
        return None
    # Keep the existing measured play duration, without admitting arbitrary
    # diagnostic parameters or claiming an unconfirmed click was successful.
    play_time = re.fullmatch(r"出牌点击已观察\s+耗时[:：](\d+(?:\.\d+)?)秒", message)
    if play_time:
        return f"出牌点击已观察（耗时 {play_time[1]} 秒）"
    message = re.sub(r"[,，；;]\s*(?:点击坐标|坐标|box|roi|score|margin|source|来源|置信度|候选|耗时|参数|原因)[：:=].*", "", message, flags=re.I)
    message = re.sub(r"\s*耗时[:：].*", "", message)
    if re.search(r"[\w.-]\s*=|Produce[A-Z]\w+|(?<![A-Za-z])(?:OCR|ONNX|Traceback|Exception|PID|True|False|None)(?![A-Za-z])|[A-Za-z]:[\\/]|\.py\b|\{['\"]", message):
        if level in ("ERROR", "CRITICAL"):
            return "操作未完成，请查看详细日志。"
        if level == "WARNING":
            return "当前画面暂未确认，正在重新检查。"
        return None
    return message.strip() or None
