"""Collect the complete live owned deck for external policy scoring."""
import copy
import time
import unicodedata
from pathlib import Path

import numpy as np
from PIL import Image
from card_name_text import canonical_card_title

from .shop import ocr
from .removal import selected_card_box_matches
from .deck_scan import deck_scrollbar_position
from .owned_deck import RowCounts, OwnedDeckReader, same_page, drawer_info
from .card_visual import _load_card_catalog


def same_verified_row(left, right):
    """Compare full selected-card titles; foil animation changes artwork pixels."""
    return len(left) == len(right) and bool(left) and all(
        a.get('name_key') and a['name_key'] == b.get('name_key')
        and a.get('policy_detail', {}).get('title') == a['name_key']
        and b.get('policy_detail', {}).get('title') == b['name_key']
        for a, b in zip(left, right)
    )


def same_grid_layout(left, right):
    """Confirm scrolling has settled independently of animated card artwork."""
    # The fixed layout toggle can intermittently hide a bottom card edge.
    # Use unobscured rows as position anchors; inventory merging revisits the
    # covered row after scrolling it into view.
    left = [r for r in (left or []) if max(c['box'][1]+c['box'][3] for c in r) <= 935]
    right = [r for r in (right or []) if max(c['box'][1]+c['box'][3] for c in r) <= 935]
    return bool(left and right and len(left) == len(right) and all(
        len(a) == len(b) and all(max(abs(x-y) for x, y in zip(c['box'], d['box'])) <= 6
                               for c, d in zip(a, b))
        for a, b in zip(left, right)))


def inventory_at_top(image, total, rows):
    # Small decks fit without a scrollbar. Larger decks use the observed
    # drawer thumb, not animated artwork or a toggle-covered bottom row.
    if rows and sum(len(row) for row in rows) == total:
        return True
    thumb = deck_scrollbar_position(image, top=395, bottom=1005, stripe=(699, 711))
    return thumb is not None and thumb[0] == 405


def merge_inventory_page(tracker, rows):
    """Defer a bottom row hidden by the layout button until its edges are visible.

    A genuine final short row is accepted only when the observed total proves
    completion. Otherwise retain the preceding complete row for the next swipe.
    """
    candidate = copy.copy(tracker)
    candidate.rows = [[dict(cell) for cell in row] for row in tracker.rows]
    candidate.lower = tracker.lower.copy()
    candidate.add(rows)
    if '__complete_deck__' in candidate.result():
        return candidate, rows
    if rows and len(rows[-1]) < 4:
        bottom = max(cell['box'][1] + cell['box'][3] for cell in rows[-1])
        top = min(cell['box'][1] for cell in rows[-1])
        # The fourth column's lower/right frame intersects the fixed toggle.
        if top < 1000 and bottom > 935:
            rows = rows[:-1]
            candidate = copy.copy(tracker)
            candidate.rows = [[dict(cell) for cell in row] for row in tracker.rows]
            candidate.lower = tracker.lower.copy()
            candidate.add(rows)
    return candidate, rows


class PolicyInventoryReader(OwnedDeckReader):
    # Every slot is subsequently selected and its full title confirmed twice.
    # This stage verifies click geometry, not card identity.
    stable_page = staticmethod(same_grid_layout)

    def __init__(self, context, output, *, prior_cards=()):
        super().__init__(context)
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        self.details = []
        self.deck = []
        self.items = []
        self.deadline = time.monotonic() + 180
        self.allow_sections = True
        self.prior_cards = list(prior_cards)

    def stable(self):
        image = self.capture()
        if ocr(self.context, image, [20, 20, 350, 80], ['所持Pアイテム']):
            tabs = ocr(self.context, image, [45, 1000, 390, 95], ['スキルカード'])
            if len(tabs) != 1:
                return None
            self.click(tabs[0].box)
        toggle = self.context.run_recognition('ProduceRecognitionPoint', image, pipeline_override={
            'ProduceRecognitionPoint': {'recognition': 'TemplateMatch', 'roi': [605, 935, 90, 65],
                'template': ['produce/policy_grid_view.png'], 'threshold': .9}})
        if toggle and toggle.hit:
            self.click(list(toggle.box))
        result = super().stable()
        if result is None:
            return None
        image, total, rows = result
        # The bottom tab covers the orange selection corners of the last row.
        # Read that row after scrolling it fully into the card viewport.
        visible = [row for row in rows if max(c['box'][1] + c['box'][3] for c in row) <= 990]
        return (image, total, visible) if visible else None

    def resolve_unknowns(self, image, rows, wanted=None):
        for row in rows:
            for cell in row:
                self.click(cell['box'])
                previous = None
                for _ in range(4):
                    frame = self.capture()
                    if drawer_info(self.context, frame) is None:
                        raise InterruptedError('持有卡页面已变化')
                    title = None
                    if selected_card_box_matches(frame, cell['box']):
                        parts = ocr(self.context, frame, [180, 105, 440, 55], ['.*'])
                        if parts and all(float(part.score) >= .8 for part in parts):
                            title = ''.join(unicodedata.normalize('NFKC', p.text) for p in sorted(parts, key=lambda p: p.box[0])).strip()
                            title = canonical_card_title(title, [row['name'] for row in _load_card_catalog().values()]) or title
                    if title and title == previous:
                        path = self.output / f'owned-{len(self.details):03}.png'
                        Image.fromarray(frame[:, :, :3][:, :, ::-1]).save(path)
                        record = {'title': title, 'box': cell['box'], 'frame_path': str(path)}
                        if title.endswith('++'):
                            record['current_effect'] = self.read_owned_effect(frame, path)
                        if self.customized(frame, cell['box']):
                            record['customization'] = self.read_customization(len(self.details), title)
                        self.details.append(record)
                        cell.update(name_key=title, policy_detail=record)
                        break
                    previous = title
                    time.sleep(.15)
                else:
                    Image.fromarray(frame[:, :, :3][:, :, ::-1]).save(self.output / 'unresolved.png')
                    raise InterruptedError(f'持有卡完整标题或选中位置未确认：{cell["box"]}, {previous!r}')
        return rows

    @staticmethod
    def customized(frame, box):
        x, y, w, h = box
        patch = frame[y+int(h*.64):y+int(h*.88), x+int(w*.45):x+int(w*.65), :3].astype('int16')
        blue, green, red = (patch[:, :, i] for i in range(3))
        return int(((green >= 145) & (green-red >= 45) & (green-blue >= 25) & (red < 115)).sum()) >= 24

    def read_owned_effect(self, frame, path):
        record = {'frame_path': str(path), 'source': 'owned_effect'}
        for key, roi in (('lines', [185, 155, 510, 235]), ('cost', [630, 105, 65, 50])):
            rows = ocr(self.context, frame, roi, ['.*'])
            record[key] = [{'text': r.text, 'box': list(r.box), 'score': float(r.score)} for r in rows]
        return record

    def read_customization(self, index, title):
        frame = self.capture()
        buttons = ocr(self.context, frame, [20, 265, 170, 115], ['カスタマイズ確認'])
        if len(buttons) != 1:
            # Battle inventory disables the customization editor. Carry the
            # exact per-card options read in this cultivation's preparation;
            # no customization can be edited during the battle itself.
            prior = [r for r in self.prior_cards if r['title'] == title and r.get('customization')]
            if prior and all(r['customization'] == prior[0]['customization'] for r in prior):
                return prior[0]['customization']
            # The battle drawer exposes the resulting effect and the green
            # customization count even though its editor is disabled.
            path = self.output / f'customization-owned-{index:03}.png'
            Image.fromarray(frame[:, :, :3][:, :, ::-1]).save(path)
            record = self.read_owned_effect(frame, path)
            rows = ocr(self.context, frame, [91, 210, 35, 35], ['.*'])
            record['count'] = [{'text': r.text, 'box': list(r.box), 'score': float(r.score)} for r in rows]
            return record
        self.click(buttons[0].box)
        for _ in range(10):
            frame = self.capture()
            if ocr(self.context, frame, [30, 75, 420, 80], ['カスタマイズ詳細']):
                break
            time.sleep(.2)
        else:
            raise InterruptedError('专精详情未打开')
        path = self.output / f'customization-{index:03}.png'
        Image.fromarray(frame[:, :, :3][:, :, ::-1]).save(path)
        rows = ocr(self.context, frame, [30, 530, 655, 460], ['.*'])
        record = {'frame_path': str(path), 'lines': [
            {'text': row.text, 'box': list(row.box), 'score': float(row.score)} for row in rows]}
        buttons = ocr(self.context, frame, [220, 1110, 300, 110], ['閉じる'])
        if len(buttons) != 1:
            raise InterruptedError('专精详情关闭按钮未确认')
        self.click(buttons[0].box)
        for _ in range(10):
            frame = self.capture()
            if drawer_info(self.context, frame) is not None and not ocr(
                self.context, frame, [30, 75, 420, 80], ['カスタマイズ詳細']):
                return record
            time.sleep(.2)
        raise InterruptedError('未返回持有牌组')

    def count_cards(self, current, wanted):
        stationary = 0
        for _ in range(16):
            self.scroll(False)
            following = self.stable()
            if following is None:
                raise InterruptedError('持有卡回顶未确认')
            stationary = stationary + 1 if inventory_at_top(*following) else 0
            current = following
            if stationary >= 2:
                break
        else:
            raise InterruptedError('持有卡未回到顶部')
        tracker = RowCounts(current[1], {'__complete_deck__'}, row_match=same_verified_row)
        for _ in range(30):
            image, total, rows = current
            if total != tracker.total:
                raise InterruptedError('读取期间持牌数量发生变化')
            tracker, read_rows = merge_inventory_page(tracker, self.resolve_unknowns(image, rows))
            self._scroll_rows = read_rows
            if not tracker.valid:
                raise InterruptedError('持有卡滚动重叠未确认')
            if '__complete_deck__' in tracker.result():
                self.deck = [cell['policy_detail'] for row in tracker.rows for cell in row]
                self.read_items()
                return {'total': total}
            self.scroll(True)
            following = self.stable()
            if following is None or same_page(current[2], following[2]):
                frame = self.capture()
                Image.fromarray(frame[:, :, :3][:, :, ::-1]).save(self.output / 'scroll-unresolved.png')
                raise InterruptedError('未读到完整持有卡列表')
            current = following
        raise InterruptedError('持有卡列表超过扫描范围')

    def read_items(self):
        from .scroll import scroll_list

        def is_items(frame):
            return bool(ocr(self.context, frame, [20, 20, 350, 80], ['所持Pアイテム']))

        def move(forward):
            a, b = (900, 400) if forward else (400, 900)
            if not scroll_list(self.context, (600, a), (600, b)):
                raise InterruptedError('P 道具列表滑动未完成')
            time.sleep(.4)
            frame = self.capture()
            if not is_items(frame):
                raise InterruptedError('P 道具页面已变化')
            return frame

        def unchanged(a, b):
            # The gaps between item panels show the animated battle backdrop.
            # Compare white panel extents and their text, excluding those gaps.
            def content(frame):
                rows = frame[110:985:2, 680, :3].min(1) > 240
                ink = (frame[110:985:2, 190:665:2, :3].max(2) < 180) & rows[:, None]
                return rows, ink
            rows_a, ink_a = content(a)
            rows_b, ink_b = content(b)
            return np.mean(rows_a != rows_b) < .01 and np.mean(ink_a != ink_b) < .005

        frame = self.capture()
        tab = ocr(self.context, frame, [420, 1000, 230, 95], ['Pアイテム'])
        if len(tab) != 1:
            raise InterruptedError('P 道具页签未确认')
        self.click(tab[0].box)
        try:
            frame = self.capture()
            if not is_items(frame):
                raise InterruptedError('未进入 P 道具列表')
            stationary = 0
            for _ in range(15):
                following = move(False)
                stationary = stationary + 1 if unchanged(frame, following) else 0
                frame = following
                if stationary == 2:
                    break
            else:
                raise InterruptedError('P 道具列表未回顶')
            stationary = 0
            for index in range(15):
                path = self.output / f'items-{index:02}.png'
                Image.fromarray(frame[:, :, :3][:, :, ::-1]).save(path)
                lines = ocr(self.context, frame, [185, 105, 510, 895], ['.*'])
                self.items.append({'frame_path': str(path), 'lines': [
                    {'text': line.text, 'box': list(line.box), 'score': float(line.score)} for line in lines]})
                following = move(True)
                stationary = stationary + 1 if unchanged(frame, following) else 0
                frame = following
                if stationary == 2:
                    return
            raise InterruptedError('P 道具列表未到底')
        finally:
            frame = self.capture()
            if is_items(frame):
                tabs = ocr(self.context, frame, [45, 1000, 390, 95], ['スキルカード'])
                if len(tabs) == 1:
                    self.click(tabs[0].box)
