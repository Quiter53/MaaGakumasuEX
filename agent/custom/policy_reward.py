"""Read reward details only after the requested selection is observed."""
import time

from .shop import ocr
from .removal import selected_card_box_matches


def selected_detail(context, reference, candidates, target, *, layout=None):
    from .produce.rewards import ProduceChooseRewardAuto

    signature = ProduceChooseRewardAuto._scene_signature(reference, candidates)
    controller = context.tasker.controller
    roi = [100, 500, 470, 65] if layout == 'change' else [100, 485, 470, 60]
    previous = None
    clicks = 0
    last_click_poll = -6
    for poll in range(12):
        if context.tasker.stopping:
            return None
        frame = controller.post_screencap().wait().get()
        current = ProduceChooseRewardAuto._scene_signature(frame, candidates)
        if not ProduceChooseRewardAuto._reward_frames_stable(signature, current):
            # Foil sparkles and selection highlights also change this pixel
            # signature. Wait for the original row to settle before deciding
            # it changed; no input or detail read is allowed on that frame.
            previous = None
            time.sleep(.15)
            continue
        selected = selected_card_box_matches(frame, target['box'])
        title = None
        if selected:
            parts = ocr(context, frame, roi, ['.*'])
            if parts and all(float(part.score) >= .8 for part in parts):
                title = ''.join(part.text for part in sorted(parts, key=lambda part: part.box[0])).strip()
            if title and title == previous:
                return frame
        # Controller completion acknowledges delivery, not game selection.
        # Re-select only when the unchanged reward row still shows another
        # selected card; never click a changed page or its Receive button.
        other_selected = any(selected_card_box_matches(frame, item['box'])
                             for item in candidates if item is not target)
        if not selected and (clicks == 0 or (poll - last_click_poll >= 6 and other_selected)) and clicks < 2:
            x, y, width, height = target['box']
            controller.post_click(x + width // 2, y + height // 2).wait()
            clicks += 1
            last_click_poll = poll
        previous = title
        time.sleep(.15)
    return None
