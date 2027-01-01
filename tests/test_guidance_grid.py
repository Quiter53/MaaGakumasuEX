import numpy as np
import pytest
from custom import strategy_result
from utils.log_presentation import concise_message
from custom.produce.shop_customization import customization_grid


def test_guidance_grid_accepts_large_cards_and_rejects_spanning_boxes():
    frame = np.zeros((1280, 720, 3), np.uint8)
    tiles = [[49 + 160 * col, top + col % 2, 141, 139 + col] for top in (635, 795) for col in range(4)]
    noise = [[49, 635, 141, 300], [49, 955, 141, 141], tiles[0]]
    assert customization_grid(frame, tiles[::-1] + noise, True) == [tiles[:4], tiles[4:]]
    with pytest.raises(InterruptedError):
        customization_grid(frame, tiles[1:] + noise[:-1], True)
    with pytest.raises(InterruptedError):
        customization_grid(frame, tiles, False)


@pytest.mark.parametrize("recovery", [True, False])
@pytest.mark.parametrize("result,level", [("成功", "success"), ("未确认", "warning"), ("跳过", "info"), ("未完成", "warning")])
def test_result_visible_in_concise_logs(monkeypatch, recovery, result, level):
    messages = []
    monkeypatch.setattr(strategy_result.logger, level, messages.append)
    strategy_result.report("自定义", result, "余额核对", recovery=recovery)
    expected = ("保底" if recovery else "原策略") + result
    assert expected in concise_message(messages[0], level.upper())
