"""Worker protocol tests; optional real-upstream tests use AUTOGAKUMAS_SOURCE.

Protocol doubles do not establish game accuracy. The optional tests import the
verified external source and execute its real card scorer and PPO/ISMCTS planner.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest


WORKER_PATH = Path(__file__).resolve().parents[1] / "tools" / "auto_gakumas_worker.py"
SPEC = importlib.util.spec_from_file_location("auto_gakumas_worker_under_test", WORKER_PATH)
worker_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker_module)
PolicyWorker = worker_module.PolicyWorker
BOX = {"xmin": 0, "ymin": 0, "xmax": 50, "ymax": 100}
EXTERNAL_TEMP = os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp"


def loadout():
    """Synthetic explicit HIF fixture; this is not a user's live loadout."""
    return {
        "scenario_id": "hif_honsen", "plan": "logic", "p_idol_id": 163,
        "deck_ids": [920, 922, 159, 129, 127, 137, 23],
        "p_items": [{"item_id": 509}],
        "idol_stats": {"vocal": 1400, "dance": 1900, "visual": 2600},
        "recommended_effect": "goodImpressionTurns", "card_memory_hooks": {},
        "card_customizations": {}, "memory_slots": [], "memory_passives": [],
    }


def observation():
    return {
        "scene_type": "battle_turn", "turn": 1, "turns_remaining": 1,
        "stamina": 40, "max_stamina": 44, "genki": 0, "score": 0,
        "card_uses_remaining": 1, "plan": "logic", "scenario_id": "hif_honsen", "week": 7,
        "idol_stats": loadout()["idol_stats"],
        "buffs": dict.fromkeys(worker_module.BUFF_KEYS, 0),
        "cards": [], "drinks": [], "p_item_remaining_counts": {}, "raw_text": "",
    }


def action(choice_id=4):
    return {"choice_id": choice_id, "action_type": "end_turn", "description": "end turn",
            "bbox": dict(BOX), "payload": {}}


class Model(SimpleNamespace):
    def model_dump(self):
        return vars(self).copy()


class FakeDB:
    def __init__(self, path):
        self.path = path
        self.closed = False

    def close(self):
        self.closed = True

    def get_p_idol_by_id(self, pid):
        return {"id": pid, "plan": "logic"} if pid == 163 else None

    def get_card_by_id(self, cid):
        return {"id": cid, "p_idol_id": None, "force_initial_hand": cid == 159} if cid in loadout()["deck_ids"] else None

    def get_drink_by_id(self, did):
        return None


class FakeTracker(SimpleNamespace):
    def set_initial_loadout(self, **kwargs):
        self.produce_deck = kwargs["deck_ids"]
        self.card_memory_hooks = kwargs["card_memory_hooks"]

    def start_new_battle(self, **kwargs):
        self.started = True

    def update_observation(self, obs):
        self.observation = obs


class FakeAgent:
    def __init__(self, **kwargs):
        self.battle_planner = self
        self.notifications = []
        self.score_calls = []
        self.decisions = 0
        self.resets = 0

    def bind_tracker(self, tracker):
        self.tracker = tracker

    def close(self):
        pass

    def reset_battle(self):
        self.resets += 1

    def decide_battle_action(self, obs, legal, **kwargs):
        self.decisions += 1
        return legal[-1].choice_id, "fake protocol decision", {"calls": self.decisions}

    def notify_battle_action(self, act):
        self.notifications.append(act)

    def _resolve_idol_and_effect(self, obs, p_idol_id):
        return p_idol_id, "goodImpressionTurns", None

    def _score_skill_card(self, **kwargs):
        self.score_calls.append(kwargs)
        return -10000 if kwargs["card_id"] == 23 else 7


def fake_api(_):
    return SimpleNamespace(DB=FakeDB, Tracker=FakeTracker, Agent=FakeAgent, Config=SimpleNamespace,
                           Observation=Model, Action=Model, known_p_items={509: object()},
                           resolve_memory_meta=lambda hooks, cid, **kwargs: hooks.get(cid, {}),
                           build_battle_config=lambda **kwargs: SimpleNamespace(
                               deck=[SimpleNamespace(card_id=cid) for cid in kwargs["deck_card_ids"]],
                               p_items=[SimpleNamespace(item_id=item["item_id"]) for item in kwargs["equipped_p_items"]]))


class WorkerProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=EXTERNAL_TEMP)
        self.root = Path(self.tmp.name)
        self.worker = PolicyWorker(self.root / "upstream", self.root / "cache", upstream_loader=fake_api)

    def tearDown(self):
        self.worker.close()
        self.tmp.cleanup()

    def initialize(self):
        response = self.worker.handle({"id": "init", "op": "init", "loadout": loadout()})
        self.assertTrue(response["ok"], response)

    def decide(self):
        return self.worker.handle({"op": "battle", "observation": observation(), "legal_actions": [action()]})

    def test_requires_init_and_complete_loadout(self):
        self.assertEqual(self.decide()["error"]["code"], "not_initialized")
        data = loadout()
        del data["card_memory_hooks"]
        response = self.worker.handle({"op": "init", "loadout": data})
        self.assertEqual(response["error"]["code"], "missing_state")
        self.assertIsNone(self.worker.agent)

    def test_rejects_defaults_unknown_cards_items_and_scenarios(self):
        for key, value, code in (("deck_ids", [], "missing_state"), ("p_items", [], "missing_state"),
                                 ("deck_ids", [999999], "unknown_card"), ("p_items", [{"item_id": 999}], "unmodeled_p_item"),
                                 ("scenario_id", "hajime_regular", "unsupported_scenario"), ("plan", "anomaly", "unsupported_plan")):
            with self.subTest(key=key, value=value):
                data = loadout()
                data[key] = value
                response = self.worker.handle({"op": "init", "loadout": data})
                self.assertEqual(response["error"]["code"], code)

    def test_pending_action_requires_confirmation_and_rejects_replay(self):
        self.initialize()
        result = self.decide()["result"]
        self.assertEqual(self.worker.agent.notifications, [])
        self.assertEqual(self.decide()["error"]["code"], "pending_action")
        wrong = self.worker.handle({"op": "executed", "decision_id": result["decision_id"], "choice_id": 9, "confirmed": True})
        self.assertEqual(wrong["error"]["code"], "stale_action")
        request = {"op": "submitted", "decision_id": result["decision_id"], "index": 4, "confirmed": True}
        self.assertTrue(self.worker.handle(request)["result"]["advanced"])
        self.assertEqual(len(self.worker.agent.notifications), 1)
        self.assertEqual(self.worker.handle(request)["error"]["code"], "stale_action")
        second = self.decide()
        self.assertTrue(second["ok"], second)
        self.assertEqual(second["result"]["debug"]["calls"], 2)

    def test_failed_execution_does_not_advance_and_reset_clears_pending(self):
        self.initialize()
        result = self.decide()["result"]
        response = self.worker.handle({"op": "executed", "decision_id": result["decision_id"], "choice_id": 4, "confirmed": False})
        self.assertFalse(response["result"]["advanced"])
        self.assertEqual(self.worker.agent.notifications, [])
        self.decide()
        self.assertTrue(self.worker.handle({"op": "reset_battle"})["ok"])
        self.assertIsNone(self.worker.pending)
        self.assertFalse(self.worker.battle_started)

    def test_observation_requires_buffs_and_start_history(self):
        self.initialize()
        for mutate, code in ((lambda x: x["buffs"].pop("motivation"), "missing_state"),
                             (lambda x: x.update(turn=3), "missing_history")):
            obs = observation()
            mutate(obs)
            result = self.worker.handle({"op": "battle", "observation": obs, "legal_actions": [action()]})
            self.assertEqual(result["error"]["code"], code)
        self.assertEqual(self.worker.agent.decisions, 0)

    def test_action_must_match_playable_hand(self):
        self.initialize()
        bad = action()
        bad.update(action_type="play_card", payload={"card_id": 129})
        result = self.worker.handle({"op": "battle", "observation": observation(), "legal_actions": [bad]})
        self.assertEqual(result["error"]["code"], "invalid_actions")

    def test_explicit_empty_hooks_disable_memory_but_keep_intrinsic_opening(self):
        self.initialize()
        hooks = self.worker.tracker.card_memory_hooks
        self.assertFalse(hooks[127]["force_initial_hand"])
        self.assertNotIn("force_initial_hand", hooks[159])
        self.assertFalse(hooks[129]["exiles_trouble_on_play"])
        self.assertFalse(hooks[137]["free_extra_use_first_play"])
        self.assertEqual(hooks[137]["extra_use_limit"], 0)

    def test_explicit_hooks_are_preserved_and_strings_are_rejected(self):
        data = loadout()
        data["card_memory_hooks"] = {"137": {"free_extra_use_first_play": True, "draw_on_play": 1}}
        result = self.worker.handle({"op": "init", "loadout": data})
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.worker.tracker.card_memory_hooks[137]["free_extra_use_first_play"])
        self.assertEqual(self.worker.tracker.card_memory_hooks[137]["draw_on_play"], 1)
        data["card_memory_hooks"]["137"]["free_extra_use_first_play"] = "false"
        result = self.worker.handle({"op": "init", "loadout": data})
        self.assertEqual(result["error"]["code"], "invalid_state")

    def test_added_upstream_loadout_is_rejected_before_training(self):
        self.initialize()
        normal = self.worker.api.build_battle_config
        for field, value in (("deck", SimpleNamespace(card_id=111)), ("p_items", SimpleNamespace(item_id=429))):
            def append_item(**kwargs):
                cfg = normal(**kwargs)
                getattr(cfg, field).append(value)
                return cfg
            self.worker.api.build_battle_config = append_item
            with self.subTest(field=field):
                result = self.decide()
                self.assertEqual(result["error"]["code"], "implicit_loadout")
                self.assertEqual(self.worker.agent.decisions, 0)
                self.assertIsNone(self.worker.pending)

    def test_ranking_delegates_arguments_and_sorts_without_copying_rules(self):
        self.initialize()
        candidates = [{"candidate_id": str(cid), "card_id": cid, "title": "card", "desc": "description", "is_customized": False}
                      for cid in (23, 129)]
        result = self.worker.handle({"op": "rank_cards", "candidates": candidates, "for_removal": True})
        self.assertEqual(result["result"]["choice_id"], "129")
        self.assertEqual(len(self.worker.agent.score_calls), 2)
        self.assertTrue(self.worker.agent.score_calls[0]["for_removal"])
        self.assertEqual(self.worker.agent.score_calls[0]["target_effect"], "goodImpressionTurns")

    def test_json_lines_recovers_after_invalid_json_and_preserves_ids(self):
        stream = io.StringIO()
        worker_module.serve(self.worker, io.StringIO('bad\n{"id": 7, "op": "reset"}\n'), stream)
        results = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(results[0]["error"]["code"], "invalid_json")
        self.assertEqual(results[1]["id"], 7)
        self.assertTrue(results[1]["ok"])

    def test_checksum_and_commit_are_checked_before_import(self):
        source = self.root / "source"
        files = {}
        for name in worker_module.REQUIRED_SOURCE_FILES:
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture\n")
            files[name] = {"sha256": hashlib.sha256(b"fixture\n").hexdigest()}
        manifest = {"repository": worker_module.UPSTREAM_REPOSITORY, "commit": worker_module.UPSTREAM_COMMIT, "files": files}
        path = source / "source-provenance.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        worker_module.verify_source(source)
        (source / "demo/schemas.py").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(worker_module.BridgeError, "checksum mismatch"):
            worker_module.verify_source(source)
        manifest["commit"] = "main"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(worker_module.BridgeError, "pinned"):
            worker_module.verify_source(source)

    def test_cache_cannot_write_into_external_source(self):
        with self.assertRaisesRegex(worker_module.BridgeError, "outside"):
            PolicyWorker(self.root / "source", self.root / "source" / "cache")


@unittest.skipUnless(os.environ.get("AUTOGAKUMAS_SOURCE"), "Set AUTOGAKUMAS_SOURCE for real pinned upstream tests")
class RealUpstreamSmokeTests(unittest.TestCase):
    def test_catalog_placeholder_item_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=EXTERNAL_TEMP) as cache:
            worker = PolicyWorker(os.environ["AUTOGAKUMAS_SOURCE"], cache, ppo_episodes=1, ismcts_simulations=2)
            try:
                data = loadout()
                data["p_items"].append({"item_id": 9141})
                result = worker.handle({"op": "init", "loadout": data})
                self.assertEqual(result["error"]["code"], "unmodeled_p_item")
                self.assertIn(9141, worker.api.known_p_items)
                item = worker.api.known_p_items[9141]
                self.assertEqual(item.mode, "stage")
                self.assertEqual(item.dsl_effects, "")
                self.assertIn("ひとりだちシューズ", result["error"]["message"])
                self.assertIsNone(worker.agent)
            finally:
                worker.close()

    def test_real_config_has_no_inferred_memory_for_empty_hooks(self):
        from collections import Counter

        with tempfile.TemporaryDirectory(dir=EXTERNAL_TEMP) as cache:
            worker = PolicyWorker(os.environ["AUTOGAKUMAS_SOURCE"], cache, ppo_episodes=1, ismcts_simulations=2)
            try:
                for pid, fixture in ((163, "hif_logic_synthetic.json"), (125, "hif_hiro125_synthetic.json")):
                    data = json.loads((WORKER_PATH.parents[1] / "tests/fixtures/auto_gakumas" / fixture).read_text(encoding="utf-8"))["loadout"]
                    data["card_memory_hooks"] = {}
                    response = worker.handle({"op": "init", "loadout": data})
                    self.assertTrue(response["ok"], response)
                    result = worker.handle({"op": "battle", "observation": observation(), "legal_actions": [action()]})
                    self.assertTrue(result["ok"], result)
                    compiled = worker.agent.battle_planner._battle_cfg
                    self.assertEqual(Counter(c.card_id for c in compiled.deck), Counter(data["deck_ids"]))
                    self.assertEqual([it.item_id for it in compiled.p_items], [data["p_items"][0]["item_id"]])
                    for card in compiled.deck:
                        with self.subTest(pid=pid, cid=card.card_id):
                            row = worker.db.get_card_by_id(card.card_id)
                            self.assertEqual(card.force_initial_hand, bool(row.get("force_initial_hand")))
                            self.assertFalse(card.exiles_trouble_on_play)
                            self.assertFalse(card.free_extra_use_first_play)
                            self.assertEqual(card.memory_extra_use_limit, 0)
                            self.assertEqual(card.memory_draw_on_play, 0)
                    hooks = worker.agent.battle_planner._card_memory_hooks
                    self.assertFalse(hooks[297]["exiles_trouble_on_play"])
                    # This card is absent from the initial deck; live planning
                    # can create its instance when it appears later in battle.
                    later_obs = observation()
                    later_obs["cards"] = [{"card_id": 297, "name": "card", "bbox": dict(BOX), "playable": True,
                                           "visual_playable": True, "upgraded": True, "customized": False, "customization_count": 0}]
                    recognized = worker.api.Observation(**later_obs).cards[0]
                    instance = worker.agent.battle_planner._find_or_create_card_instance(recognized, set())
                    self.assertFalse(instance.cfg.exiles_trouble_on_play)
                    worker.handle({"op": "reset_battle"})
                data["card_memory_hooks"] = {"136": {"free_extra_use_first_play": True, "draw_on_play": 1}}
                self.assertTrue(worker.handle({"op": "init", "loadout": data})["ok"])
                result = worker.handle({"op": "battle", "observation": observation(), "legal_actions": [action()]})
                self.assertTrue(result["ok"], result)
                card = next(c for c in worker.agent.battle_planner._battle_cfg.deck if c.card_id == 137)
                self.assertTrue(card.free_extra_use_first_play)
                self.assertEqual(card.memory_draw_on_play, 1)
            finally:
                worker.close()

    def test_real_round_two_item_inference_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=EXTERNAL_TEMP) as cache:
            worker = PolicyWorker(os.environ["AUTOGAKUMAS_SOURCE"], cache, ppo_episodes=1, ismcts_simulations=2)
            try:
                self.assertTrue(worker.handle({"op": "init", "loadout": loadout()})["ok"])
                obs = observation()
                obs.update(week=8, turns_remaining=12)
                result = worker.handle({"op": "battle", "observation": obs, "legal_actions": [action()]})
                self.assertEqual(result["error"]["code"], "implicit_loadout")
                self.assertIn("429", result["error"]["message"])
                self.assertIsNone(worker.agent.battle_planner._net)
            finally:
                worker.close()

    def test_real_legend_inference_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=EXTERNAL_TEMP) as cache:
            worker = PolicyWorker(os.environ["AUTOGAKUMAS_SOURCE"], cache, ppo_episodes=1, ismcts_simulations=2)
            try:
                self.assertTrue(worker.handle({"op": "init", "loadout": loadout()})["ok"])
                idol = worker.db.get_p_idol_by_id(136)
                legend = worker.db.connection.execute(
                    "SELECT id FROM cards WHERE p_idol_id = 136 AND rarity = 'L' AND is_signature = 1 ORDER BY id LIMIT 1"
                ).fetchone()[0]
                data = loadout()
                data.update(p_idol_id=136, plan=idol["plan"], deck_ids=[23])
                self.assertTrue(worker.handle({"op": "init", "loadout": data})["ok"])
                obs = observation()
                obs["plan"] = idol["plan"]
                result = worker.handle({"op": "battle", "observation": obs, "legal_actions": [action()]})
                self.assertEqual(result["error"]["code"], "implicit_loadout")
                self.assertIn(str(legend), result["error"]["message"])
                self.assertIsNone(worker.agent.battle_planner._net)
            finally:
                worker.close()

    def test_real_card_scorer_and_battle_planner(self):
        with tempfile.TemporaryDirectory(dir=EXTERNAL_TEMP) as cache:
            worker = PolicyWorker(os.environ["AUTOGAKUMAS_SOURCE"], cache, ppo_episodes=1, ismcts_simulations=2)
            try:
                response = worker.handle({"op": "init", "loadout": loadout()})
                self.assertTrue(response["ok"], response)
                result = worker.handle({"op": "rank_cards", "candidates": [
                    {"candidate_id": "trouble", "card_id": 23, "title": "眠気", "desc": "", "is_customized": False}]})
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["result"]["ranking"][0]["score"], -10000)
                result = worker.handle({"op": "battle", "observation": observation(), "legal_actions": [action()]})
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["result"]["choice_id"], 4)
                self.assertIsNotNone(worker.agent.battle_planner._net)
                self.assertIsNotNone(worker.agent.battle_planner._ismcts)
                decision = result["result"]
                self.assertTrue(worker.handle({"op": "executed", "decision_id": decision["decision_id"],
                                               "choice_id": 4, "confirmed": True})["ok"])
            finally:
                worker.close()


if __name__ == "__main__":
    unittest.main()
