"""Replay original overflow screenshots through Maa OCR and the actual collector.

No device is connected and no input is sent. Images must be original 720-wide
captures; this tool does not resize or crop them.
"""
import argparse
import dataclasses
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np
from PIL import Image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--top', type=Path, required=True)
    parser.add_argument('--bottom', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    from auto_gakumas_frames import MaaOCR
    from maa.pipeline import JOCR

    reader = MaaOCR(root / 'assets/resource/base')
    sys.path.insert(0, str(root / 'agent'))
    # Production decorators register an AgentServer and replace the native
    # Maa client globally. Offline replay imports the same implementations.
    with patch('maa.agent.agent_server.AgentServer.custom_action', lambda _: lambda cls: cls), \
            patch('maa.agent.agent_server.AgentServer.custom_recognition', lambda _: lambda cls: cls):
        from custom.drink_overflow import OverflowPicker, read_view, choose
        from custom.drink_policy import TARGET_NAMES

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
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: value for key, value in result.items() if key not in ('rows', 'planned_keep')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
