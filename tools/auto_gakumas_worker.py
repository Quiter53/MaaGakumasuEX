"""JSON-lines bridge to pinned, externally installed auto-gakumas policies.

This worker has no Maa/game-input integration. stdout is reserved for one JSON
response per request; upstream diagnostics go to stderr. Each process owns one
produce session and one persistent battle planner. See --help for launch options.
"""

from __future__ import annotations

import sys
import json
import time
import hashlib
import argparse
import importlib
import unicodedata
from types import SimpleNamespace
from typing import Any
from pathlib import Path
from contextlib import nullcontext, redirect_stdout
from collections import Counter

UPSTREAM_COMMIT = "370758b72b42d962d90edbbbd83320bf68aba4d0"
UPSTREAM_REPOSITORY = "tactfullotto/auto-gakumas"
REQUIRED_SOURCE_FILES = (
    "gakumas_library.db", "demo/__init__.py", "demo/schemas.py",
    "demo/agent/__init__.py", "demo/agent/local_agent.py", "demo/agent/client.py",
    "demo/agent/fallback.py", "demo/agent/prompts.py", "demo/core/__init__.py",
    "demo/core/db.py", "demo/core/hif_catalog.py", "demo/core/idol_guides.py",
    "demo/core/tracker.py", "demo/core/scenarios.py", "demo/core/rules.py",
    "demo/core/prompt.py", "demo/sim/__init__.py", "demo/sim/live_battle_planner.py",
    "demo/sim/battle_simulator.py", "demo/sim/plan_rules.py", "demo/sim/ismcts.py",
    "demo/sim/maskable_ppo.py", "demo/sim/rl_env.py",
)
BUFF_KEYS = (
    "goodImpressionTurns", "motivation", "goodConditionTurns",
    "perfectConditionTurns", "concentration", "halfCostTurns",
    "doubleCostTurns", "nullifyDebuff",
)
LOADOUT_FIELDS = (
    "scenario_id", "plan", "p_idol_id", "deck_ids", "p_items", "idol_stats",
    "recommended_effect", "card_memory_hooks", "card_customizations",
    "memory_slots", "memory_passives",
)
OBSERVATION_FIELDS = (
    "scene_type", "turn", "turns_remaining", "stamina", "max_stamina", "genki",
    "score", "card_uses_remaining", "plan", "scenario_id", "week", "idol_stats",
    "buffs", "cards", "drinks", "p_item_remaining_counts", "raw_text",
)
# The pinned planner applies these #163 memory defaults even to cards acquired
# after init. Include their families as well as the actual deck when making the
# caller's explicit memory configuration complete.
LEGACY_MEMORY_CARD_IDS = (23, 126, 127, 128, 129, 136, 137, 158, 159, 296, 297, 298, 299)
MEMORY_BOOL_KEYS = ("force_initial_hand", "exiles_trouble_on_play", "free_extra_use_first_play")
MEMORY_COUNT_KEYS = ("extra_use_limit", "draw_on_play")
# Present in the upstream catalog, but its PItemConfig has no implemented
# trigger/effect fields. A catalog entry alone is not a simulation model.
UNMODELED_KNOWN_P_ITEMS = {9141: "ひとりだちシューズ"}


class BridgeError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def require_object(value: Any, label: str, fields=()) -> dict:
    if not isinstance(value, dict):
        raise BridgeError("invalid_request", f"{label} must be an object")
    missing = [field for field in fields if field not in value or value[field] is None]
    if missing:
        raise BridgeError("missing_state", f"{label} missing: {', '.join(missing)}")
    return value


def require_int(value: Any, label: str, minimum=0, maximum=None) -> int:
    if type(value) is not int or value < minimum or (maximum is not None and value > maximum):
        raise BridgeError("invalid_state", f"{label} must be an integer in [{minimum}, {maximum or 'unbounded'}]")
    return value


def require_list(value: Any, label: str, *, nonempty=False) -> list:
    if not isinstance(value, list) or (nonempty and not value):
        raise BridgeError("missing_state", f"{label} must be {'a nonempty' if nonempty else 'a'} list")
    return value


def validate_stats(value: Any) -> dict:
    stats = require_object(value, "idol_stats", ("vocal", "dance", "visual"))
    for key in ("vocal", "dance", "visual"):
        require_int(stats[key], f"idol_stats.{key}", 1, 3200)
    return stats


def validate_bbox(value: Any) -> None:
    box = require_object(value, "bbox", ("xmin", "ymin", "xmax", "ymax"))
    for key in ("xmin", "ymin", "xmax", "ymax"):
        require_int(box[key], f"bbox.{key}")
    if box["xmax"] <= box["xmin"] or box["ymax"] <= box["ymin"]:
        raise BridgeError("invalid_state", "bbox must have positive width and height")


def explicit_memory_hooks(db, api, deck_ids: list[int], hooks: dict) -> dict:
    """Keep explicit family overrides, but never infer an idol's memory build."""
    clean = {}
    card_ids = set(deck_ids) | set(LEGACY_MEMORY_CARD_IDS)
    for key, value in hooks.items():
        if isinstance(key, bool) or not str(key).isdigit() or int(key) < 1:
            raise BridgeError("invalid_state", "card_memory_hooks keys must be positive card IDs")
        cid = int(key)
        if db.get_card_by_id(cid) is None:
            raise BridgeError("unknown_card", f"No upstream memory card #{cid}")
        meta = require_object(value, f"card_memory_hooks[{cid}]")
        for field in MEMORY_BOOL_KEYS:
            if field in meta and type(meta[field]) is not bool:
                raise BridgeError("invalid_state", f"card_memory_hooks[{cid}].{field} must be boolean")
        for field in MEMORY_COUNT_KEYS:
            if field in meta:
                require_int(meta[field], f"card_memory_hooks[{cid}].{field}")
        clean[cid] = dict(meta)
        card_ids.add(cid)
    for cid in tuple(card_ids):
        row = db.get_card_by_id(cid)
        if row:
            card_ids.update(int(row[key]) for key in ("base_id", "upgraded_id") if row.get(key))
    result = {}
    for cid in sorted(card_ids):
        row = db.get_card_by_id(cid)
        if row is None:
            continue
        meta = api.resolve_memory_meta(clean, cid, db=db, row=row)
        defaults = {
            "exiles_trouble_on_play": False,
            "free_extra_use_first_play": False,
            "extra_use_limit": 0,
            "draw_on_play": 0,
        }
        # Let the card's own opening-hand property come from its row. Setting
        # it as a hook would make acquisition scoring count it as a memory.
        if not row.get("force_initial_hand"):
            defaults["force_initial_hand"] = False
        result[cid] = {**defaults, **meta}
    return result


def verify_source(source: Path) -> dict:
    """Validate the download manifest and every imported source file before import.

    The manifest is created by the separate pinned-source installer, not supplied
    through JSONL. Hash verification detects changed/incomplete local sources;
    it is not a signature or a sandbox for untrusted Python code.
    """
    manifest_path = source / "source-provenance.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise BridgeError("source_provenance", f"Cannot read source-provenance.json: {exc}") from exc
    if manifest.get("commit") != UPSTREAM_COMMIT or manifest.get("repository") != UPSTREAM_REPOSITORY:
        raise BridgeError("source_provenance", "External source is not the pinned repository and commit")
    files = require_object(manifest.get("files"), "provenance.files")
    for name in REQUIRED_SOURCE_FILES:
        if name not in files:
            raise BridgeError("source_provenance", f"Missing manifest entry: {name}")
    for name, entry in files.items():
        entry = require_object(files.get(name), f"provenance.files[{name}]", ("sha256",))
        path = (source / name).resolve()
        if not path.is_relative_to(source) or not path.is_file():
            raise BridgeError("source_provenance", f"Missing or escaping upstream file: {name}")
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != entry["sha256"]:
            raise BridgeError("source_provenance", f"Upstream checksum mismatch: {name}")
    return manifest


def load_upstream(source: Path) -> SimpleNamespace:
    verify_source(source)
    for name, module in tuple(sys.modules.items()):
        if name == "demo" or name.startswith("demo."):
            origin = getattr(module, "__file__", None)
            if not origin or not Path(origin).resolve().is_relative_to(source):
                raise BridgeError("module_collision", f"An unrelated {name} module is already loaded")
    sys.dont_write_bytecode = True
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    local = importlib.import_module("demo.agent.local_agent")
    planner = importlib.import_module("demo.sim.live_battle_planner")
    schemas = importlib.import_module("demo.schemas")
    tracker = importlib.import_module("demo.core.tracker")
    database = importlib.import_module("demo.core.db")
    guides = importlib.import_module("demo.core.idol_guides")
    return SimpleNamespace(
        Agent=local.LocalHybridDecisionAgent, Config=planner.LiveBattlePlannerConfig,
        Tracker=tracker.GameStateTracker, DB=database.GakumasDB,
        Observation=schemas.ScreenObservation, Action=schemas.LegalAction,
        known_p_items=planner._KNOWN_STAGE_P_ITEMS,
        resolve_memory_meta=guides.resolve_card_family_meta,
        build_battle_config=planner.build_live_battle_config,
        planner_module=planner,
    )


class PolicyWorker:
    def __init__(self, source_dir: str | Path, cache_dir: str | Path, *, ppo_episodes=2000,
                 ismcts_simulations=64, upstream_loader=load_upstream):
        self.source = Path(source_dir).resolve()
        self.cache = Path(cache_dir).resolve()
        checkout = Path(__file__).resolve().parents[1]
        if self.cache.is_relative_to(checkout) or self.cache.is_relative_to(self.source):
            raise BridgeError("invalid_cache", "Policy cache must be outside the checkout and external source")
        self.episodes = require_int(ppo_episodes, "ppo_episodes", 1, 10000)
        self.simulations = require_int(ismcts_simulations, "ismcts_simulations", 1, 512)
        self.loader = upstream_loader
        self.api = self.db = self.agent = self.tracker = None
        self.loadout = None
        self.pending = None
        self.battle_started = False
        self.sequence = 0
        self._continuous_stage = None
        self._battle_id = None
        self._confirmed_action_count = 0
        self._drawn_upgrade_count = 0
        self._generated_ssr_pending = None
        self._upgrade_hand_observation = False

    def close(self):
        if self.agent is not None:
            self.agent.close()
        if self.db is not None:
            self.db.close()
        self.agent = self.db = self.tracker = self.loadout = self.pending = None
        self.battle_started = False
        self._continuous_stage = None
        self._battle_id = None
        self._confirmed_action_count = 0
        self._stage_model_digest = None
        self._upgrade_hand_observation = False
        self._drawn_upgrade_count = 0
        self._generated_ssr_pending = None
        self.__dict__.pop('_frame_reader', None)

    def _card(self, cid: Any) -> dict:
        cid = require_int(cid, "card_id", 1)
        card = self.db.get_card_by_id(cid)
        if card is None:
            raise BridgeError("unknown_card", f"No upstream card #{cid}")
        return card

    def _init(self, request: dict) -> dict:
        if self.pending is not None:
            raise BridgeError("pending_action", "Resolve the pending decision before replacing the loadout")
        loadout = require_object(request.get("loadout"), "loadout", LOADOUT_FIELDS)
        if loadout["scenario_id"] not in ("hif", "hif_honsen", "hif_selection"):
            raise BridgeError("unsupported_scenario", "Only explicit HIF selection/honsen stages are supported")
        if loadout["plan"] not in ("sense", "logic"):
            raise BridgeError("unsupported_plan", "Live anomaly state is not completely mapped; use sense or logic")
        require_int(loadout["p_idol_id"], "p_idol_id", 1)
        validate_stats(loadout["idol_stats"])
        require_list(loadout["deck_ids"], "deck_ids", nonempty=True)
        require_list(loadout["p_items"], "p_items", nonempty=loadout['scenario_id'] != 'hif_selection')
        for key in ("card_memory_hooks", "card_customizations"):
            require_object(loadout[key], key)
        for key in ("memory_slots", "memory_passives"):
            require_list(loadout[key], key)
        if not isinstance(loadout["recommended_effect"], str) or not loadout["recommended_effect"]:
            raise BridgeError("missing_state", "recommended_effect must be explicit")
        if self.api is None:
            self.api = self.loader(self.source)
        db = self.api.DB(str(self.source / "gakumas_library.db"))
        try:
            from auto_gakumas_state import validate_stage, validate_support_items, validate_customizations
            validate_support_items(loadout.get('observed_support_items', []))
            if loadout.get('stage') is not None:
                validate_stage(loadout['stage'])
                if loadout['stage']['scenario_id'] != loadout['scenario_id']:
                    raise BridgeError('session_mismatch', 'stage and loadout scenario_id differ')
            loadout = dict(loadout, card_customizations=validate_customizations(db, loadout['card_customizations']))
            idol = db.get_p_idol_by_id(loadout["p_idol_id"])
            if not idol or idol.get("plan") != loadout["plan"]:
                raise BridgeError("invalid_idol", "p_idol_id is unknown or disagrees with plan")
            for cid in loadout["deck_ids"]:
                require_int(cid, "deck card_id", 1)
                card = db.get_card_by_id(cid)
                if card is None:
                    raise BridgeError("unknown_card", f"No upstream card #{cid}")
                if card.get("p_idol_id") not in (None, loadout["p_idol_id"]):
                    raise BridgeError("invalid_deck", f"Card #{cid} belongs to another idol")
            for item in loadout["p_items"]:
                require_object(item, "p_item", ("item_id",))
                require_int(item["item_id"], "item_id", 1)
                if item["item_id"] in UNMODELED_KNOWN_P_ITEMS:
                    raise BridgeError("unmodeled_p_item", f"P-item #{item['item_id']} {UNMODELED_KNOWN_P_ITEMS[item['item_id']]} is an upstream placeholder without battle effects")
                if item["item_id"] not in self.api.known_p_items:
                    raise BridgeError("unmodeled_p_item", f"P-item #{item['item_id']} has no implemented upstream model")
            loadout = dict(loadout, card_memory_hooks=explicit_memory_hooks(db, self.api, loadout["deck_ids"], loadout["card_memory_hooks"]))
            tracker = self.api.Tracker(plan=loadout["plan"], p_idol_id=loadout["p_idol_id"], scenario_id=loadout["scenario_id"])
            tracker.set_initial_loadout(**{key: loadout[key] for key in LOADOUT_FIELDS if key not in ("scenario_id", "idol_stats")}, db=db)
            tracker.idol_stats = dict(loadout["idol_stats"])
            cfg = self.api.Config(ppo_episodes=self.episodes, ismcts_simulations=self.simulations, policy_cache_dir=str(self.cache))
            agent = self.api.Agent(db=db, planner_cfg=cfg, preferences=request.get("preferences"))
            agent.bind_tracker(tracker)
        except Exception:
            db.close()
            raise
        self.close()
        self.db, self.tracker, self.agent = db, tracker, agent
        self.loadout = dict(loadout)
        return {"commit": UPSTREAM_COMMIT, "deck_count": len(loadout["deck_ids"]),
                "ppo_episodes": self.episodes, "ismcts_simulations": self.simulations,
                "limitations": ["Experimental HIF model; upstream synthesizes future turn multipliers and applies heuristics",
                                "rank_cards ranks candidates only; it does not reproduce reward-screen reroll/skip logic"]}

    def _battle(self, request: dict) -> dict:
        from auto_gakumas_state import explicit_battle_model
        stage = self._continuous_stage
        if stage is None and self.loadout['scenario_id'] == 'hif_selection':
            raise BridgeError('missing_stage', 'HIF selection cannot use the honsen multiplier defaults')
        context = explicit_battle_model(self, request['observation'], stage) if stage else nullcontext()
        with context:
            return self._battle_impl(request)

    def _battle_impl(self, request: dict) -> dict:
        if self.pending is not None:
            raise BridgeError("pending_action", "Report executed/confirmed=false before requesting another decision")
        raw = require_object(request.get("observation"), "observation", OBSERVATION_FIELDS)
        if raw["scene_type"] != "battle_turn":
            raise BridgeError("invalid_scene", "Battle observation must be battle_turn")
        for key in ("plan", "scenario_id"):
            if raw[key] != self.loadout[key]:
                raise BridgeError("session_mismatch", f"observation.{key} disagrees with initialized loadout")
        for key in ("turn", "turns_remaining", "max_stamina", "card_uses_remaining", "week"):
            require_int(raw[key], key, 1)
        for key in ("stamina", "genki", "score"):
            require_int(raw[key], key)
        if raw["stamina"] > raw["max_stamina"]:
            raise BridgeError("invalid_state", "stamina exceeds max_stamina")
        if not self.battle_started and raw["turn"] != 1:
            raise BridgeError("missing_history", "First observation must be turn 1; mid-battle history cannot be invented")
        validate_stats(raw["idol_stats"])
        buffs = require_object(raw["buffs"], "buffs", BUFF_KEYS)
        for key, val in buffs.items():
            require_int(val, f"buffs.{key}")
        require_object(raw["p_item_remaining_counts"], "p_item_remaining_counts")
        cards = require_list(raw["cards"], "cards")
        drinks = require_list(raw["drinks"], "drinks")
        for card in cards:
            require_object(card, "card", ("card_id", "name", "bbox", "playable", "visual_playable", "upgraded", "customized", "customization_count"))
            self._card(card["card_id"])
            validate_bbox(card["bbox"])
            for key in ("playable", "visual_playable", "upgraded", "customized"):
                if type(card[key]) is not bool:
                    raise BridgeError("invalid_state", f"card.{key} must be boolean")
            require_int(card["customization_count"], "customization_count")
        for drink in drinks:
            require_object(drink, "drink", ("drink_id", "name", "bbox", "playable"))
            require_int(drink["drink_id"], "drink_id", 1)
            if self.db.get_drink_by_id(drink["drink_id"]) is None:
                raise BridgeError("unknown_drink", f"No upstream drink #{drink['drink_id']}")
            validate_bbox(drink["bbox"])
        raw_actions = require_list(request.get("legal_actions"), "legal_actions", nonempty=True)
        ids = set()
        for action in raw_actions:
            require_object(action, "legal_action", ("choice_id", "action_type", "description", "bbox", "payload"))
            cid = require_int(action["choice_id"], "choice_id")
            if cid in ids:
                raise BridgeError("invalid_actions", "choice_id values must be unique")
            ids.add(cid)
            validate_bbox(action["bbox"])
            payload = require_object(action["payload"], "payload")
            kind = action["action_type"]
            if kind == "play_card":
                if not any(c["card_id"] == payload.get("card_id") and c["playable"] and c["visual_playable"] for c in cards):
                    raise BridgeError("invalid_actions", "play_card is not a confirmed playable observed card")
            elif kind == "use_drink":
                if not any(d["drink_id"] == payload.get("drink_id") and d["playable"] for d in drinks):
                    raise BridgeError("invalid_actions", "use_drink is not an available observed drink")
            elif kind != "end_turn":
                raise BridgeError("invalid_actions", f"Unsupported battle action {kind!r}")
        obs = self.api.Observation(**raw)
        actions = [self.api.Action(**value) for value in raw_actions]
        if not self.battle_started:
            # Compile once before training: the upstream HIF builder can append
            # a character Legend card or round-2 item even with a nonempty list.
            build_config = self.api.planner_module.build_live_battle_config if self._continuous_stage else self.api.build_battle_config
            compiled = build_config(
                db=self.db, deck_card_ids=self.loadout["deck_ids"], equipped_p_items=self.loadout["p_items"],
                p_idol_id=self.loadout["p_idol_id"], plan=self.loadout["plan"], scenario_id=self.loadout["scenario_id"],
                card_memory_hooks=self.loadout["card_memory_hooks"], card_customizations=self.loadout["card_customizations"],
                memory_passives=self.loadout["memory_passives"], idol_stats=raw["idol_stats"],
                total_turns=raw["turns_remaining"], week=raw["week"], buffs=raw["buffs"],
                stamina=raw["stamina"], max_stamina=raw["max_stamina"], initial_genki=raw["genki"],
                skip_start_of_stage_stat_items=True,
            )
            for label, actual, expected in (
                ("deck_ids", [card.card_id for card in compiled.deck], self.loadout["deck_ids"]),
                ("p_items", [item.item_id for item in compiled.p_items], [item["item_id"] for item in self.loadout["p_items"]]),
            ):
                if Counter(actual) != Counter(expected):
                    added = list((Counter(actual) - Counter(expected)).elements())
                    removed = list((Counter(expected) - Counter(actual)).elements())
                    raise BridgeError("implicit_loadout", f"Upstream changes explicit {label}: adds {added}, removes {removed}; verify the battle loadout")
            self.tracker.start_new_battle(db=self.db)
        self.tracker.update_observation(obs)
        choice, reason, debug = self.agent.battle_planner.decide_battle_action(obs, actions, tracker=self.tracker)
        selected = next((act for act in actions if act.choice_id == choice), None)
        if selected is None:
            raise BridgeError("invalid_upstream_decision", "Upstream returned a choice outside the supplied legal actions")
        self.battle_started = True
        self.sequence += 1
        decision_id = f"battle-{self.sequence}"
        self.pending = (decision_id, selected)
        return {"choice_id": choice, "decision_id": decision_id, "reason": reason, "debug": debug,
                "action": selected.model_dump(), "engine": "auto_gakumas",
                "state_corrections": getattr(self, '_state_corrections', {})}

    def _executed(self, request: dict) -> dict:
        require_object(request, "executed request", ("decision_id", "choice_id", "confirmed"))
        if type(request["confirmed"]) is not bool:
            raise BridgeError("invalid_request", "confirmed must be boolean")
        if self.pending is None or self.pending[0] != request["decision_id"] or self.pending[1].choice_id != request["choice_id"]:
            raise BridgeError("stale_action", "Executed action does not match the outstanding decision")
        if request["confirmed"]:
            if self._continuous_stage:
                from auto_gakumas_state import commit_action
                result = commit_action(self, self.pending[1])
            else:
                self.agent.notify_battle_action(self.pending[1])
                result = {"advanced": True}
        else:
            result = {"advanced": False}
        self.pending = None
        return result

    def _action_receipt(self, request):
        if type(request.get('confirmed')) is not bool:
            raise BridgeError('invalid_receipt', 'confirmed must be an explicit boolean')
        if not request['confirmed']:
            return {'advanced': False}
        if self.pending is not None:
            raise BridgeError('pending_action', 'Resolve the outstanding card decision before an external action receipt')
        if not self._continuous_stage or not self.battle_started:
            raise BridgeError('missing_battle_state', 'Observe the pre-action battle frame before recording an external action')
        if request.get('battle_id', self._battle_id) != self._battle_id:
            raise BridgeError('stale_action', 'Receipt belongs to another battle')
        kind, payload = request.get('kind'), {}
        if kind == 'drink':
            name = ''.join(unicodedata.normalize('NFKC', str(request.get('name', ''))).split())
            matches = [drink for drink in self.agent.battle_planner._sim.available_drinks
                       if ''.join(unicodedata.normalize('NFKC', drink.name).split()) == name]
            ids = {drink.drink_id for drink in matches}
            if len(ids) != 1:
                raise BridgeError('unknown_drink', 'Confirmed drink name does not identify the current inventory')
            payload = {'drink_id': ids.pop()}
            action_type = 'use_drink'
        elif kind == 'skip':
            action_type = 'end_turn'
        else:
            raise BridgeError('invalid_receipt', 'kind must be drink or skip')
        action = self.api.Action(choice_id=0, action_type=action_type, description='confirmed external action',
                                 bbox={'xmin': 0, 'ymin': 0, 'xmax': 1, 'ymax': 1}, payload=payload)
        from auto_gakumas_state import commit_action
        return commit_action(self, action)

    def battle_finished(self) -> bool:
        sim = self.agent.battle_planner._sim if self.agent is not None else None
        return bool(self.battle_started and self.pending is None and self._confirmed_action_count > 0
                    and sim is not None and sim.turns_remaining == 0)

    def _rank_cards(self, request: dict) -> dict:
        if self.battle_started and not self.battle_finished():
            raise BridgeError("invalid_scene", "Reset battle before ranking acquisition cards")
        candidates = require_list(request.get("candidates"), "candidates", nonempty=True)
        removal = request.get("for_removal", False)
        if type(removal) is not bool:
            raise BridgeError("invalid_request", "for_removal must be boolean")
        pid, effect, guide = self.agent._resolve_idol_and_effect(None, p_idol_id=self.loadout["p_idol_id"])
        change = request.get('change', False)
        if type(change) is not bool:
            raise BridgeError('invalid_request', 'change must be boolean')
        unwanted = self.agent._deck_has_removable_unwanted_card(
            target_effect=effect, guide=guide, plan=self.loadout['plan'], p_idol_id=pid, ignore_upgrade=True) if change else None
        ranked, ids = [], set()
        for candidate in candidates:
            require_object(candidate, "candidate", ("candidate_id", "card_id", "title", "desc", "is_customized"))
            candidate_id = candidate["candidate_id"]
            if type(candidate_id) not in (str, int) or candidate_id in ids:
                raise BridgeError("invalid_request", "candidate_id values must be unique strings or integers")
            ids.add(candidate_id)
            self._card(candidate["card_id"])
            if type(candidate["is_customized"]) is not bool:
                raise BridgeError("invalid_request", "is_customized must be boolean")
            score = self.agent._score_skill_card(
                card_id=candidate["card_id"], title=candidate["title"], desc=candidate["desc"],
                target_effect=effect, guide=guide, plan=self.loadout["plan"], p_idol_id=pid,
                for_removal=removal, is_customized=candidate["is_customized"],
                in_change_pickup=change, has_removable_unwanted=unwanted,
            )
            ranked.append({"candidate_id": candidate_id, "card_id": candidate["card_id"], "score": score})
        ranked.sort(key=lambda row: row["score"], reverse=True)
        return {"ranking": ranked, "choice_id": ranked[0]["candidate_id"], "score_kind": "upstream_heuristic_card_rank"}

    def _rank_exchange_sources(self, request):
        if self.battle_started and not self.battle_finished():
            raise BridgeError('active_battle', '战斗中不能换出持有牌')
        target = self._card(request.get('target_id'))
        self.agent._came_from_change_pickup = True
        self.agent._pending_change_gain_base_id = int(target.get('base_id') or target['id'])
        pid, effect, guide = self.agent._resolve_idol_and_effect(None, p_idol_id=self.loadout['p_idol_id'])
        unwanted = self.agent._deck_has_removable_unwanted_card(
            target_effect=effect, guide=guide, plan=self.loadout['plan'], p_idol_id=pid, ignore_upgrade=True)
        ranking = []
        for cid in dict.fromkeys(self.loadout['deck_ids']):
            row = self._card(cid)
            customizations = self.loadout.get('card_customizations', {})
            customized = bool(customizations.get(cid) or customizations.get(str(cid)))
            score = self.agent._score_skill_card(
                card_id=cid, title=row['name'], desc=row.get('description') or '',
                target_effect=effect, guide=guide, plan=self.loadout['plan'], p_idol_id=pid,
                for_removal=True, is_customized=customized, has_removable_unwanted=unwanted,
                check_same_card=True, ignore_upgrade=True)
            ranking.append({'card_id': cid, 'title': row['name'], 'score': score, 'customized': customized})
        ranking.sort(key=lambda row: row['score'], reverse=True)
        return {'ranking': ranking, 'target_id': target['id'], 'score_kind': 'upstream_change_removal'}

    def reward_decision(self, candidates, controls):
        """Use the pinned reward policy with only controls verified on this page."""
        require_object(controls, 'reward_controls', ('week', 'reroll_remaining', 'reroll_attempts'))
        week = require_int(controls['week'], 'reward_controls.week', 1, 20)
        remaining = require_int(controls['reroll_remaining'], 'reward_controls.reroll_remaining', 0, 99)
        attempts = require_int(controls['reroll_attempts'], 'reward_controls.reroll_attempts', 0, 3)
        # Validate identities and keep the score table for the decision log.
        ranked = self._rank_cards({'candidates': candidates})
        actions = [self.api.Action(choice_id=c['candidate_id'], action_type='pick_option', bbox=c['bbox'],
                   description=c['desc'], payload={'card_id': c['card_id'], 'name': c['title'], 'title': c['title']})
                   for c in candidates]
        reroll_id = max(c['candidate_id'] for c in candidates) + 1
        if remaining > 0 and attempts < 3:
            actions.append(self.api.Action(choice_id=reroll_id, action_type='pick_option', description='再抽選',
                           bbox={'xmin': 555, 'ymin': 1070, 'xmax': 665, 'ymax': 1120}, payload={'name': '再抽選'}))
        obs = self.api.Observation(scene_type='card_reward', plan=self.loadout['plan'], week=week,
                                   raw_text='スキルカードを選択')
        # The EX controller owns the verified counter. A changed preview must
        # not reset the upstream attempt count or invent another free reroll.
        self.agent._last_reward_sig = tuple((a.choice_id, str(a.payload.get('name') or ''),
                                             a.payload.get('card_id'), None) for a in actions)
        self.agent._reward_reroll_attempts = attempts
        decision = self.agent._decide_card_reward(actions, obs, self.loadout['p_idol_id'])
        action = 'reroll' if decision.choice_id == reroll_id else 'card'
        if action == 'reroll' and not (remaining > 0 and attempts < 3):
            raise BridgeError('invalid_reward_action', '当前页面没有已确认的再抽选次数')
        if action == 'card' and decision.choice_id not in {c['candidate_id'] for c in candidates}:
            raise BridgeError('invalid_reward_action', '拿卡策略返回了未提供的按钮')
        return {**ranked, 'choice_id': decision.choice_id if action == 'card' else None,
                'reward_action': action, 'reason': decision.reason, 'score_kind': 'upstream_reward_decision'}

    def dispatch(self, request: dict) -> dict:
        require_object(request, "request", ("op",))
        op = request["op"]
        if op == 'inventory':
            if self.pending is not None or (self.battle_started and not self.battle_finished()):
                raise BridgeError('active_battle', '不能在未结束的战斗中替换持有牌组')
            from auto_gakumas_inventory import build_inventory
            if self.api is None:
                self.api = self.loader(self.source)
            db = self.api.DB(str(self.source / 'gakumas_library.db'))
            try:
                document = build_inventory(self.api, db, request['inventory'], request['profile'])
            finally:
                db.close()
            document['battle_id'] = 'inventory-' + str(time.time_ns())
            self._init({'loadout': document})
            path = Path(request['loadout_path'])
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
            self._loadout_digest = hashlib.sha256(path.read_bytes()).hexdigest()
            return {'deck_count': len(document['deck_ids']), 'p_idol_id': document['p_idol_id'],
                    'customizations': document['card_customizations'], 'inventory_path': str(path)}
        if op == 'battle_setup':
            if self.pending is not None or (self.battle_started and not self.battle_finished()):
                raise BridgeError('active_battle', '不能覆盖正在进行的战斗历史')
            from auto_gakumas_snapshot import battle_snapshot
            path = Path(request['loadout_path'])
            document = json.loads(path.read_text('utf-8'))
            if self.agent is None:
                self._init({'loadout': document})
            document = battle_snapshot(self, document, request['snapshot'])
            self._init({'loadout': document})
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
            self._loadout_digest = hashlib.sha256(path.read_bytes()).hexdigest()
            return {'battle_id': document['battle_id'], 'stage': document['stage'], 'battle_start': document['battle_start']}
        if op in ("frame_battle", "frame_reward", "frame_observe"):
            from auto_gakumas_frames import handle_frame

            return handle_frame(self, request)
        if op == "submitted":
            request = dict(request, choice_id=request.get("index"))
            op = "executed"
        if op == "reset_battle":
            op = "reset"
            request = dict(request, scope="battle")
        if op == "init":
            return self._init(request)
        if op == "reset":
            scope = request.get("scope", "battle")
            if scope == "session":
                self.close()
            elif scope == "battle":
                if self.agent is not None:
                    self.agent.reset_battle()
                self.pending = None
                self.battle_started = False
                self._continuous_stage = None
                self._battle_id = None
                self._confirmed_action_count = 0
                self._drawn_upgrade_count = 0
                self._generated_ssr_pending = None
                self._upgrade_hand_observation = False
            else:
                raise BridgeError("invalid_request", "reset scope must be battle or session")
            return {"reset": scope}
        if self.agent is None:
            raise BridgeError("not_initialized", "An explicit init loadout is required")
        if op == "battle":
            return self._battle(request)
        if op == "executed":
            return self._executed(request)
        if op == 'action_receipt':
            return self._action_receipt(request)
        if op == "rank_cards":
            return self._rank_cards(request)
        if op == 'rank_exchange_sources':
            return self._rank_exchange_sources(request)
        raise BridgeError("invalid_request", f"Unknown operation {op!r}")

    def handle(self, request: Any) -> dict:
        started = time.perf_counter()
        req_id = request.get("id") if isinstance(request, dict) else None
        try:
            with redirect_stdout(sys.stderr):
                result = self.dispatch(request)
            # Validate serialization within the per-request error boundary.
            result = json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))
            response = {"id": req_id, "ok": True, "result": result}
        except Exception as exc:
            response = {"id": req_id, "ok": False, "error": {
                "code": getattr(exc, "code", "upstream_error"), "message": str(exc), "type": type(exc).__name__}}
            if getattr(exc, 'details', None) is not None:
                response['error']['details'] = exc.details
        response["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return response


def serve(worker: PolicyWorker, input_stream, output_stream) -> None:
    for line in input_stream:
        try:
            request = json.loads(line)
        except ValueError as exc:
            response = {"id": None, "ok": False, "error": {"code": "invalid_json", "message": str(exc)}, "elapsed_ms": 0}
        else:
            response = worker.handle(request)
        output_stream.write(json.dumps(response, ensure_ascii=False, allow_nan=False) + "\n")
        output_stream.flush()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", required=True, help="External pinned auto-gakumas source and provenance manifest")
    parser.add_argument("--cache-dir", required=True, help="Policy cache outside both checkout and external source")
    parser.add_argument("--ppo-episodes", type=int, default=2000)
    parser.add_argument("--ismcts-simulations", type=int, default=64)
    args = parser.parse_args(argv)
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    worker = None
    try:
        worker = PolicyWorker(args.source_dir, args.cache_dir, ppo_episodes=args.ppo_episodes,
                              ismcts_simulations=args.ismcts_simulations)
        serve(worker, sys.stdin, sys.stdout)
        return 0
    except Exception as exc:
        print(json.dumps({"id": None, "ok": False, "error": {"code": getattr(exc, "code", "worker_error"),
              "message": str(exc)}}), flush=True)
        return 1
    finally:
        if worker is not None:
            worker.close()


if __name__ == "__main__":
    raise SystemExit(main())
