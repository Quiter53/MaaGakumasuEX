"""Offline real-engine benchmark. No game controller or game input is created.

Compares the actual upstream worker on a synthetic multi-card observation and,
separately, raw upstream ISMCTS against EX's pure sort_key on the SAME simulator
and held-out seeds. The latter is not a comparison of complete game automation:
EX recognition, drink timing, followups and acquisition are outside that rollout.
"""
from __future__ import annotations

import argparse
from collections import Counter
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]


def module_from_file(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    sys.modules[name] = result
    spec.loader.exec_module(result)
    return result


def checked(worker, request):
    result = worker.handle(request)
    if not result["ok"]:
        raise RuntimeError(json.dumps(result, ensure_ascii=False))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, default=ROOT / "tests/fixtures/auto_gakumas/hif_logic_synthetic.json")
    parser.add_argument("--episodes", type=int, default=32)
    parser.add_argument("--simulations", type=int, default=8)
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--rules", type=Path, default=ROOT / "assets/config/card_rules.json")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    # Fixed CPU threading for reproducible microbenchmarks, recorded below.
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["OMP_NUM_THREADS"] = "1"
    bridge = module_from_file("benchmark_auto_worker", ROOT / "tools/auto_gakumas_worker.py")
    ex = module_from_file("benchmark_ex_rules", ROOT / "agent/custom/card_rules.py")
    fixture = json.loads(args.fixture.read_text("utf-8"))
    document = ex.validate(json.loads(args.rules.read_text("utf-8")))
    preset = next(p for p in document["presets"] if p["career"] == fixture["ex_career"] and p["builtin"])
    catalog = json.loads((ROOT / "assets/config/card_library.json").read_text("utf-8"))["cards"]
    metadata = {ex.name_key(card["name"]): card for card in catalog}
    missing_metadata = set()

    def sort_key(name, remaining, index):
        card = metadata.get(ex.name_key(name))
        if card is None:
            missing_metadata.add(name)
            raise ValueError(f"No EX catalog metadata for {name!r}; cannot compare like-for-like")
        return ex.sort_key(preset, name, card["rarity"], card["extra"], remaining, index)

    def ex_pick(sim, action_map):
        cards = [(aid, idx) for aid, (kind, idx) in action_map.items() if kind == "card"]
        usable = [(aid, idx) for aid, idx in cards if sort_key(sim.hand[idx].cfg.name, sim.turns_remaining, idx)[0]]
        if usable:
            return max(usable, key=lambda item: sort_key(sim.hand[item[1]].cfg.name, sim.turns_remaining, item[1]))[0]
        return next(aid for aid, (kind, _) in action_map.items() if kind == "end_turn")

    with tempfile.TemporaryDirectory(prefix="gakumas-bench-policy-") as cache:
        worker = bridge.PolicyWorker(args.source, cache, ppo_episodes=args.episodes, ismcts_simulations=args.simulations)
        try:
            initialized = checked(worker, {"op": "init", "loadout": fixture["loadout"]})
            for cid in fixture["loadout"]["deck_ids"]:
                sort_key(worker.db.get_card_by_id(cid)["name"], fixture["observation"]["turns_remaining"], 0)
            obs = copy.deepcopy(fixture["observation"])
            actions = []
            for index, card_id in enumerate(fixture["hand_ids"]):
                card = worker.db.get_card_by_id(card_id)
                box = {"xmin": index * 180 + 20, "ymin": 900, "xmax": index * 180 + 170, "ymax": 1140}
                obs["cards"].append({"card_id": card_id, "name": card["name"], "bbox": box,
                                     "playable": True, "visual_playable": True,
                                     "upgraded": bool(card["upgraded"]), "customized": False, "customization_count": 0})
                actions.append({"choice_id": index, "action_type": "play_card", "description": card["name"],
                                "bbox": box, "payload": {"card_id": card_id, "name": card["name"], "upgraded": bool(card["upgraded"])}})
            actions.append({"choice_id": 99, "action_type": "end_turn", "description": "SKIP",
                            "bbox": {"xmin": 630, "ymin": 800, "xmax": 700, "ymax": 900}, "payload": {}})
            ex_choice = max(range(len(obs["cards"])), key=lambda i: sort_key(obs["cards"][i]["name"], obs["turns_remaining"], i))
            request = {"op": "battle", "observation": obs, "legal_actions": actions}
            cold = checked(worker, request)
            if len(cold["result"]["debug"].get("top_actions", [])) < 2:
                raise AssertionError("Fixture did not exercise a multi-branch search")
            (args.output / "cold.json").write_text(json.dumps(cold, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"stage": "cold", "ms": cold["elapsed_ms"], "choice": cold["result"]["choice_id"]}), flush=True)
            chosen = cold["result"]
            checked(worker, {"op": "executed", "decision_id": chosen["decision_id"], "choice_id": chosen["choice_id"], "confirmed": False})
            warm_results = []
            for _ in range(3):
                response = checked(worker, request)
                warm_results.append(response)
                chosen = response["result"]
                checked(worker, {"op": "executed", "decision_id": chosen["decision_id"], "choice_id": chosen["choice_id"], "confirmed": False})
            (args.output / "warm.json").write_text(json.dumps(warm_results, ensure_ascii=False, indent=2), encoding="utf-8")
            planner = worker.agent.battle_planner
            compiled = [{"card_id": card.card_id, "name": card.name, "force_initial_hand": card.force_initial_hand,
                         "exiles_trouble_on_play": card.exiles_trouble_on_play,
                         "free_extra_use_first_play": card.free_extra_use_first_play} for card in planner._battle_cfg.deck]
            if Counter(card["card_id"] for card in compiled) != Counter(fixture["loadout"]["deck_ids"]):
                raise AssertionError("Upstream compiled deck differs from explicit fixture")
            for card in compiled:
                expected = fixture["loadout"]["card_memory_hooks"][str(card["card_id"])]
                if any(card[key] != expected[key] for key in expected):
                    raise AssertionError(f"Upstream invented or lost explicit memory hooks: {card}")
            from demo.sim.battle_simulator import HeadlessBattleSimulator
            rollout_rows = []
            for seed in fixture["holdout_seeds"][:args.seeds]:
                pair = {"seed": seed}
                for method in ("ex_sort_key", "upstream_ismcts"):
                    sim = HeadlessBattleSimulator(planner._battle_cfg, db=worker.db, seed=seed, record_logs=False)
                    rng = random.Random(seed)
                    decisions = []
                    started = time.perf_counter()
                    for step in range(200):
                        if sim.turns_remaining <= 0:
                            break
                        _, amap = planner._codec.legal_mask_and_map(sim, prune_dominated=False)
                        if any(kind == "drink" for kind, _ in amap.values()):
                            raise AssertionError("Fixture must not include drinks: EX drink timing is outside this benchmark")
                        t0 = time.perf_counter()
                        if method == "ex_sort_key":
                            aid = ex_pick(sim, amap)
                        else:
                            aid, _ = planner._ismcts.select_action(sim, rng)
                        elapsed = (time.perf_counter() - t0) * 1000
                        kind, index = planner._codec.resolve_action(sim, aid)
                        decisions.append({"turn": sim.turn, "remaining": sim.turns_remaining,
                                          "action": planner._codec.action_name(aid), "ms": elapsed})
                        sim.step(kind, index)
                    if sim.turns_remaining > 0:
                        raise AssertionError("Rollout exceeded 200 steps")
                    pair[method] = {"score": sim.score, "elapsed_seconds": time.perf_counter() - started,
                                    "decisions": decisions, "mean_decision_ms": statistics.mean(d["ms"] for d in decisions)}
                pair["score_delta"] = pair["upstream_ismcts"]["score"] - pair["ex_sort_key"]["score"]
                rollout_rows.append(pair)
                print(json.dumps({"seed": seed, "ex_score": pair["ex_sort_key"]["score"],
                                  "upstream_score": pair["upstream_ismcts"]["score"]}), flush=True)
            checked(worker, {"op": "reset_battle"})
            rewards = []
            for card_id in fixture["reward_ids"]:
                card = worker.db.get_card_by_id(card_id)
                rewards.append({"candidate_id": card_id, "card_id": card_id, "title": card["name"],
                                "desc": card["description"], "is_customized": False})
            ranked = checked(worker, {"op": "rank_cards", "candidates": rewards})
            files = [args.fixture, args.rules, ROOT / "tools/auto_gakumas_worker.py", ROOT / "agent/custom/card_rules.py",
                     ROOT / "assets/config/card_library.json", Path(__file__)]
            report = {"passed": True, "kind": "synthetic_offline_policy_comparison", "not_live_game": True,
                      "upstream_commit": bridge.UPSTREAM_COMMIT, "ex_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                      "file_hashes": {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
                      "upstream_manifest_sha256": hashlib.sha256((args.source / "source-provenance.json").read_bytes()).hexdigest(),
                      "budgets": {"ppo_episodes": args.episodes, "ismcts_simulations": args.simulations, "blas_threads": 1},
                      "initialization": initialized, "ex_first_choice": {"index": ex_choice, "name": obs["cards"][ex_choice]["name"]},
                      "training_summaries": [entry[3] for entry in planner._trained_policy_cache.values()],
                      "compiled_deck": compiled,
                      "cold_worker_decision": cold, "warm_worker_decisions": warm_results,
                      "warm_median_ms": statistics.median(r["elapsed_ms"] for r in warm_results),
                      "rollouts": rollout_rows, "reward_ranking": ranked,
                      "limits": ["Synthetic complete loadout and observations; no OCR or game inputs",
                                 "Rollout baseline runs EX sort_key only, not full EX automation, drinks, followups or acquisition",
                                 "Rollouts use upstream simulator and its synthesized HIF turn schedule for both policies",
                                 "Raw ISMCTS rollouts exclude additional live-planner post-search overrides",
                                 "Small held-out seed set does not establish a general scoring improvement"]}
            (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"passed": True, "report": str(args.output / 'report.json'),
                              "cold_ms": cold["elapsed_ms"], "warm_median_ms": report["warm_median_ms"],
                              "rollout_deltas": [r["score_delta"] for r in rollout_rows]}, ensure_ascii=False))
        finally:
            worker.close()


if __name__ == "__main__":
    main()
