"""Filter the HIF saved-memory carousel by its explicit chibi idol selector."""

import time

import numpy as np
from maa.custom_action import CustomAction
from maa.agent.agent_server import AgentServer

from ..hif import read_hif_idol_selection
from ..shop import ocr
from ..params import action_params
from ..ocr_text import normalize_label

IDOL_FILTERS = dict(zip(
    ('花海咲季', '月村手毬', '藤田ことね', '有村麻央', '姫崎莉波', '葛城リーリヤ',
     '倉本千奈', '紫雲清夏', '篠澤広', '十王星南', '秦谷美鈴', '花海佑芽', '雨夜燕'),
    ('hanami_saki', 'tukimura_temari', 'huzita_kotone', 'arimura_mao', 'himezaki_rinami',
     'katuragi_ririya', 'kuramoto_tina', 'sion_sumika', 'sasazawa_hiro', 'zyuuou_sena',
     'hataya_misuzu', 'hanami_ume', 'tsubame_amaya'),
))


def filter_avatar(context, image, idol_name):
    """Locate the avatar only inside the opened idol filter, above its ALL button."""
    slug = IDOL_FILTERS.get(idol_name)
    if slug is None or not any(normalize_label(row.text).upper() == 'ALL'
                               for row in ocr(context, image, [453, 625, 100, 65], ['ALL'])):
        return None
    result = context.run_recognition('ProduceRecognitionPoint', image, pipeline_override={
        'ProduceRecognitionPoint': {'recognition': 'TemplateMatch',
            'roi': [260, 175, 415, 415], 'template': [f'produce/hif_idol_filter/{slug}.png'], 'threshold': .88},
    })
    rows = list(result.filtered_results or []) if result and result.hit else []
    return list(rows[0].box) if len(rows) == 1 else None


def avatar_selected(image, box):
    """The orange ring belongs to the matched avatar, outside its face."""
    x, y, w, h = box
    cx, cy = int(x+w/2), int(y+h/2)
    patch = image[cy-40:cy+40, cx-40:cx+40, :3].astype('int16')
    if patch.shape[:2] != (80, 80):
        return False
    b, g, r = (patch[:, :, i] for i in range(3))
    yy, xx = np.ogrid[-40:40, -40:40]
    ring = (xx*xx+yy*yy >= 28*28) & (xx*xx+yy*yy <= 39*39)
    return int(((r > 240) & (g > 120) & (g < 205) & (b < 115) & ring).sum()) >= 350


@AgentServer.custom_action('ProduceHIFFilterIdolAuto')
class ProduceHIFFilterIdolAuto(CustomAction):
    def __init__(self):
        super().__init__()
        self.filtered = None

    def run(self, context, argv):
        node = context.get_node_data('ProduceHIFChooseIdol') or {}
        params = action_params(node.get('recognition', {}).get('param', {}).get('custom_recognition_param'))
        idol = params.get('idol_name')
        key = (context.get_task_job().job_id, idol)
        if self.filtered == key:
            return True
        controller = context.tasker.controller
        image = controller.post_screencap().wait().get()
        if idol not in IDOL_FILTERS:
            return False
        # A stopped task may leave this popup open. Its ALL button and the
        # target face establish that state without reopening it.
        if filter_avatar(context, image, idol) is None:
            if read_hif_idol_selection(context, image) is None:
                return False
            controller.post_click(270, 747).wait()
        for _ in range(12):
            if context.tasker.stopping:
                return False
            time.sleep(.2)
            image = controller.post_screencap().wait().get()
            box = filter_avatar(context, image, idol)
            if box:
                x, y, w, h = box
                if avatar_selected(image, box):
                    controller.post_click(270, 747).wait()
                else:
                    controller.post_click(x + w // 2, y + h // 2).wait()
                break
        else:
            return False
        for _ in range(12):
            time.sleep(.2)
            image = controller.post_screencap().wait().get()
            if read_hif_idol_selection(context, image) is not None and filter_avatar(context, image, idol) is None:
                self.filtered = key
                return True
        return False
