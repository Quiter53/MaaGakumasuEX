"""Exercise HIF's actual recognition and pipeline on saved images, offline."""
import sys
import json
import hashlib
import argparse
import dataclasses
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, action='append', required=True)
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    from maa.library import Library
    Library.version()  # Select MaaFramework before AgentServer decorators import.
    from maa.tasker import Tasker
    from maa.toolkit import Toolkit
    from maa.pipeline import JTemplateMatch, JCustomRecognition
    from maa.resource import Resource
    from maa.controller import CustomController
    assert '5.13.' in Library.version()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    Toolkit.init_option(str(args.output.parent))
    frame = np.zeros((1280, 720, 3), np.uint8)
    clicks = []

    class Offline(CustomController):
        def connect(self): return True
        def request_uuid(self): return 'hif-idol-offline-replay'
        def get_features(self): return 0
        def screencap(self): return frame.copy()
        def click(self, x, y):
            clicks.append((x, y))
            return True
        def swipe(self, *_args): raise AssertionError('Unexpected swipe')

    controller = Offline()
    assert controller.post_connection().wait().succeeded
    resource = Resource()
    resource.use_cpu()
    assert resource.post_bundle(str(ROOT / 'assets/resource/base')).wait().succeeded
    assert resource.post_bundle(str(ROOT / 'assets/resource/DMM')).wait().succeeded

    def register(kind):
        def decorator(name):
            def cls_register(cls):
                assert getattr(resource, 'register_custom_' + kind)(name, cls())
                return cls
            return cls_register
        return decorator

    sys.path.insert(0, str(ROOT / 'agent'))
    with patch('maa.agent.agent_server.AgentServer.custom_action', register('action')), \
         patch('maa.agent.agent_server.AgentServer.custom_recognition', register('recognition')):
        import custom
    from custom.hif import configure_hif_start_routes
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    wanted = {'idol_name': '篠澤広', 'song_name': 'みちなるひろがる'}
    assert resource.override_pipeline({
        'ProduceEntryFlag': {'next': 'ProduceEntryHIF'},
        'ProduceChooseIdol': {'recognition': {'param': {'custom_recognition_param': wanted}}},
    })
    original = {name: resource.get_node_data(name) for name in ('ProduceChooseIdol', 'ProduceChooseIdolFlag')}
    assert configure_hif_start_routes(SimpleNamespace(get_node_data=resource.get_node_data, override_pipeline=resource.override_pipeline))
    assert original == {name: resource.get_node_data(name) for name in original}
    target = resource.get_node_data('ProduceHIFChooseIdol')['recognition']['param']
    assert target['custom_recognition_param'] == wanted

    def recognize(name, cls):
        node = resource.get_node_data(name)['recognition']
        params = {key: value for key, value in node['param'].items() if key in {field.name for field in dataclasses.fields(cls)}}
        return tasker.post_recognition(node['type'], cls(**params), frame).wait().get().nodes[0].recognition

    records = []
    for image in args.image:
        frame = np.ascontiguousarray(np.asarray(Image.open(image).convert('RGB'))[:, :, ::-1])
        old = recognize('ProduceChooseIdolFlag', JTemplateMatch)
        page = recognize('ProduceHIFChooseIdolFlag', JCustomRecognition)
        identity = recognize('ProduceHIFChooseIdol', JCustomRecognition)
        assert not old.hit and page.hit and identity.hit, image
        assert resource.override_pipeline({'ProduceHIFChooseIdol': {'recognition': {'param': {
            'custom_recognition_param': {'idol_name': '篠澤広', 'song_name': 'ガラクタロード'},
        }}}})
        assert not recognize('ProduceHIFChooseIdol', JCustomRecognition).hit
        assert resource.override_pipeline({'ProduceHIFChooseIdol': {'recognition': {'param': {'custom_recognition_param': wanted}}}})
        records.append({'file': str(image), 'sha256': hashlib.sha256(image.read_bytes()).hexdigest(),
                        'old_template_hit': bool(old.hit), 'old_best_score': max(row.score for row in old.all_results),
                        'hif_page_hit': bool(page.hit), 'target_hit': bool(identity.hit)})

    # Finish the static-page task immediately after the real target click, which
    # is recorded by Offline and never sent to Windows or an emulator.
    assert resource.override_pipeline({'ProduceHIFChooseIdol': {'next': [], 'post_wait_freezes': 0},
                                       'ProduceHIFChooseIdolFlag': {'action': 'DoNothing'}})
    assert tasker.post_task('ProduceHIFChooseIdolFlag').wait().succeeded
    assert len(clicks) == 1 and 256 <= clicks[0][0] <= 456 and 1060 <= clicks[0][1] <= 1124
    for relative in ('deck/owned-drawer-24.png', 'card_rules/stuck-game.png'):
        frame = np.ascontiguousarray(np.asarray(Image.open(args.fixtures / relative).convert('RGB'))[:, :, ::-1])
        assert not recognize('ProduceHIFChooseIdolFlag', JCustomRecognition).hit
        assert not recognize('ProduceHIFChooseIdol', JCustomRecognition).hit
        assert not recognize('ProduceHIFChooseNextIdol', JCustomRecognition).hit
        records.append({'file': relative, 'hif_page_hit': False, 'target_hit': False, 'carousel_hit': False})
    report = {'passed': True, 'live_inputs': 0, 'simulated_clicks': len(clicks), 'records': records}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
