"""The shared HIF task option selects an engine without changing EX defaults."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPTION = "出牌与选牌策略"


def read(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def test_engine_selector_is_shared_by_both_hif_types_and_both_game_languages():
    task = read("assets/tasks/produce.json")
    options = task["option"]
    cases = {case["name"]: case for case in options["培育难度"]["cases"]}
    assert cases["HIF"]["option"] == ["「HIF」类型"]
    assert all(OPTION not in cases[name]["option"] for name in ("初", "NIA"))
    assert {case["name"] for case in options["「HIF」类型"]["cases"]} == {"选拔", "本战"}
    assert all(OPTION not in case.get("option", []) for case in options["「HIF」类型"]["cases"])
    translated = read("assets/tasks/produce_cn.json")
    for document in (task, translated):
        assert document["task"][0]["entry"] == "Produce"
        assert "培育难度" in document["task"][0]["option"]
        names = document["task"][0]["option"]
        assert names[names.index("跟随老师的建议") - 1] == OPTION
        assert names.count(OPTION) == 1
    assert "培育难度" not in translated["option"]
    assert OPTION not in translated["option"]


def test_default_ex_and_experiment_write_only_the_engine_parameter():
    selector = read("assets/tasks/produce.json")["option"][OPTION]
    assert selector["type"] == "select"
    assert selector["default_case"] == "EX"
    assert [(case["name"], case["pipeline_override"]) for case in selector["cases"]] == [
        ("EX", {"Produce": {"custom_action_param": {"policy_engine": "ex"}}}),
        ("auto-gakumas", {"Produce": {"custom_action_param": {"policy_engine": "auto_gakumas"}}}),
    ]
    pipeline = read("assets/resource/base/pipeline/Produce.json")
    assert pipeline["Produce"]["action"]["param"]["custom_action"] == "ProduceLoadCardLists"


def test_selector_labels_and_description_exist_in_all_four_languages():
    selector = read("assets/tasks/produce.json")["option"][OPTION]
    references = [selector["label"], selector["description"], *(case["label"] for case in selector["cases"])]
    for language in ("zh-CN", "zh-Hant", "ja-JP", "en-US"):
        labels = read(f"assets/lang/{language}.json")
        assert all(reference.startswith("$") and labels.get(reference[1:]) for reference in references)
    assert read("assets/lang/zh-CN.json")["EX"] == "EX"
    assert read("assets/lang/zh-CN.json")["auto-gakumas（实验）"] == "auto-gakumas（实验）"


def test_native_status_translations_preserve_path_placeholder():
    keys = [
        "auto-gakumas 配置状态",
        "尚未配置 auto-gakumas。请按实验说明运行安装器，生成策略配置。",
        "auto-gakumas 配置无法读取，请检查 config/policy_experiment.json。",
        "auto-gakumas 的 {0} 路径未就绪，请检查 config/policy_experiment.json。",
        "配置路径已确认。开始时核对当前编队与场景。",
        "已连接 auto-gakumas。HIF 本战开始后自动读取牌组、回忆和战斗状态。",
        "重新检查", "策略脚本", "源码目录", "编队文件",
    ]
    native = read("native-ui/MFAAvalonia/Assets/Localization/ExTranslations.json")
    for language in ("zh-CN", "zh-Hant", "ja-JP", "en-US"):
        labels = read(f"assets/lang/{language}.json")
        assert all(labels.get(key) for key in keys)
        assert labels[keys[3]].count("{0}") == 1
        if language != "zh-CN":
            index = ("en-US", "ja-JP", "zh-Hant").index(language)
            assert all(native[key][index] == labels[key] for key in keys)
