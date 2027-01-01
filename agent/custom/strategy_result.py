"""Outcome reporting shared by cultivation transactions."""

import time

import numpy as np
from utils import logger

from .frame_geometry import reference_frame


def report(action, result, detail, *, recovery=False):
    method = "保底" if recovery else "原策略"
    message = f"{action} · {method}{result}，{detail}"
    if result == "成功":
        logger.success(message)
    elif result in ("未完成", "未确认"):
        logger.warning(message)
    else:
        logger.info(message)


def left_page(context, before, still_present, attempts=6):
    """Only acknowledge a transition on two fresh changed, nonblank frames."""
    from .produce.shared import _detect_disconnect_screen

    previous = before[120:1120:8, 40:680:8, :3].astype(np.int16)
    consecutive = 0
    for _ in range(attempts):
        if context.tasker.stopping:
            return False
        time.sleep(.25)
        current = context.tasker.controller.post_screencap().wait().get()
        if not reference_frame(current):
            consecutive = 0
            continue
        if _detect_disconnect_screen(context, current):
            return False
        pixels = current[120:1120:8, 40:680:8, :3]
        changed = pixels.std() > 10 and np.abs(pixels - previous).mean() > 12
        consecutive = consecutive + 1 if changed and not still_present(current) else 0
        if consecutive == 2:
            return True
    return False
