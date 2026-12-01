"""Read the live HIF notebook and selected qualifier memory before scoring."""
import time
from pathlib import Path

import numpy as np
from PIL import Image

from .shop import ocr
from .scroll import scroll_list


def battle_ready(context, image):
    """Use the same battle HUD and SKIP landmarks as the card controller."""
    for name in ('ProduceRecognitionHealthFlag', 'ProduceRecognitionSkipRound'):
        hit = context.run_recognition(name, image)
        if not hit or not hit.hit:
            return False
    return True


class PolicyProfileReader:
    def __init__(self, context, output):
        self.context = context
        self.controller = context.tasker.controller
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        self.frames = []

    def capture(self):
        if self.context.tasker.stopping:
            raise InterruptedError('任务已停止')
        return self.controller.post_screencap().wait().get()

    def wait(self, roi, expected):
        for _ in range(35):
            frame = self.capture()
            rows = ocr(self.context, frame, roi, [expected])
            if rows:
                return frame, rows
            time.sleep(.2)
        raise InterruptedError(f'页面未出现：{expected}')

    def click_text(self, roi, expected):
        _, rows = self.wait(roi, expected)
        if len(rows) != 1:
            raise InterruptedError(f'按钮位置不唯一：{expected}')
        x, y, w, h = rows[0].box
        self.controller.post_click(x+w//2, y+h//2).wait()

    def open_battle_menu(self):
        """Confirm the menu transition; the battle intro can ignore input."""
        from .owned_deck import bag_box

        for attempt in range(40):
            frame = self.capture()
            if ocr(self.context, frame, [220, 985, 120, 60], ['P手帳']):
                return
            # An open menu blurs the battle HUD. Only retry while the actual
            # closed battle controls are visible, never toggle an open panel.
            if attempt % 5 == 0 and battle_ready(self.context, frame) and bag_box(self.context, frame) is not None:
                self.controller.post_click(652, 1200).wait()
            time.sleep(.2)
        raise InterruptedError('战斗菜单未打开')

    def settle_panel(self, roi=(25, 190, 665, 910)):
        x, y, w, h = roi
        previous, stable = None, 0
        for _ in range(20):
            frame = self.capture()[y:y+h:3, x:x+w:3].astype(float)
            stable = stable + 1 if previous is not None and np.mean(abs(frame-previous) > 15) < .01 else 0
            if stable >= 2:
                return
            previous = frame
            time.sleep(.2)
        raise InterruptedError('资料面板动画尚未结束')

    def save(self, name, frame, roi):
        path = self.output / f'{name}.png'
        Image.fromarray(frame[:, :, :3][:, :, ::-1]).save(path)
        rows = ocr(self.context, frame, roi, ['.*'])
        record = {'frame_path': str(path), 'lines': [
            {'text': row.text, 'box': list(row.box), 'score': float(row.score)} for row in rows]}
        self.frames.append(record)
        return record

    def read(self):
        # The action page exposes the P notebook; the bottom paper icon is a log.
        frame = self.capture()
        battle = battle_ready(self.context, frame)
        if battle:
            self.open_battle_menu()
            self.settle_panel((35, 900, 650, 240))
            self.click_text([220, 985, 120, 60], 'P手帳')
        else:
            self.click_text([570, 680, 145, 65], 'P手帳')
        self.wait([30, 1070, 230, 90], 'スケジュール')
        self.settle_panel()
        schedule = self.save('schedule', self.capture(), [20, 20, 680, 310])
        self.click_text([480, 1075, 200, 80], '編成')
        self.wait([450, 175, 180, 65], '本戦')
        self.settle_panel()
        profile = self.save('profile', self.capture(), [175, 250, 520, 255])
        self.click_text([500, 550, 190, 75], '編成詳細')
        self.wait([20, 1045, 160, 75], '基本情報')
        self.settle_panel()
        self.click_text([280, 1045, 145, 75], 'アビリティ')
        self.wait([20, 20, 380, 80], 'Pアイドルアビリティ')
        previous, stationary = None, 0
        ability_pages = []
        for index in range(20):
            frame = self.capture()
            if not ocr(self.context, frame, [280, 1045, 145, 75], ['アビリティ']):
                raise InterruptedError('回忆能力页已变化')
            crop = frame[45:980:3, 25:690:3].astype(float)
            stationary = stationary + 1 if previous is not None and np.mean(abs(crop-previous) > 15) < .015 else 0
            ability_pages.append(self.save(f'abilities-{index:02}', frame, [25, 40, 665, 990]))
            if stationary >= 2:
                break
            previous = crop
            if not scroll_list(self.context, (600, 940), (600, 250)):
                raise InterruptedError('回忆能力列表滑动未完成')
            time.sleep(.4)
        else:
            raise InterruptedError('回忆能力列表未到底')
        self.controller.post_click(80, 1210).wait()
        self.wait([30, 1070, 230, 90], 'スケジュール')
        self.controller.post_click(360, 1192).wait()
        if battle:
            # The turn label is already visible through the closing notebook.
            # Wait for the actual inventory button and playable control before
            # handing the frame to the next reader.
            from .owned_deck import bag_box
            for index in range(35):
                frame = self.capture()
                hit = self.context.run_recognition('ProduceRecognitionSkipRound', frame)
                if hit and hit.hit and bag_box(self.context, frame) is not None:
                    break
                if index == 0:
                    Image.fromarray(frame[:, :, :3][:, :, ::-1]).save(self.output / 'notebook-closing.png')
                time.sleep(.2)
            else:
                raise InterruptedError('手帐关闭后尚未返回可操作出牌页')
        else:
            self.wait([150, 820, 440, 90], '行動.*選択')
        return {'profile': profile, 'schedule': schedule, 'abilities': ability_pages, 'restored': True}
