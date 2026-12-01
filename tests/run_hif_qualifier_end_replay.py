"""Replay the saved qualifier -> home confirmation -> one-round completion."""
import argparse
import json
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    from maa.library import Library
    Library.version()
    from maa.controller import CustomController
    from maa.custom_action import CustomAction
    from maa.resource import Resource
    from maa.tasker import Tasker
    from maa.toolkit import Toolkit
    Toolkit.init_option(str(args.output.parent))
    frames = [np.asarray(Image.open(args.fixtures / name).convert('RGB'))[:, :, ::-1].copy()
              for name in ('qualifier-saved-main-entry.png', 'qualifier-home-confirm.png')]
    clicks = []
    class Offline(CustomController):
        def connect(self): return True
        def request_uuid(self): return 'qualifier-end-replay'
        def get_features(self): return 0
        def screencap(self): return frames[min(len(clicks), 1)].copy()
        def click(self, x, y):
            if not clicks:
                assert 35 <= x <= 135 and 1170 <= y <= 1265
            else:
                assert len(clicks) == 1 and 496 <= x <= 548 and 1142 <= y <= 1177
            clicks.append([x, y])
            return True
    controller = Offline()
    assert controller.post_connection().wait().succeeded
    resource = Resource()
    resource.use_cpu()
    assert resource.post_bundle(str(ROOT / 'assets/resource/base')).wait().succeeded
    def register(kind):
        def named(name):
            def decorate(cls):
                assert getattr(resource, 'register_custom_' + kind)(name, cls())
                return cls
            return decorate
        return named
    sys.path.insert(0, str(ROOT / 'agent'))
    with patch('maa.agent.agent_server.AgentServer.custom_action', register('action')), \
         patch('maa.agent.agent_server.AgentServer.custom_recognition', register('recognition')):
        import custom
    home_count = []
    class Home(CustomAction):
        def run(self, context, argv):
            assert len(clicks) == 2
            home_count.append(1)
            return True
    assert resource.register_custom_action('ReplayHome', Home())
    # Only stub the final home screen/account page; preserve the real saved
    # memory/dialog recognition, two clicks, and home -> loop -> complete links.
    assert resource.override_pipeline({
        'ProduceChooseDifficulty': {'recognition': {'type': 'OCR', 'param': {'expected': ['選抜']}}},
        'ProduceChooseScenario': {'recognition': {'type': 'TemplateMatch', 'param': {'template': ['produce/produce_mainpage_hif.png']}}},
        'ProduceEntryFlag': {'next': ['ProduceEntry']},
        'ProduceLoop': {'max_hit': 1, 'next': ['ProduceHIFSelectionComplete']},
        'ProduceBackHome': {'recognition': {'type': 'DirectHit'}, 'action': {'type': 'Custom', 'param': {'custom_action': 'ReplayHome'}}},
    })
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    assert tasker.post_task('ProduceLoop').wait().succeeded
    assert len(clicks) == 2 and len(home_count) == 1
    args.output.write_text(json.dumps({'passed': True, 'simulated_clicks': clicks, 'completed_rounds': 1, 'inputs_sent': 0}), encoding='utf-8')
    print('Qualifier saved-memory/dialog/count pipeline passed; inputs=0')


if __name__ == '__main__':
    main()
