"""Maa 5.13 replay of a final evaluation after reconnect, with no game input.

Pass the original feedback PNG with --crop 2142 146 3006 1682 for the DMM
window. Only the surrounding home/resume controls are synthetic.
"""

import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "assets/resource/base"


def frame(path, crop=None):
    with Image.open(path) as source:
        image = source.convert("RGB")
        if crop:
            image = image.crop(crop).resize((720, 1280), Image.Resampling.LANCZOS)
        return np.asarray(image)[:, :, ::-1].copy()


def control(name, x, y):
    image = np.zeros((1280, 720, 3), dtype=np.uint8)
    template = frame(BASE / "image" / name)
    h, w = template.shape[:2]
    image[y:y+h, x:x+w] = template
    return image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--feedback", type=Path, required=True)
    parser.add_argument("--crop", type=int, nargs=4)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from maa.library import Library

    version = Library.version()
    from maa.controller import CustomController
    from maa.pipeline import JTemplateMatch
    from maa.resource import Resource
    from maa.tasker import Tasker
    from maa.toolkit import Toolkit

    args.output.parent.mkdir(parents=True, exist_ok=True)
    Toolkit.init_option(str(args.output.parent))
    result = frame(args.feedback, args.crop)
    assert result.shape[:2] in ((1280, 720), (1279, 720))
    ongoing = control("home_1.png", 217, 957)
    resume = control("produce/continue.png", 390, 1139)
    home = control("home.png", 235, 964)
    shots, clicks = [], []

    class Offline(CustomController):
        def connect(self):
            return True

        def request_uuid(self):
            return "offline-finished"

        def get_features(self):
            return 0

        def screencap(self):
            return shots[min(len(clicks), len(shots)-1)].copy()

        def click(self, x, y):
            clicks.append([x, y])
            if len(clicks) >= len(shots) or (x < 40 and y < 40):
                tasker.post_stop()
                return False
            return True

    controller = Offline()
    assert controller.post_connection().wait().succeeded
    resource = Resource()
    resource.use_cpu()
    assert resource.post_bundle(str(BASE)).wait().succeeded

    def register(kind):
        def named(name):
            def decorate(cls):
                assert getattr(resource, "register_custom_" + kind)(name, cls())
                return cls
            return decorate
        return named

    sys.path.insert(0, str(ROOT / "agent"))
    with patch("maa.agent.agent_server.AgentServer.custom_action", register("action")), \
         patch("maa.agent.agent_server.AgentServer.custom_recognition", register("recognition")):
        import custom  # noqa: F401

    tasker = Tasker()
    assert tasker.bind(resource, controller)
    params = resource.get_node_data("ProduceFinished")["recognition"]["param"]

    def detect(image):
        return tasker.post_recognition("TemplateMatch", JTemplateMatch(**params), image).wait().get().nodes[0].recognition

    match = detect(result)
    assert match.hit and match.best_result
    negatives = [
        "hif-main-inventory/home-negative.png",
        "hif-selection-route/qualifier-saved-main-entry.png",
        "hif-selection-route/qualifier-home-confirm.png",
        "hif-selection-route/reward-selected.png",
        "hif-selection-route/day2-lessons.png",
        "hif-drink-capacity/overflow-top.png",
        "hif-drink-reward/reward-four-slots-20261014.png",
    ]
    for name in negatives:
        assert not detect(frame(args.fixtures / name)).hit, name
    report = {"maa": version, "crop": args.crop, "box": list(match.best_result.box),
              "score": float(match.best_result.score), "negatives": negatives, "inputs_sent": 0, "cases": []}
    print("Final button", report["box"], report["score"], flush=True)
    options = json.loads((ROOT / "assets/tasks/produce.json").read_text("utf-8"))["option"]
    nia = next(case["pipeline_override"] for case in options["「NIA」难度"]["cases"] if case["name"] == "MASTER")
    for case in ("after_generation", "restart", "resume_home", "retry", "initial", "hif", "swallowed_click", "skip_preparation"):
        clicks.clear()
        shots[:] = [result, home]
        overrides = {**nia, "ProduceLoop": {"max_hit": 1}, "ProduceHomeFlag": {"action": {"type": "StopTask"}}}
        overrides["Click_1"] = {"action": {"type": "StopTask"}}
        if case in ("after_generation", "resume_home"):
            shots[:0] = [ongoing, resume]
        if case == "after_generation":
            # Inject the point at which the log first returned to home. Keep
            # the actual JumpBack, resume, scenario and settlement edges.
            overrides["ProduceLoop"]["next"] = ["ProduceGeneration"]
            overrides["ProduceGeneration"] = {"max_hit": 1, "recognition": {"type": "DirectHit"}, "action": {"type": "DoNothing"}}
        if case in ("retry", "initial", "hif"):
            overrides["ProduceLoop"]["next"] = ["ProduceDisconnectRetryResume"]
            overrides["ProduceEntryFlag"] = {"next": {"initial": "ProduceEntry", "hif": "ProduceEntryHIF"}.get(case, "ProduceEntryNIA")}
        if case == "skip_preparation":
            overrides["ProduceSkipPreparation"] = {"enabled": True}
        if case == "swallowed_click":
            shots.insert(0, result)
        job = tasker.post_task("Produce", overrides).wait()
        nodes = [node.name for node in job.get().nodes]
        print(case, nodes, clicks, flush=True)
        report["cases"].append({"case": case, "nodes": nodes, "simulated_clicks": clicks.copy()})
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        assert job.succeeded and nodes[-1] == "ProduceComplete" and "Click_1" not in nodes, case
        assert "ProduceSkipPreparation" not in nodes and "ProduceHomeFlag" not in nodes
        assert nodes.count("ProduceLoop") == nodes.count("ProduceBackHome") == 1
        assert nodes.index("ProduceLoop") < nodes.index("ProduceFinished") < nodes.index("ProduceBackHome")
        if case in ("after_generation", "resume_home"):
            assert "ProduceDisconnectResume" in nodes and "ProduceEntryNIA" in nodes
        count = 2 if case == "swallowed_click" else 1
        assert nodes.count("ProduceFinished") == count and len(clicks) == len(shots) - 1
        x, y, w, h = report["box"]
        assert all(x <= a < x + w and y <= b < y + h for a, b in clicks[-count:])


if __name__ == "__main__":
    main()
