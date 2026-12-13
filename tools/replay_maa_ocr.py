"""Offline MaaFramework OCR for saved screenshots."""

import tempfile
from pathlib import Path

import numpy as np


class MaaOCR:
    def __init__(self, bundle):
        from maa.tasker import Tasker
        from maa.library import Library
        from maa.toolkit import Toolkit
        from maa.resource import Resource
        from maa.controller import CustomController

        if not Library.version().startswith('v5.13.') and not Library.version().startswith('5.13.'):
            raise RuntimeError('离线 OCR 必须使用 MaaFramework 5.13')
        Toolkit.init_option(str(Path(tempfile.gettempdir()) / 'MaaGakumasuEX-replay-ocr'))

        class Offline(CustomController):
            def connect(self): return True
            def request_uuid(self): return 'replay-frame-offline'
            def get_features(self): return 0
            def screencap(self): return np.zeros((1280, 720, 3), dtype=np.uint8)
            def click(self, *args): raise RuntimeError('OCR controller cannot send input')
            def swipe(self, *args): raise RuntimeError('OCR controller cannot send input')

        self.controller = Offline()
        if not self.controller.post_connection().wait().succeeded:
            raise RuntimeError('离线 OCR 控制器初始化失败')
        self.resource = Resource()
        self.resource.use_cpu()
        if not self.resource.post_bundle(str(bundle)).wait().succeeded:
            raise RuntimeError('OCR 资源装载失败')
        self.tasker = Tasker()
        if not self.tasker.bind(self.resource, self.controller):
            raise RuntimeError('OCR 资源绑定失败')

    def recognize_array(self, rgb, *, only_rec=False):
        from maa.pipeline import JOCR
        image = np.ascontiguousarray(rgb[:, :, :3][:, :, ::-1])
        details = self.tasker.post_recognition('OCR', JOCR(only_rec=only_rec), image).wait().get()
        reco = details.nodes[0].recognition
        lines = []
        for result in reco.all_results:
            x, y, w, h = result.box
            lines.append({'text': result.text, 'raw_text': result.text,
                          'bbox': [x, y, x+w, y+h], 'words': []})
        return {'text': '\n'.join(x['text'] for x in lines), 'lines': lines}
