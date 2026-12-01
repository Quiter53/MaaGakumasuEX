"""Read the live turn order, active effects and bottles before first input."""
import time

import numpy as np

from .shop import ocr
from .scroll import scroll_list
from .drink_policy import CATALOG
from .battle_drinks import BattleDrinkSession
from .policy_profile import PolicyProfileReader


class PolicyBattleReader(PolicyProfileReader):
    def playable(self):
        frame = self.capture()
        hit = self.context.run_recognition('ProduceRecognitionSkipRound', frame)
        return bool(hit and hit.hit and ocr(self.context, frame, [0, 0, 160, 45], ['残りターン']))

    def wait_playable(self, context=None):
        for _ in range(25):
            if self.playable():
                return True
            time.sleep(.2)
        return False

    def close_panel(self, point):
        self.controller.post_click(*point).wait()
        for _ in range(25):
            if self.playable():
                return
            time.sleep(.2)
        raise InterruptedError('资料弹窗关闭后未返回出牌页')

    def scroll_effects(self, forward):
        start, end = ((600, 650), (600, 230)) if forward else ((600, 230), (600, 650))
        if not scroll_list(self.context, start, end):
            raise InterruptedError('状态详情滚动未完成')
        time.sleep(.3)
        return self.capture()

    @staticmethod
    def same_effects(a, b):
        # The gaps between cards are translucent and reflect the moving stage.
        # Compare opaque white-card rows and dark glyphs inside those rows.
        def signature(frame):
            rows = frame[30:720:2, 670, :3].min(1) > 240
            ink = (frame[30:720:2, 140:620:2, :3].max(2) < 180) & rows[:, None]
            return rows, ink
        rows_a, ink_a = signature(a)
        rows_b, ink_b = signature(b)
        return np.mean(rows_a != rows_b) < .01 and np.mean(ink_a != ink_b) < .005

    def read(self):
        for _ in range(15):
            if self.playable():
                break
            time.sleep(.2)
        else:
            raise InterruptedError('战斗资料读取需要可操作的出牌页')
        before = self.save('before', self.capture(), [0, 0, 720, 850])
        self.controller.post_click(60, 85).wait()
        frame, _ = self.wait([30, 115, 300, 65], '現在.*ターン目')
        self.settle_panel((30, 120, 655, 990))
        frame = self.capture()
        def move_turns(forward):
            a, b = ((600, 1010), (600, 470)) if forward else ((600, 470), (600, 1010))
            if not scroll_list(self.context, a, b):
                raise InterruptedError('回合顺序列表滚动未完成')
            self.settle_panel((40, 310, 635, 795))
            return self.capture()
        def same_turns(a, b):
            return np.mean(abs(a[310:1105:3, 40:675:3].astype(float)-b[310:1105:3, 40:675:3]) > 15) < .01
        stationary = 0
        for _ in range(15):
            following = move_turns(False)
            stationary = stationary+1 if same_turns(frame, following) else 0
            frame = following
            if stationary >= 2:
                break
        else:
            raise InterruptedError('回合顺序列表未回顶')
        pages, stationary = [], 0
        for index in range(15):
            pages.append(self.save(f'turns-{index:02}', frame, [35, 120, 650, 990]))
            following = move_turns(True)
            stationary = stationary+1 if same_turns(frame, following) else 0
            frame = following
            if stationary >= 2:
                break
        else:
            raise InterruptedError('回合顺序列表未读到底部')
        turns = dict(pages[0], pages=pages[1:])
        self.close_panel((360, 1158))
        self.controller.post_click(45, 260).wait()
        self.wait([125, 35, 535, 650], '好印象|やる気|好調|集中|メモリーアビリティ|みちなるシグナル')
        frame = self.capture()
        stationary = 0
        for _ in range(12):
            following = self.scroll_effects(False)
            stationary = stationary+1 if self.same_effects(frame, following) else 0
            frame = following
            if stationary >= 2:
                break
        else:
            raise InterruptedError('状态详情未回到顶部')
        effects, stationary = [], 0
        for index in range(20):
            effects.append(self.save(f'effects-{index:02}', frame, [40, 25, 640, 715]))
            following = self.scroll_effects(True)
            stationary = stationary+1 if self.same_effects(frame, following) else 0
            frame = following
            if stationary >= 2:
                break
        else:
            raise InterruptedError('状态详情未读到底部')
        self.close_panel((360, 753))
        drinks = []
        session = BattleDrinkSession(policy={})
        frame = self.capture()
        slots = session.occupied(self.context, frame)
        for slot in slots:
            name = session.identify(self.context, self.capture(), slot, self.wait_playable)
            if name is None:
                raise InterruptedError(f'饮料槽位 {slot+1} 未确认')
            drinks.append({'slot': slot, 'name': CATALOG[name]['jp'], 'playable': True})
        if slots != session.occupied(self.context, self.capture()):
            raise InterruptedError('读取期间饮料数量发生变化')
        after = self.save('after', self.capture(), [0, 0, 720, 850])
        return {'before': before, 'after': after, 'turns': turns, 'effects': effects,
                'drinks': drinks, 'complete': True, 'restored': self.playable()}
