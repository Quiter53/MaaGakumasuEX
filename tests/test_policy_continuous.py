"""Continuous strategy receipts and explicit task selection; no game input."""
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

from custom import policy_experiment as policy
from custom.produce.battle import ProduceCardsAuto


class Worker:
    def __init__(self):
        self.requests = []

    def request(self, op, payload, stopped):
        self.requests.append((op, payload))
        return {"ok": True, "result": {"index": 0, "decision_id": f"d{len(self.requests)}"}}

    def close(self):
        pass


def setup(tmp_path):
    worker = Worker()
    session = policy.ExperimentSession({"mode": "apply", "continuous": True, "strict": True}, tmp_path, worker)
    ctx = NS(tasker=NS(stopping=False, post_stop=Mock()))
    cards = [{"name": "アイドル魂", "rule_name": "アイドル魂", "box": [30, 850, 150, 200]}]
    return session, worker, ctx, cards, np.zeros((1280, 720, 3), np.uint8)


def test_every_confirmed_card_gets_a_new_decision_and_reentry_keeps_history(tmp_path):
    session, worker, ctx, cards, frame = setup(tmp_path)
    for _ in range(3):
        session.begin_battle(ctx)
        assert session.choose(ctx, frame, cards, cards[0], kind="battle") is cards[0]
        session.submitted(ctx, cards[0]["name"], cards[0]["box"])
    assert [op for op, _ in worker.requests] == ["frame_battle", "submitted"] * 3
    assert all(payload["confirmed"] for op, payload in worker.requests if op == "submitted")
    ctx.tasker.post_stop.assert_not_called()


def test_cancelled_selection_is_not_applied_to_hidden_history(tmp_path):
    session, worker, ctx, cards, frame = setup(tmp_path)
    session.choose(ctx, frame, cards, cards[0], kind="battle")
    session.choose(ctx, frame, cards, cards[0], kind="battle")
    assert [op for op, _ in worker.requests] == ["frame_battle", "submitted", "frame_battle"]
    assert worker.requests[1][1]["confirmed"] is False


def test_verified_missing_title_reaches_execution_and_receipt(tmp_path):
    session, worker, ctx, cards, frame = setup(tmp_path)
    cards[0].update(name='', rule_name='')
    worker.request = Mock(return_value={'ok': True, 'result': {
        'index': 0, 'decision_id': 'verified-slot', 'mapping': [
            {'index': 0, 'name': 'ファンサの基本', 'box': cards[0]['box']}],
    }})
    assert session.choose(ctx, frame, cards, cards[0], kind='battle') is cards[0]
    assert cards[0]['rule_name'] == 'ファンサの基本'
    session.submitted(ctx, cards[0]['rule_name'], cards[0]['box'])
    assert worker.request.call_args.args[1]['confirmed'] is True
    ctx.tasker.post_stop.assert_not_called()


def test_confirmed_drink_cancels_pending_card_then_advances_drink(tmp_path):
    session, worker, ctx, cards, frame = setup(tmp_path)
    session.choose(ctx, frame, cards, cards[0], kind="battle")
    session.action_receipt(ctx, "drink", name="ブーストエキス")
    assert [op for op, _ in worker.requests] == ["frame_battle", "submitted", "action_receipt"]
    assert worker.requests[1][1]["confirmed"] is False
    assert worker.requests[2][1] == {"kind": "drink", "name": "ブーストエキス", "confirmed": True}


def test_rejected_state_stops_without_returning_an_ex_card(tmp_path):
    session, worker, ctx, cards, frame = setup(tmp_path)
    worker.request = Mock(return_value={"ok": False, "error": {"message": "missing stage multipliers"}})
    assert session.choose(ctx, frame, cards, cards[0], kind="battle") is None
    assert session.failed
    ctx.tasker.post_stop.assert_called_once_with()
    session.choose(ctx, frame, cards, cards[0], kind="battle")
    worker.request.assert_called_once()


def test_mismatched_card_receipt_stops_instead_of_continuing_a_fictional_state(tmp_path):
    session, worker, ctx, cards, frame = setup(tmp_path)
    session.choose(ctx, frame, cards, cards[0], kind="battle")
    session.submitted(ctx, "別のカード", cards[0]["box"])
    assert worker.requests[-1][1]["confirmed"] is False
    ctx.tasker.post_stop.assert_called_once_with()


def test_ex_selection_ignores_an_existing_experimental_config(tmp_path):
    path = tmp_path / 'policy.json'
    path.write_text('{"mode":"apply"}', encoding='utf-8')
    with patch.object(policy, '_session', None):
        assert policy.configure(NS(), path, {'policy_engine': 'ex'}) is True
        assert policy.current() is None


def test_explicit_strategy_requires_configuration_before_preparation(tmp_path):
    with patch.object(policy, '_session', None):
        assert policy.configure(NS(), tmp_path / 'missing.json', {'policy_engine': 'auto_gakumas'}) is False
        assert policy.current() is None


def test_qualifier_selection_enables_strict_continuous_mode(tmp_path):
    file = tmp_path / 'installed'
    file.write_text('', encoding='utf-8')
    config = {key: str(file) for key in ('python', 'worker', 'source_dir', 'loadout_path')}
    config['mode'] = 'off'
    path = tmp_path / 'policy.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    nodes = {'ProduceEntryFlag': {'next': 'ProduceEntry'}, 'ProduceChooseScenario': {
        'recognition': {'param': {'template': ['produce/produce_mainpage_hif.png']}}}}
    ctx = NS(get_node_data=lambda name: nodes.get(name, {}))
    with patch.object(policy, '_session', None):
        assert policy.configure(ctx, path, '{"policy_engine":"auto_gakumas"}') is True
        assert policy.current().strict and policy.current().continuous and policy.current().controls_cards


def test_external_policy_does_not_apply_ex_timing_rules():
    action = ProduceCardsAuto()
    action._auto_policy = True
    with patch.object(action, '_rule_preset', side_effect=AssertionError('EX rule should not gate external strategy')):
        assert action._held_until_late('アイドル魂', 9) is False
        assert action._strict_rule_identity() is True
