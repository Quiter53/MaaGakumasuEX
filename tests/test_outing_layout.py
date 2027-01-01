from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest
from custom import hif, outing
from custom.outing_layout import CENTERS, read_panel, recover_buttons
from custom.reco.options_fallback import STRICT_MEMO, ProduceOptionsFailureFallback


def surface(count, selected, panel=None):
    frame = np.zeros((1280, 720, 3), np.uint8)
    if panel:
        top, left = panel
        frame[top:CENTERS[-count] - 55, left:667] = 246
    yy, xx = np.ogrid[-36:36, :614]
    mask = yy**2 + np.maximum(0, np.abs(xx - 307) - 271)**2 <= 36**2
    for index, center in enumerate(CENTERS[-count:]):
        frame[center - 36:center + 36, 53:667][mask] = (71, 156, 255) if index == selected else (217, 217, 217)
    return frame


@pytest.mark.parametrize("count,selected", [(2, None), (2, 0), (2, 1), (3, None), (3, 0), (3, 1), (3, 2)])
@pytest.mark.parametrize("panel", [(451, 53), (590, 232), (660, 53)])
def test_layout_before_ocr(monkeypatch, count, selected, panel):
    image = surface(count, selected, panel if selected is not None else None)
    centers = CENTERS[-count:]
    boxes = [NS(box=[53, cy - 35, 614, 80], score=.91) for i, cy in enumerate(centers) if i != selected]
    if count == 2 and panel[1] == 53 and selected is not None:
        # Even a spurious neutral template match cannot promote the effect panel.
        boxes.append(NS(box=[53, 661, 614, 80], score=.93))
    context = Mock()
    context.run_recognition.return_value = NS(all_results=boxes)
    monkeypatch.setattr(hif, "outing_header", lambda *_: [65, 48, 85, 26])
    monkeypatch.setattr("custom.reco.options_fallback.read_fallback_options", lambda *_: [])

    def words(ctx, pixels, roi, *args):
        assert roi[1] > centers[0] - 55
        return [NS(text=f"候補{index}", box=[84, cy - 17, 150, 34], score=.99) for index, cy in enumerate(centers)]

    monkeypatch.setattr(hif, "_ocr", words)
    rows, names = read_panel(context, image)
    assert names == [f"候補{i}" for i in range(count)]
    assert [row[1][1] + 40 for row in rows] == list(centers)
    assert recover_buttons(image) == ([row[1] for row in rows], selected)


@pytest.mark.parametrize("count", [2, 3])
@pytest.mark.parametrize("initial", [None, 0, 1])
def test_independent_recovery_without_templates_or_titles(monkeypatch, count, initial):
    def unexpected(*args):
        raise AssertionError("primary recognizer called")

    monkeypatch.setattr(outing, "read_panel", unexpected)
    monkeypatch.setattr("custom.reco.options_fallback.read_fallback_options", unexpected)
    monkeypatch.setattr(STRICT_MEMO, "recognize", lambda *_: None)
    monkeypatch.setattr(outing, "outing_header", lambda *_: [65, 48, 85, 26])
    monkeypatch.setattr(outing, "read_health", lambda *_: (17, 45))
    monkeypatch.setattr(outing, "read_points", lambda *_: 105)
    monkeypatch.setattr(outing.time, "sleep", lambda *_: None)
    monkeypatch.setattr("custom.produce.shared._detect_disconnect_screen", lambda *_: False)
    ctx = Mock()
    ctx.tasker.stopping = False
    controller = ctx.tasker.controller
    frames = {i: surface(count, i, (480, 53) if i is not None else None) for i in [None, *range(count)]}
    actions = []
    state = initial

    def words(ctx, image, roi):
        if roi[0] == 36:
            # No option title is inside the reward OCR crop.
            assert 385 + roi[3] < CENTERS[-count] - 36
            return [NS(box=[80, 530, 300, 30], text="最大体力の40%分回復" if state == 0 else "最大体力の10%分回復")]
        return []

    def click(x, y):
        nonlocal state
        index = CENTERS[-count:].index(y)
        assert x == 360
        actions.append(("submit" if state == index else "preview", index))
        state = index
        return Mock()

    controller.post_screencap.return_value.wait.return_value.get.side_effect = lambda: frames[state]
    controller.post_click.side_effect = click
    monkeypatch.setattr(outing, "_texts", words)
    hit = ProduceOptionsFailureFallback().analyze(ctx, NS(image=frames[state]))
    assert hit and hit.detail == {"outing_recovery": True} and not actions
    outing.choose_outing(ctx, frames[state], recovery=True)
    assert [a for a in actions if a[0] == "submit"] == [("submit", 0)]
    assert actions[-1] == ("submit", 0)
    assert {i for action, i in actions if action == "preview"} | {initial} >= set(range(count))


@pytest.mark.parametrize("case", ["highlight_twice", "missing_middle", "cut_top", "blank", "flat", "non_outing", "portrait_crop"])
def test_shape_recovery_rejects_ambiguous_pages(case, monkeypatch):
    image = surface(3, 1)
    if case == "highlight_twice":
        image[850:950] = surface(3, 2)[850:950]
    if case == "missing_middle":
        image[750:850] = 0
    if case == "cut_top":
        image[640:694] = 0
    if case == "blank":
        image[:] = 255
    if case == "flat":
        image[864:936, 53:667] = 218
    if case == "portrait_crop":
        image = image[:1000]
    monkeypatch.setattr(outing, "outing_header", lambda *_: None if case == "non_outing" else [65, 48, 85, 26])
    assert outing.recovered_page(Mock(), image) is None


@pytest.mark.parametrize("count", [2, 3])
def test_long_white_caption_does_not_erase_highlight(count):
    from custom.outing_layout import _highlights

    image = surface(count, 0, (470, 100))
    cy = CENTERS[-count]
    image[cy - 17:cy + 17, 90:506:2] = 255
    image[cy - 17:cy + 17, 91:506:4] = 255
    assert len(_highlights(image)) == 1
    boxes, selected = recover_buttons(image)
    assert len(boxes) == count and selected == 0
