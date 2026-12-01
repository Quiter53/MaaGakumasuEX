"""Capture current HIF inventory through MaaFramework; never play a card."""
import sys
import json
import argparse
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--profile-only', action='store_true')
    parser.add_argument('--battle-only', action='store_true')
    parser.add_argument('--prior-inventory', type=Path)
    args = parser.parse_args()
    from maa.library import Library
    assert '5.13.' in Library.version()
    from maa.define import MaaWin32InputMethodEnum as Input
    from maa.define import MaaWin32ScreencapMethodEnum as Cap
    from maa.tasker import Tasker
    from maa.toolkit import Toolkit
    from maa.resource import Resource
    from maa.controller import Win32Controller
    from maa.custom_action import CustomAction
    sys.path.insert(0, str(ROOT / 'agent'))
    Toolkit.init_option(str(args.output))
    windows = [w for w in Toolkit.find_desktop_windows() if w.window_name == 'gakumas']
    assert len(windows) == 1
    controller = Win32Controller(windows[0].hwnd, Cap.PrintWindow, Input.SendMessageWithCursorPos, Input.SendMessageWithCursorPos)
    assert controller.post_connection().wait().succeeded
    resource = Resource(); resource.use_cpu()
    assert resource.post_bundle(str(ROOT / 'assets/resource/base')).wait().succeeded
    def register(kind):
        def named(name):
            def decorator(cls):
                assert getattr(resource, 'register_custom_' + kind)(name, cls()), name
                return cls
            return decorator
        return named
    with patch('maa.agent.agent_server.AgentServer.custom_action', register('action')), \
         patch('maa.agent.agent_server.AgentServer.custom_recognition', register('recognition')):
        from custom.owned_deck import drawer_present
        from custom.policy_battle import PolicyBattleReader
        from custom.policy_profile import PolicyProfileReader
        from custom.policy_inventory import PolicyInventoryReader
    report = {}
    class Capture(CustomAction):
        def run(self, context, argv):
            if args.profile_only or args.battle_only:
                try:
                    reader = PolicyBattleReader if args.battle_only else PolicyProfileReader
                    report.update(reader(context, args.output).read(), complete=True)
                except (InterruptedError, ValueError, RuntimeError) as error:
                    report.update(complete=False, error=str(error))
                return report.get('complete', False)
            import numpy as np
            original = context.tasker.controller.post_screencap().wait().get()
            from custom.shop import ocr
            battle = bool(ocr(context, original, [0, 0, 160, 45], ['残りターン']))
            # Compare inert corners rather than a broad match on the page title.
            def source_same(frame):
                if battle:
                    hit = context.run_recognition('ProduceRecognitionSkipRound', frame)
                    return bool(hit and hit.hit and not drawer_present(context, frame))
                return not drawer_present(context, frame) and frame.shape == original.shape and np.abs(
                    frame[20:170, 20:200].astype(float)-original[20:170, 20:200].astype(float)).mean() < 8
            prior = json.loads(args.prior_inventory.read_text('utf-8'))['cards'] if args.prior_inventory else ()
            reader = PolicyInventoryReader(context, args.output, prior_cards=prior)
            result = reader.inspect(set(), source_same)
            report.update(complete=result.counts is not None and result.restored, restored=result.restored,
                          cards=reader.deck, observed_details=reader.details, items=reader.items)
            return report['complete']
    assert resource.register_custom_action('CapturePolicyInventory', Capture())
    tasker = Tasker(); assert tasker.bind(resource, controller)
    tasker.post_task('CapturePolicyInventory', {'CapturePolicyInventory': {
        'recognition':'DirectHit', 'action':'Custom', 'custom_action':'CapturePolicyInventory'}}).wait()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output/'inventory.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'complete':report.get('complete'), 'cards':len(report.get('cards', []))}))
    if not report.get('complete'): raise SystemExit(1)


if __name__ == '__main__': main()
