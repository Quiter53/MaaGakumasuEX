"""HIF experiment transport and runtime gates; no game input."""

import sys
import json
from types import SimpleNamespace as NS
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import pytest
from custom import policy_experiment as policy
from custom.produce.battle import ProduceCardsAuto
from custom.produce.rewards import ProduceChooseRewardAuto


class Worker:
    def __init__(self, reply=None):
        self.reply = reply or {"ok": True, "result": {"index": 1, "decision_id": "d1"}}
        self.requests = []
        self.closed = False

    def request(self, op, payload, stopped):
        self.requests.append((op, payload))
        if stopped():
            raise InterruptedError("stopped")
        if op.startswith("frame_"):
            assert Path(payload["frame_path"]).exists()
        return self.reply

    def close(self):
        self.closed = True


def context():
    return NS(tasker=NS(stopping=False))


def test_standings_clear_round_before_the_next_battle_without_a_reward(tmp_path):
    worker = Worker()
    session = policy.ExperimentSession({'mode': 'apply', 'continuous': True, 'automatic_state': True}, tmp_path, worker)
    session.battle_prepared = True
    session.last_battle = {'decision_id': 'old'}
    assert session.finish_round(context())
    assert worker.requests == [('reset_battle', {})]
    assert not session.battle_prepared and session.last_battle is None and session.inventory_dirty
    session.prepare_inventory = Mock(return_value=True)
    with patch('custom.policy_battle.PolicyBattleReader') as reader:
        reader.return_value.read.return_value = {'complete': True}
        ctx = context()
        ctx.tasker.controller = Mock()
        ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = np.zeros((1280, 720, 3), np.uint8)
        session.begin_battle(ctx)
    session.prepare_inventory.assert_called_once_with(ctx, battle=True)
    assert [op for op, _ in worker.requests] == ['reset_battle', 'battle_setup', 'frame_observe']


def candidates():
    return [dict(name="high-rarity", rule_name="high-rarity", box=[30, 850, 150, 200]),
            dict(name="synergy", rule_name="synergy", box=[200, 850, 150, 200])]


@pytest.mark.parametrize('dirty', [False, True])
def test_reward_resume_requires_current_profile_before_any_inventory_or_card_input(tmp_path, dirty):
    session = policy.ExperimentSession({'mode': 'apply', 'continuous': True, 'automatic_state': True}, tmp_path, Worker())
    session.inventory_dirty = dirty
    ctx = context()
    ctx.tasker.post_stop = Mock()
    items = candidates()
    with patch('custom.policy_inventory.PolicyInventoryReader') as reader, patch('custom.policy_reward.selected_detail') as detail:
        result = session.choose(ctx, np.zeros((1280, 720, 3), np.uint8), items, items[0], kind='reward')
    assert result is None and session.failed
    reader.assert_not_called()
    detail.assert_not_called()
    assert session.worker.requests == []
    ctx.tasker.post_stop.assert_called_once()


@pytest.mark.parametrize('code', ['transient_battle_frame', 'incomplete_hud'])
def test_incomplete_observation_reobserves_without_playing_or_stopping(tmp_path, code):
    worker = Worker({'ok': False, 'error': {'code': code, 'message': 'wait'}})
    session = policy.ExperimentSession({'mode': 'apply', 'continuous': True, 'strict': True}, tmp_path, worker)
    items, ctx = candidates(), context()
    assert session.choose(ctx, np.zeros((1280, 720, 3), np.uint8), items, items[0], kind='battle') is None
    assert session.waiting_for_observation and not session.failed
    action = ProduceCardsAuto()
    action._auto_policy = True
    action._choose_card = Mock(return_value=None)
    action._play_a_card = Mock(side_effect=AssertionError('toast must not click'))
    with patch.object(policy, 'current', return_value=session), patch('custom.produce.battle.time.sleep'):
        assert action._play_candidate(ctx, None, items)
    worker.reply = {'ok': True, 'result': {'index': 1, 'decision_id': 'ready'}}
    assert session.choose(ctx, np.zeros((1280, 720, 3), np.uint8), items, items[0], kind='battle') is items[1]
    assert not session.waiting_for_observation and session.observation_wait_started is None


@pytest.mark.parametrize('code', ['transient_battle_frame', 'incomplete_hud'])
def test_persistent_incomplete_observation_has_a_deadline(tmp_path, code):
    session = policy.ExperimentSession({'mode': 'apply'}, tmp_path, Worker())
    ctx = context(); ctx.tasker.post_stop = Mock()
    reply = {'ok': False, 'error': {'code': code}}
    with patch.object(policy.time, 'monotonic', side_effect=[0, 16]):
        assert session.transient_observation(ctx, reply)
        assert session.transient_observation(ctx, reply)
    assert session.failed and not session.waiting_for_observation
    ctx.tasker.post_stop.assert_called_once()


@pytest.mark.parametrize("mode,applied", [("observe", False), ("apply", True)])
def test_mode_and_actual_frame_transport(tmp_path, mode, applied):
    worker = Worker()
    session = policy.ExperimentSession({"mode": mode}, tmp_path, worker)
    items = candidates()
    selected = session.choose(context(), np.zeros((1280, 720, 3), np.uint8), items, items[0], kind="battle", remaining=3)
    assert selected is (items[1] if applied else None)
    assert worker.requests[0][0] == "frame_battle"
    assert worker.requests[0][1]["remaining"] == 3
    assert not list(tmp_path.glob("frame-*.png"))
    record = json.loads((tmp_path / "decisions.jsonl").read_text("utf-8"))
    assert record["applied"] is applied
    assert record["ex_index"] == 0


@pytest.mark.parametrize("index", [-1, 2, True, "1", None])
def test_unmapped_worker_result_never_becomes_a_click(tmp_path, index):
    session = policy.ExperimentSession({"mode": "apply"}, tmp_path, Worker({"ok": True, "result": {"index": index}}))
    items = candidates()
    assert session.choose(context(), np.zeros((1280, 720, 3), np.uint8), items, items[0], kind="battle") is None


@pytest.mark.parametrize("name", [None, "", "未知"])
def test_unknown_identity_is_not_authorized(tmp_path, name):
    items = candidates()
    items[1].update(name=name, rule_name=name)
    session = policy.ExperimentSession({"mode": "apply"}, tmp_path, Worker())
    assert session.choose(context(), np.zeros((1280, 720, 3), np.uint8), items, items[0], kind="battle") is None


def test_worker_rejection_is_recorded_without_claiming_application(tmp_path):
    worker = Worker({"ok": False, "error": {"message": "missing score and buffs"}})
    session = policy.ExperimentSession({"mode": "apply"}, tmp_path, worker)
    items = candidates()
    assert session.choose(context(), np.zeros((1280, 720, 3), np.uint8), items, items[0], kind="battle") is None
    record = json.loads((tmp_path / "decisions.jsonl").read_text("utf-8"))
    assert record["reply"]["error"]["message"] == "missing score and buffs"
    assert not record["applied"]


@pytest.mark.parametrize("actual,confirmed", [(0, False), (1, True)])
def test_only_actual_matching_submission_advances_worker(tmp_path, actual, confirmed):
    worker = Worker()
    session = policy.ExperimentSession({"mode": "observe"}, tmp_path, worker)
    items = candidates()
    ctx = context()
    session.choose(ctx, np.zeros((1280, 720, 3), np.uint8), items, items[0], kind="battle")
    assert len(worker.requests) == 1  # choosing does not submit
    session.submitted(ctx, items[actual]["name"], items[actual]["box"])
    assert worker.requests[-1] == ("submitted", {"decision_id": "d1", "index": 1, "confirmed": confirmed})
    session.submitted(ctx, items[actual]["name"], items[actual]["box"])
    assert len(worker.requests) == 2  # no duplicate acknowledgement


def test_new_battle_discards_pending_decision(tmp_path):
    worker = Worker()
    session = policy.ExperimentSession({"mode": "apply"}, tmp_path, worker)
    session.last_battle = {"decision_id": "old", "index": 1}
    session.begin_battle(context())
    assert session.last_battle is None
    assert worker.requests == [("submitted", {"decision_id": "old", "index": 1, "confirmed": False}), ("reset_battle", {})]


def test_unsubmitted_suggestion_is_cancelled_before_next_frame(tmp_path):
    worker = Worker()
    session = policy.ExperimentSession({"mode": "apply"}, tmp_path, worker)
    items = candidates()
    ctx = context()
    frame = np.zeros((1280, 720, 3), np.uint8)
    session.choose(ctx, frame, items, items[0], kind="battle")
    session.choose(ctx, frame, items, items[0], kind="battle")
    assert [op for op, _ in worker.requests] == ["frame_battle", "submitted"]
    assert worker.requests[1][1]["confirmed"] is False
    assert session.battle_invalid_reason is not None


@pytest.mark.parametrize("mode,actual", [("observe", 0), ("observe", 1), ("apply", 1)])
def test_battle_has_one_accepted_decision_and_no_stale_continuation(tmp_path, mode, actual):
    worker = Worker()
    session = policy.ExperimentSession({"mode": mode}, tmp_path, worker)
    items, frame, ctx = candidates(), np.zeros((1280, 720, 3), np.uint8), context()
    session.choose(ctx, frame, items, items[0], kind="battle")
    session.submitted(ctx, items[actual]["name"], items[actual]["box"])
    session.begin_battle(ctx)  # recovery can enter the same battle again
    assert session.choose(ctx, frame, items, items[0], kind="battle") is None
    assert sum(op == "frame_battle" for op, _ in worker.requests) == 1
    assert session.battle_invalid_reason


def test_untracked_ex_card_before_any_decision_blocks_experiment(tmp_path):
    worker = Worker()
    session = policy.ExperimentSession({"mode": "apply"}, tmp_path, worker)
    items = candidates()
    session.submitted(context(), items[0]["name"], items[0]["box"])
    assert session.choose(context(), np.zeros((1280, 720, 3), np.uint8), items, items[0], kind="battle") is None
    assert worker.requests == []


def test_actual_reward_transition_reopens_next_battle(tmp_path):
    worker = Worker()
    session = policy.ExperimentSession({"mode": "observe"}, tmp_path, worker)
    items, frame, ctx = candidates(), np.zeros((1280, 720, 3), np.uint8), context()
    session.invalidate_battle(ctx, "untracked action")
    session.choose(ctx, frame, items, items[0], kind="reward")
    session.begin_battle(ctx)
    session.choose(ctx, frame, items, items[0], kind="battle")
    assert [op for op, _ in worker.requests] == ["frame_reward", "reset_battle", "frame_battle"]


@pytest.mark.parametrize("consumed", [True, False])
def test_ex_drink_submission_invalidates_hidden_state_even_if_consumption_unconfirmed(tmp_path, consumed):
    from custom.drink_policy import CATALOG
    from custom.battle_drinks import BattleDrinkSession, signature

    experiment = policy.ExperimentSession({"mode": "apply"}, tmp_path, Worker())
    drink = BattleDrinkSession()
    frame = np.zeros((1280, 720, 3), np.uint8)
    frame[1100:1165, 400:580] = [20, 140, 255]
    drink.inventory[0] = (signature(frame, drink.SLOT_ROIS[0]), "429282")
    ctx = Mock()
    ctx.tasker.stopping = False
    ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = frame
    ctx.run_recognition.return_value = NS(hit=True, best_result=NS(box=[400, 1100, 180, 65]))
    with patch.object(policy, "_session", experiment), patch.object(drink, "occupied", side_effect=[[0], [] if consumed else [0]]), \
            patch.object(drink, "close_detail", return_value=True), patch("custom.battle_drinks.time.sleep"), \
            patch("custom.battle_drinks.owned_detail_title", return_value=CATALOG["429282"]["jp"]):
        assert drink.prepare(ctx, frame, Mock(return_value=True))
    assert experiment.battle_invalid_reason is not None
    assert ctx.tasker.controller.post_click.call_count == 2


def test_drink_inspection_does_not_claim_consumption_or_invalidate(tmp_path):
    from custom.battle_drinks import BattleDrinkSession

    experiment = policy.ExperimentSession({"mode": "apply"}, tmp_path, Worker())
    drink = BattleDrinkSession()
    ctx, frame = context(), np.zeros((1280, 720, 3), np.uint8)
    with patch.object(policy, "_session", experiment), patch.object(drink, "occupied", return_value=[0]), \
            patch.object(drink, "identify", return_value=None), patch("custom.drink_visual.match", return_value=None):
        assert drink.prepare(ctx, frame, Mock(return_value=True))
    assert experiment.battle_invalid_reason is None


def test_battle_decision_requires_execution_receipt(tmp_path):
    session = policy.ExperimentSession({"mode": "apply"}, tmp_path, Worker({"ok": True, "result": {"index": 1}}))
    items = candidates()
    assert session.choose(context(), np.zeros((1280, 720, 3), np.uint8), items, items[0], kind="battle") is None
    assert session.last_battle is None


def test_session_does_not_leak_to_another_maa_task(tmp_path):
    session = policy.ExperimentSession({"mode": "apply"}, tmp_path, Worker(), task_id=17)
    with patch.object(policy, "_session", session):
        assert policy.current(NS(get_task_job=lambda: NS(job_id=17))) is session
        assert policy.current(NS(get_task_job=lambda: NS(job_id=18))) is None
        assert policy.current() is None


def test_transport_uses_external_cache_and_correlated_json(tmp_path):
    script = tmp_path / "worker.py"
    script.write_text(
        "import sys,json\n"
        "for line in sys.stdin:\n"
        " r=json.loads(line);print(json.dumps({'id':r['id'],'ok':True,'result':{'args':sys.argv[1:]}}),flush=True)\n",
        encoding="utf-8",
    )
    transport = policy.PolicyWorker({"python": sys.executable, "worker": str(script), "source_dir": str(tmp_path),
                                     "loadout_path": str(tmp_path / "loadout.json")}, tmp_path / "logs")
    try:
        result = transport.request("reset_battle", {}, lambda: False)
        args = result["result"]["args"]
        cache = Path(args[args.index("--cache-dir") + 1])
        assert cache == policy.DEFAULT_CACHE
        assert not cache.is_relative_to(policy.ROOT)
        assert result["id"] == 1
    finally:
        transport.close()


def test_stopping_does_not_start_worker_or_capture(tmp_path):
    worker = Worker()
    session = policy.ExperimentSession({"mode": "apply"}, tmp_path, worker)
    ctx = context()
    ctx.tasker.stopping = True
    assert session.choose(ctx, None, candidates(), None, kind="battle") is None
    assert worker.requests == []


def test_timeout_disables_worker_for_task_without_repeated_training(tmp_path):
    worker = Worker()
    worker.request = Mock(side_effect=TimeoutError("training budget exceeded"))
    session = policy.ExperimentSession({"mode": "apply"}, tmp_path, worker)
    items = candidates()
    for _ in range(2):
        assert session.choose(context(), np.zeros((1280, 720, 3), np.uint8), items, items[0], kind="battle") is None
    assert worker.request.call_count == 1
    assert worker.closed and session.failed


def test_off_and_non_hif_never_enable_worker(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"mode":"off"}', encoding="utf-8")
    with patch.object(policy, "_session", None):
        policy.configure(NS(get_node_data=lambda _: {"next": ["ProduceEntryHIF"]}), path)
        assert policy.current() is None
        path.write_text('{"mode":"apply"}', encoding="utf-8")
        policy.configure(NS(get_node_data=lambda _: {"next": ["ProduceEntryNIA"]}), path)
        assert policy.current() is None


def test_reward_experiment_can_choose_r_card_before_ssr_early_return():
    from custom.produce import shared

    action = ProduceChooseRewardAuto()
    frame = np.zeros((1280, 720, 3), np.uint8)
    items = [dict(name="SSR", name_key="SSR", rarity="SSR", extra_action="no", priority=3,
                  name_confidence=1, label="cards", detector_score=1, box=[30, 850, 150, 200]),
             dict(name="R", name_key="R", rarity="R", extra_action="no", priority=1,
                  name_confidence=1, label="cards", detector_score=1, box=[200, 850, 150, 200])]
    ctx = Mock()
    ctx.tasker.stopping = False
    ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = frame
    experiment = NS(choose=Mock(return_value=items[1]))
    lists = {"blacklist": {"enabled": False, "cards": []}, "whitelist": {"enabled": False, "cards": []}}
    budgets = {key: NS(can_attempt=False, remaining=0) for key in ("remove", "refresh")}
    with patch.object(policy, "_session", experiment), patch.object(shared, "_REWARD_BUDGETS", budgets), \
            patch.object(shared, "_load_card_lists", return_value=lists), \
            patch.object(action, "_reward_kind", return_value="card"), \
            patch.object(action, "_wait_for_stable_cards", return_value=(frame, items)), \
            patch.object(action, "_sync_reward_action_counts", return_value={"remove": 0, "refresh": 0}), \
            patch.object(action, "_select", return_value=True) as submit:
        assert action.run(ctx, NS())
    assert submit.call_args.args[1] is items[1]
    assert experiment.choose.call_args.args[2] == items


@pytest.mark.parametrize('recovers', [True, False])
def test_opening_drink_waits_for_initial_observation_in_actual_battle_loop(tmp_path, recovers):
    worker = Worker({'ok': False, 'error': {'code': 'incomplete_hud'}})
    session = policy.ExperimentSession({'mode': 'apply', 'continuous': True}, tmp_path, worker)
    ctx = Mock()
    ctx.tasker.stopping = False
    frame = np.zeros((1280, 720, 3), np.uint8)
    ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.side_effect = lambda: frame.copy()
    ctx.run_recognition.return_value = NS(hit=True)
    observed = []
    def request(op, payload, stopped):
        observed.append(op)
        assert op == 'frame_observe'
        if len(observed) < 3:
            return {'ok': False, 'error': {'code': 'incomplete_hud'}}
        return {'ok': True} if recovers else {'ok': False, 'error': {'code': 'bad_state', 'message': 'stop'}}
    worker.request = request
    action = ProduceCardsAuto()
    def drink(*args):
        assert observed == ['frame_observe'] * 3
        assert not session.waiting_for_observation
        ctx.tasker.stopping = True
        return True
    with patch.object(policy, 'current', return_value=session), \
            patch('custom.produce.shared._detect_disconnect_screen', return_value=False), \
            patch('custom.battle_drinks.BattleDrinkSession'), \
            patch('custom.produce.shop.ProduceShoppingAuto._reset_visit'), \
            patch.object(action, '_wait_until_playable', return_value=True), \
            patch.object(action, '_is_playing_card', return_value=True), \
            patch.object(action, '_drink_step', side_effect=drink) as drinks, \
            patch('custom.produce.battle.time.sleep'):
        assert action.run(ctx, NS(custom_action_param=None)) is recovers
    assert len(observed) == 3
    assert drinks.call_count == int(recovers)
    ctx.tasker.controller.post_click.assert_not_called()
