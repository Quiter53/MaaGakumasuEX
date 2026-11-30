"""Replay an original drink reward frame through Maa and the product inventory reader."""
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
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    from auto_gakumas_frames import MaaOCR
    from maa import pipeline

    reader = MaaOCR(root / 'assets/resource/base')
    sys.path.insert(0, str(root / 'agent'))
    with patch('maa.agent.agent_server.AgentServer.custom_action', lambda _: lambda cls: cls), \
            patch('maa.agent.agent_server.AgentServer.custom_recognition', lambda _: lambda cls: cls):
        from custom.produce.rewards import ProduceChooseRewardAuto
    image = np.asarray(Image.open(args.image).convert('RGB'))[:, :, ::-1].copy()
    if image.shape[1] != 720 or image.shape[0] not in (1279, 1280):
        raise ValueError('Reward replay requires an original 720-wide game frame; no crop or resize is performed')

    class Context:
        tasker = NS(stopping=False, controller=NS())

        def run_recognition(self, name, pixels, pipeline_override=None):
            if pipeline_override:
                node = pipeline_override[name]
                kind = node['recognition']
                cls = getattr(pipeline, 'J' + kind)
                allowed = {field.name for field in dataclasses.fields(cls)}
                params = cls(**{key: value for key, value in node.items() if key in allowed})
            else:
                node = reader.resource.get_node_object(name).recognition
                kind, params = node.type, node.param
            result = reader.tasker.post_recognition(kind, params, pixels).wait().get()
            return result.nodes[0].recognition

    context = Context()
    if not ProduceChooseRewardAuto._is_drink_reward(context, image):
        raise RuntimeError('Input is not a drink reward page')
    state = ProduceChooseRewardAuto._scan_drink_state(context, image)
    result = {**state, 'occupied': sorted(state['occupied']), 'unknown_inventory': sorted(state['unknown_inventory']),
              'inputs_sent': 0}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'full': state['full'], 'occupied': result['occupied'], 'unknown_inventory': result['unknown_inventory'],
                      'reward': {i: row['name'] for i, row in state['reward'].items()},
                      'inventory': {i: row['name'] for i, row in state['all_inventory'].items()}, 'inputs_sent': 0},
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
