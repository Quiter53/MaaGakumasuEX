"""Replay original overflow screenshots through Maa OCR and the actual collector.

No device is connected and no input is sent. Top/bottom are original captures;
the optional user window screenshot has its crop and resize recorded explicitly.
"""
import sys
import json
import argparse
import dataclasses
from types import SimpleNamespace as NS
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--top', type=Path, required=True)
    parser.add_argument('--bottom', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--feedback', type=Path, help='Window screenshot regression, cropped/resized explicitly below')
    parser.add_argument('--non-target', type=Path, help='Original non-overflow frame for exit and rejection checks')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    from maa.pipeline import JOCR
    from auto_gakumas_frames import MaaOCR

    reader = MaaOCR(root / 'assets/resource/base')
    sys.path.insert(0, str(root / 'agent'))
    # Production decorators register an AgentServer and replace the native
    # Maa client globally. Offline replay imports the same implementations.
    with patch('maa.agent.agent_server.AgentServer.custom_action', lambda _: lambda cls: cls), \
            patch('maa.agent.agent_server.AgentServer.custom_recognition', lambda _: lambda cls: cls):
        from custom.drink_policy import TARGET_NAMES
        from custom.drink_overflow import RetryOverflow, OverflowPicker, choose, read_view

    images = [np.asarray(Image.open(path).convert('RGB'))[:, :, ::-1].copy() for path in (args.top, args.bottom)]

    class Context:
        tasker = NS(stopping=False, controller=NS())

        def run_recognition(self, name, image, pipeline_override=None):
            if pipeline_override:
                node = pipeline_override[name]
                allowed = {field.name for field in dataclasses.fields(JOCR)}
                kind, params = 'OCR', JOCR(**{key: value for key, value in node.items() if key in allowed})
            else:
                node = reader.resource.get_node_object(name).recognition
                kind, params = node.type, node.param
            result = reader.tasker.post_recognition(kind, params, image).wait().get()
            return result.nodes[0].recognition

    class ReplayPicker(OverflowPicker):
        def top(self):
            self.index = 0
            return images[0], read_view(images[0])

        def scroll(self, down):
            if not down or self.index != 0:
                raise RuntimeError('Replay has no further scroll frame')
            self.index = 1
            return images[1], read_view(images[1])

    context = Context()
    feedback = None
    confirm_frames = list(images)
    if args.feedback:
        original = Image.open(args.feedback).convert('RGB')
        assert original.size == (570, 1017), original.size
        rgb = original.crop((8, 35, 558, 1013)).resize((720, 1280))
        frame = np.asarray(rgb)[:, :, ::-1].copy()
        assert context.run_recognition('ProduceKeepDrinkFlag', frame).hit
        view = read_view(frame)
        assert [row.id for row in view.rows] == ['462413', '767772', '767772']
        assert [row.selected for row in view.rows] == [False, True, True]
        assert view.at_top and not view.at_bottom and view.scroll_geometry
        confirm_frames.append(frame)
        feedback = {'source': str(args.feedback), 'crop': [8, 35, 558, 1013], 'resize': [720, 1280],
                    'native_frame': False, 'view': dataclasses.asdict(view)}
    for frame in images:
        if not context.run_recognition('ProduceKeepDrinkFlag', frame).hit:
            raise RuntimeError('Input is not an overflow selection page')
    picker = ReplayPicker(context)
    rows, final, view = picker.collect(require_initial=True)
    selected = choose(rows, set(TARGET_NAMES), picker.capacity)
    result = {
        'capacity': picker.capacity, 'total': len(rows), 'selected': sum(row.selected for row in rows),
        'remaining': picker.remaining(final), 'new': sum(row.source == 'new' for row in rows),
        'owned': sum(row.source == 'owned' for row in rows), 'offset': view.offset,
        'bottom_confirmed': view.at_bottom, 'rows': [dataclasses.asdict(row) for row in rows],
        'planned_keep': [dataclasses.asdict(row) for row in selected], 'inputs_sent': 0,
        'feedback': feedback,
    }
    if args.non_target:
        negative = np.asarray(Image.open(args.non_target).convert('RGB'))[:, :, ::-1].copy()
        assert not context.run_recognition('ProduceKeepDrinkFlag', negative).hit
        checks = []
        for frame in confirm_frames:
            clicks = []
            state = {'frame': frame}
            def click(x, y):
                clicks.append([x, y])
                state['frame'] = negative
                return NS(wait=lambda: None)
            context.tasker = NS(stopping=False, controller=NS(
                post_click=click,
                post_screencap=lambda: NS(wait=lambda: NS(get=lambda: state['frame']))))
            fallback = OverflowPicker(context)
            # Exercise real Maa counter/button recognition and production
            # recovery. Only the input/next-frame transport is simulated.
            with patch('custom.drink_overflow.time.sleep'):
                assert fallback.keep_current()
            assert len(clicks) == 1
            checks.append({'simulated_clicks': clicks, 'remaining': fallback.remaining(frame)})
        clicks = []
        context.tasker = NS(stopping=False, controller=NS(post_click=lambda *xy: clicks.append(xy)))
        try:
            OverflowPicker(context).confirm(negative)
        except RetryOverflow:
            pass
        else:
            raise AssertionError('Non-target frame permitted confirmation')
        assert not clicks
        result['confirmation_replay'] = checks
        result['negative_rejected'] = str(args.non_target)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key not in ('rows', 'planned_keep')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
