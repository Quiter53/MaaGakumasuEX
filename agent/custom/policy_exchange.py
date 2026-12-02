"""Bind upstream swap scores to fully selected, currently visible owned cards."""
import time
import unicodedata

from .shop import ocr
from .removal import read_selected_card, selected_card_box_matches
from .card_visual import normalize_card_name


def title_key(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text) if c.isalnum() or c == '+')


def source_title(context, image):
    # The cost heart starts at x=630 on this page; it is not part of the title.
    rows = ocr(context, image, [175, 250, 430, 65], ['.*'])
    if not rows or any(float(row.score) < .8 for row in rows):
        return None
    return title_key(''.join(row.text for row in sorted(rows, key=lambda row: row.box[0])))


def probe_page(scanner, context, image, candidates, ranking):
    """Read exact variants before assigning scores; never score an art guess."""
    from .hif import is_hif_change_source
    from .produce import shared

    by_title = {title_key(row['title']): row for row in ranking}
    bases = {normalize_card_name(row['title']) for row in ranking}
    result = []
    for item in candidates:
        item = dict(item, detail_selected=False)
        if item.get('selectable') is False or item.get('name_key') not in bases:
            result.append(item)
            continue
        if item.get('policy_title') in by_title and item.get('identity_verified'):
            result.append(item)
            continue
        for old in result:
            old['detail_selected'] = False
        if context.tasker.stopping:
            return result
        x, y, w, h = item['box']
        context.tasker.controller.post_click(x+w//2, y+h//2).wait()
        previous = None
        for _ in range(5):
            time.sleep(.25)
            frame = context.tasker.controller.post_screencap().wait().get()
            if shared._detect_disconnect_screen(context, frame):
                scanner._interrupted = True
                return []
            if context.tasker.stopping or not is_hif_change_source(context, frame):
                return []
            selected = selected_card_box_matches(frame, item['box'])
            title = source_title(context, frame) if selected else None
            exact = read_selected_card(context, frame, change=True) if title in by_title else None
            if title and title == previous and exact and exact['name_key'] == normalize_card_name(by_title[title]['title']):
                row = by_title[title]
                item.update(exact, policy_title=title, policy_id=row['card_id'],
                            policy_score=row['score'], detail_selected=True)
                output = getattr(scanner, '_policy_exchange_output', None)
                if output is not None:
                    from PIL import Image
                    output.mkdir(parents=True, exist_ok=True)
                    Image.fromarray(frame[:, :, ::-1]).save(output / f'exchange-{time.time_ns()}-{row["card_id"]}.png')
                break
            previous = title
        result.append(item)
    return result
