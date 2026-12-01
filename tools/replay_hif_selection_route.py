"""Read a saved HIF qualifier frame with Maa 5.13; no device input."""

import argparse
import dataclasses
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--selected-box", type=int, nargs=4)
    parser.add_argument("--selected-name")
    parser.add_argument("--item-preview-dir", type=Path)
    parser.add_argument("--item-custom", action="store_true")
    parser.add_argument("--item-decoration", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    from auto_gakumas_frames import MaaOCR
    from maa import pipeline

    reader = MaaOCR(root / "assets/resource/base")
    sys.path.insert(0, str(root / "agent"))
    with patch("maa.agent.agent_server.AgentServer.custom_action", lambda _: lambda cls: cls), \
         patch("maa.agent.agent_server.AgentServer.custom_recognition", lambda _: lambda cls: cls):
        from custom.hif_selection_route import read_progress, read_activity_tiles, item_candidates, selected_option, selected_item, item_page
        from custom.hif import read_hif_events, read_hif_choices, read_outing_choices, outing_header, _ocr, read_hif_change, is_hif_change_source, read_hif_qualifier_result, read_hif_start, read_hif_qualifier_home_dialog
        from custom.produce.rewards import ProduceChooseRewardAuto
        from custom.owned_deck import drawer_info, page_rows
    image = np.asarray(Image.open(args.image).convert("RGB"))[:, :, ::-1].copy()
    if image.shape[1] != 720 or image.shape[0] not in (1279, 1280):
        raise ValueError("Replay requires an original 720-wide capture; no crop or resize")

    class Context:
        def run_recognition(self, name, pixels, pipeline_override=None):
            if pipeline_override:
                node = pipeline_override[name]
                saved = reader.resource.get_node_object(name)
                base = saved.recognition if saved else None
                kind = node.get("recognition", base.type if base else None)
                cls = getattr(pipeline, "J" + kind)
                fields = {field.name for field in dataclasses.fields(cls)}
                values = dataclasses.asdict(base.param) if base and kind == base.type else {}
                values.update({key: value for key, value in node.items() if key in fields})
                params = cls(**values)
            else:
                node = reader.resource.get_node_object(name).recognition
                kind, params = node.type, node.param
            return reader.tasker.post_recognition(kind, params, pixels).wait().get().nodes[0].recognition

    context = Context()
    context.tasker = SimpleNamespace(stopping=False)
    progress = read_progress(context, image)
    choices = read_hif_choices(context, image)
    outing = outing_header(context, image)
    template_rows = {}
    if outing:
        from custom.reco.options_fallback import TEMPLATES, STRICT_NODE
        for name, template in TEMPLATES.items():
            detail = context.run_recognition(STRICT_NODE, image, {STRICT_NODE: {"template": template, "threshold": .84}})
            template_rows[name] = [{"box": list(row.box), "score": float(row.score)} for row in detail.all_results]
    result = {
        "progress": dataclasses.asdict(progress) if progress else None,
        "qualifier_result": read_hif_qualifier_result(context, image),
        "qualifier_home_dialog": read_hif_qualifier_home_dialog(context, image),
        "hif_start": read_hif_start(context, image),
        "activities": read_activity_tiles(context, image),
        "items": item_candidates(context, image),
        "item_page": item_page(context, image),
        "selected_item": selected_item(context, image),
        "change_boxes": read_hif_change(context, image),
        "change_source": is_hif_change_source(context, image),
        "lessons": read_hif_events(context, image, "レッスン"),
        "choices": choices,
        "outing_header": outing,
        "outing": read_outing_choices(context, image) if outing else [],
        "outing_template_rows": template_rows,
        "selected_options": [i for i, row in enumerate(choices[1]) if selected_option(image, row)] if choices else [],
        "preview": [row.text for row in _ocr(context, image, [100, 515, 560, 135], [".*"])] if choices else [],
        "card_reward": bool(context.run_recognition('ProduceChooseCardRewardFlag', image).hit),
        "reward_entry": bool(context.run_recognition('ProduceChooseGetFlag', image).hit
                             or context.run_recognition('ProduceChooseSelectedCardFlag', image).hit),
        "reward_kind": ProduceChooseRewardAuto._reward_kind(context, image),
        "drink_skip": bool(context.run_recognition('ProduceChooseGetFlag', image, {
            'ProduceChooseGetFlag': {'expected': ['P.?ドリンクを受け取らないで次へ進みます']}}).hit),
        "inputs_sent": 0,
        "owned_total": drawer_info(context, image),
        "owned_rows": [len(row) for row in page_rows(context, image, read_names=False)] if drawer_info(context, image) else [],
    }
    if args.selected_box:
        class Capture:
            def wait(self): return self
            def get(self): return image
        clicks = []
        def record_click(x, y):
            clicks.append([x, y])
            return Capture()
        context.tasker.controller = SimpleNamespace(post_screencap=Capture, post_click=record_click)
        selected = {"box": args.selected_box, "name": args.selected_name,
                    "rarity": "SR", "extra_action": "no", "priority": 300}
        with patch("custom.policy_experiment.current", return_value=SimpleNamespace(controls_cards=True)):
            result["selection_result"] = ProduceChooseRewardAuto()._select(context, selected, "native replay", [selected])
        result["selection_clicks"] = clicks
    if args.item_preview_dir:
        from custom import hif_selection_route as route
        names = ('mascot-rabbit.png', 'mascot-robot.png', 'mascot-parrot.png') if args.item_custom else ('pouch-green.png', 'pouch-yellow.png', 'pouch-red.png')
        wanted = 'ロボ(黄)' if args.item_custom else 'ポーチ(黄)'
        if args.item_decoration:
            names = ('decoration-ribbon.png', 'decoration-flower.png', 'decoration-wing.png')
            wanted = '花ロボ(黄)'
        frames = [np.asarray(Image.open(args.item_preview_dir / name).convert('RGB'))[:, :, ::-1].copy() for name in names]
        current = [image]
        clicks = []
        class Ready:
            def wait(self): return self
            def get(self): return current[0]
        def item_click(x, y):
            clicks.append([x, y])
            if y == 858:
                current[0] = frames[{144: 0, 360: 1, 576: 2}[x]]
            else:
                assert [x, y] == [365, 1077]
                assert route.selected_item(context, current[0]) == (wanted, 1)
            return Ready()
        context.tasker.controller = SimpleNamespace(post_screencap=Ready, post_click=item_click)
        profile = json.loads(route.DEFAULT_PATH.read_text('utf-8'))
        profile['enabled'] = True
        with patch.object(route, 'active_profile', return_value=profile), patch.object(route.time, 'sleep'):
            result['item_action'] = route.ProduceHIFSelectionItemAuto().run(context, None)
        result['item_clicks'] = clicks
        assert result['item_action'] and clicks == [[144, 858], [360, 858], [576, 858], [360, 858], [365, 1077]]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
