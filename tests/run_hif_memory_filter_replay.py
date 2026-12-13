"""Real Maa recognition and action-chain replay of HIF memory idol filtering."""
import sys
import json
import argparse
from pathlib import Path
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
    assert '5.13.' in Library.version()
    from maa.tasker import Tasker
    from maa.toolkit import Toolkit
    from maa.resource import Resource
    from maa.controller import CustomController
    from maa.custom_action import CustomAction
    args.output.parent.mkdir(parents=True, exist_ok=True)
    Toolkit.init_option(str(args.output.parent))
    frames = {name: np.ascontiguousarray(np.asarray(Image.open(args.fixtures / f'{name}.png').convert('RGB'))[:, :, ::-1])
              for name in ('selection', 'filter', 'filtered', 'confirmation', 'filter-selected')}
    stage = 'selection'
    clicks = []
    class Replay(CustomController):
        def connect(self): return True
        def request_uuid(self): return 'hif-memory-filter-replay'
        def get_features(self): return 0
        def screencap(self): return frames[stage].copy()
        def click(self, x, y):
            nonlocal stage
            clicks.append((x, y))
            if stage == 'selection':
                assert 245 <= x <= 295 and 730 <= y <= 770
                stage = 'filter'
            elif stage == 'filter':
                assert 280 <= x <= 340 and 415 <= y <= 475
                stage = 'filtered'
            elif stage == 'filter-selected':
                assert 245 <= x <= 295 and 730 <= y <= 770
                stage = 'filtered'
            else:
                raise AssertionError(('Unexpected click', stage, x, y))
            return True
    controller = Replay(); assert controller.post_connection().wait().succeeded
    resource = Resource(); resource.use_cpu()
    assert resource.post_bundle(str(ROOT / 'assets/resource/base')).wait().succeeded
    def register(kind):
        def named(name):
            def cls_register(cls):
                assert getattr(resource, 'register_custom_' + kind)(name, cls())
                return cls
            return cls_register
        return named
    sys.path.insert(0, str(ROOT / 'agent'))
    with patch('maa.agent.agent_server.AgentServer.custom_action', register('action')), \
         patch('maa.agent.agent_server.AgentServer.custom_recognition', register('recognition')):
        import custom
    from custom.produce.hif_idol import IDOL_FILTERS, ProduceHIFFilterIdolAuto, filter_avatar, avatar_selected
    records = []
    class Check(CustomAction):
        def run(self, context, argv):
            nonlocal stage
            for index, name in enumerate(IDOL_FILTERS):
                box = filter_avatar(context, frames['filter'], name)
                assert box, name
                x, y, w, h = box
                assert abs(x+w/2 - (308 + (index % 4)*107.5)) < 8
                assert abs(y+h/2 - (229 + (index // 4)*107.5)) < 8
                records.append({'idol': name, 'box': box})
                assert not avatar_selected(frames['filter'], box), name
            selected = filter_avatar(context, frames['filter-selected'], '篠澤広')
            assert selected and avatar_selected(frames['filter-selected'], selected)
            for name in ('selection', 'filtered', 'confirmation'):
                assert filter_avatar(context, frames[name], '篠澤広') is None, name
            action = ProduceHIFFilterIdolAuto()
            assert action.run(context, argv)
            assert action.run(context, argv)  # Carousel retry must not reopen the filter.
            assert len(clicks) == 2 and stage == 'filtered'
            stage = 'filter-selected'
            assert ProduceHIFFilterIdolAuto().run(context, argv)
            assert len(clicks) == 3 and stage == 'filtered'
            return True
    assert resource.register_custom_action('CheckHifFilter', Check())
    assert resource.override_pipeline({'ProduceHIFChooseIdol': {'custom_recognition_param': {
        'idol_name': '篠澤広', 'song_name': 'みちなるひろがる'}}})
    tasker = Tasker(); assert tasker.bind(resource, controller)
    result = tasker.post_task('CheckHifFilter', {'CheckHifFilter': {
        'recognition': 'DirectHit', 'action': 'Custom', 'custom_action': 'CheckHifFilter'}}).wait()
    assert result.succeeded
    # Exceptions crossing a ctypes callback do not reliably fail the native task.
    assert len(records) == 13 and stage == 'filtered' and len(clicks) == 3
    args.output.write_text(json.dumps({'passed': True, 'live_inputs': 0, 'simulated_clicks': clicks,
                                      'avatars': records}, ensure_ascii=False, indent=2), encoding='utf-8')
    print('HIF memory filter replay passed: 13 avatars, selected ring, 3 negative pages, 3 verified clicks')


if __name__ == '__main__':
    main()
