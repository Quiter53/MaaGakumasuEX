"""Real Maa replay of delayed enhancement animation through the battle loop."""
import sys
import json
import argparse
import dataclasses
from types import SimpleNamespace as NS
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from maa import pipeline
from auto_gakumas_frames import MaaOCR


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--selected', type=Path, help='Lab card_rules/stuck-game.png with a selected trouble card')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    reader = MaaOCR(ROOT / 'assets/resource/base')
    sys.path.insert(0, str(ROOT / 'agent'))
    recognitions = {}
    def register(name):
        def decorate(cls):
            recognitions[name] = cls()
            return cls
        return decorate
    with patch('maa.agent.agent_server.AgentServer.custom_action', lambda _: lambda cls: cls), \
         patch('maa.agent.agent_server.AgentServer.custom_recognition', register):
        from custom.produce.battle import ProduceCardsAuto
    load = lambda name: np.asarray(Image.open(args.fixtures / name).convert('RGB'))[:, :, ::-1].copy()
    animation = load('selection3-exam3-followup-animation.png')
    resting = load('selection3-exam3-after-followup.png')

    class Context:
        def __init__(self):
            self.frames = iter([resting, resting, animation, resting, resting, resting])
            self.captures = 0
            self.tasker = NS(stopping=False, controller=self)

        def post_screencap(self):
            frame = next(self.frames)
            self.captures += 1
            return NS(wait=lambda: NS(get=lambda: frame))

        def post_click(self, *args):
            raise AssertionError(f'Replay must not send input: {args}')

        def get_node_data(self, name):
            return reader.resource.get_node_data(name)

        def override_pipeline(self, value):
            return reader.resource.override_pipeline(value)

        def run_recognition(self, name, pixels, pipeline_override=None):
            base = reader.resource.get_node_object(name)
            base = base.recognition if base else None
            node = (pipeline_override or {}).get(name, {})
            kind = node.get('recognition', base.type if base else None)
            if kind == 'Custom':
                result = recognitions[base.param.custom_recognition].analyze(self, NS(
                    image=pixels, node_name=name, roi=[0, 0, 720, 1279],
                    custom_recognition_param=json.dumps(base.param.custom_recognition_param)))
                return NS(hit=result is not None)
            cls = getattr(pipeline, 'J' + kind)
            fields = {field.name for field in dataclasses.fields(cls)}
            values = dataclasses.asdict(base.param) if base and kind == base.type else {}
            values.update({key: value for key, value in node.items() if key in fields})
            return reader.tasker.post_recognition(kind, cls(**values), pixels).wait().get().nodes[0].recognition

    ctx = Context()
    assert not ctx.run_recognition('ProduceRecognitionSkipRound', animation).hit
    assert ctx.run_recognition('ProduceRecognitionSkipRound', resting).hit
    assert ProduceCardsAuto._cards_in_flight(ctx.run_recognition('ProduceRecognitionCards', animation).all_results)
    assert not ProduceCardsAuto._cards_in_flight(ctx.run_recognition('ProduceRecognitionCards', resting).all_results)
    action = ProduceCardsAuto()
    selected = []

    def choose(context, frame, candidates, detection):
        assert np.array_equal(frame, resting)
        selected.append(candidates)
        context.tasker.stopping = True
        return True

    with patch('custom.policy_experiment.current', return_value=None), \
         patch.object(action, '_rule_preset', return_value={'rules': []}), \
         patch.object(action, '_drink_step', return_value=False), \
         patch.object(action, '_play_candidate', side_effect=choose), \
         patch('custom.produce.battle.time.sleep'):
        assert action.run(ctx, NS(custom_action_param='{"post_play_delay":0}'))
    assert len(selected) == 1 and ctx.captures == 6
    report = {'passed': True, 'captures': ctx.captures, 'inputs_sent': 0}
    if args.selected:
        from custom.battle_drinks import CardNameReader
        from custom.hand_identity import hand_boxes

        frame = load(args.selected.resolve())
        ctx = Context()
        ctx.frames = iter([frame, frame.copy()])
        detail = ctx.run_recognition('ProduceRecognitionCards', frame)
        assert ctx.run_recognition('ProduceRecognitionSkipRound', frame).hit
        assert CardNameReader._panel_title_roi(frame) is not None
        boxes = hand_boxes(detail.all_results)
        badges = [b for b in boxes if CardNameReader._selected_badge(frame, b)]
        print('Selected frame', boxes, 'badges', badges, 'raw flight', action._cards_in_flight(detail.all_results))
        assert not action._cards_in_flight(detail.all_results, frame)
        with patch.object(action, '_rule_preset', return_value={'rules': []}), \
             patch('custom.produce.battle.time.sleep'):
            assert action._wait_until_playable(ctx, require_hand_stable=True)
        assert ctx.captures == 2
        report['selection_captures'] = ctx.captures
        assert len(badges) == 1
        ctx = Context()
        ctx.frames = iter([frame, animation])
        with patch('custom.produce.battle.time.sleep'):
            assert action._confirm_card_submission(ctx, frame, badges[0])
        assert ctx.captures == 2
        report['submission_captures'] = ctx.captures
    args.output.write_text(json.dumps(report), encoding='utf-8')
    print('Delayed follow-up animation rejected by actual battle loop; stable hand accepted; inputs=0')


if __name__ == '__main__':
    main()
