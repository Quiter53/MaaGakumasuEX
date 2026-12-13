"""Kanae's playable scenario, localized card choices and work icons."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from custom.produce.lifecycle import ProduceLoadCardLists, _kanae_unavailable

ASSETS = Path(__file__).resolve().parents[1] / "assets"


def read(name):
    return json.loads((ASSETS / name).read_text("utf-8"))


@pytest.mark.parametrize("file, suffix, idol", [("produce", "", "氷渡香名江"), ("produce_cn", "-zh_CN", "冰渡香名江")])
def test_kanae_card_menu(file, suffix, idol):
    options = read(f"tasks/{file}.json")["option"]
    pick = options["培育偶像" + suffix]
    [entry] = [row for row in pick["cases"] if row["name"] == idol]
    menu = options[entry["option"][0]]
    assert menu["default_case"] == menu["cases"][0]["name"]
    catalog = read("data/idols_cards.json")
    for tier, case in zip(("SSR", "SR", "R"), menu["cases"][:-1], strict=True):
        [card] = [r for r in catalog[tier] if r["偶像中文"] == "冰渡香名江"]
        song = card["歌曲中文" if suffix else "歌曲名称"]
        override = case["pipeline_override"]
        assert override["ProduceChooseIdol"]["custom_recognition_param"] == {"idol_name": idol, "song_name": song}
        assert override["ProduceChooseNIAEventFlag"]["custom_action_param"] == {"first": "Vi", "second": "Vo", "effect": card["推荐效果"]}
    custom, first = (options[key] for key in menu["cases"][-1]["option"])
    assert custom["pipeline_override"]["ProduceChooseIdol"]["custom_recognition_param"]["idol_name"] == idol
    assert first["default_case"] == "Vi"
    for path in (ASSETS / "lang").glob("*.json"):
        labels = json.loads(path.read_text("utf-8"))
        assert labels[menu["label"][1:]] and labels["冰渡香名江"]


@pytest.mark.parametrize("key, target", [("迷你演唱会Idol", "WorkChooseShow"), ("直播活动Idol", "WorkChooseLive")])
def test_kanae_work_portrait(key, target):
    choices = read("interface.json")["option"][key]["cases"]
    [case] = [c for c in choices if c["name"] == "冰渡香名江"]
    override = case["pipeline_override"][target]
    assert override["custom_recognition"] == "WorkChooseIdol"
    path = override["custom_recognition_param"]["idol"]
    assert path == "idols/hiwatari_kanae.png"
    assert (ASSETS / "resource/base/image" / path).is_file()


@pytest.mark.parametrize("idol", ["氷渡香名江", "冰渡香名江"])
@pytest.mark.parametrize("scenario", ["hif", "nia"])
def test_kanae_unavailable_before_start(idol, scenario):
    ctx = Mock()
    nodes = {
        "ProduceChooseIdol": {"recognition": {"param": {"custom_recognition_param": json.dumps({"idol_name": idol})}}},
        "ProduceChooseScenario": {"recognition": {"param": {"template": [f"produce/produce_mainpage_{scenario}.png"]}}},
    }
    ctx.get_node_data.side_effect = nodes.get
    assert not ProduceLoadCardLists().run(ctx, None)
    ctx.tasker.post_stop.assert_called_once()
    ctx.tasker.controller.post_click.assert_not_called()
    nodes["ProduceSkipPreparation"] = {"enabled": True}
    assert not _kanae_unavailable(ctx)
    nodes["ProduceSkipPreparation"] = {"enabled": False}
    nodes["ProduceChooseDifficulty"] = {"next": [{"name": "ProduceChooseIdolNext"}]}
    assert not _kanae_unavailable(ctx)
    nodes.pop("ProduceChooseDifficulty")
    nodes["ProduceChooseScenario"]["recognition"]["param"]["template"] = ["produce/produce_mainpage_hajime.png"]
    assert not _kanae_unavailable(ctx)
    nodes["ProduceChooseScenario"]["recognition"]["param"]["template"] = ["produce/produce_mainpage_hif.png"]
    nodes["ProduceChooseIdol"]["recognition"]["param"]["custom_recognition_param"] = {"idol_name": "雨夜燕", "song_name": "Campus mode!!"}
    assert not _kanae_unavailable(ctx)
