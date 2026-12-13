import sys
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from custom.hif import configure_hif_start_routes, read_hif_start, read_hif_resume


def result(text="プロデュース開始", box=(265, 1060, 200, 35), hit=True):
    return SimpleNamespace(hit=hit, filtered_results=[SimpleNamespace(text=text, box=box)])


class HIFStartTest(unittest.TestCase):
    def test_both_header_and_exact_start_button_are_required(self):
        context = Mock()
        context.run_recognition.side_effect = [result("開始確認"), result()]
        self.assertEqual([265, 1060, 200, 35], read_hif_start(context, None))
        context.run_recognition.side_effect = [result(hit=False)]
        self.assertIsNone(read_hif_start(context, None))
        context.run_recognition.side_effect = [result("開始確認"), result("プロデュース開始の説明")]
        self.assertIsNone(read_hif_start(context, None))
        context.run_recognition.side_effect = [result("開始確認"), result(box=(265, 650, 200, 35))]
        self.assertIsNone(read_hif_start(context, None))

    def test_qualifier_continuation_button_starts_main_event_only_as_exact_title(self):
        context = Mock()
        context.run_recognition.side_effect = [result("開始確認"), result("H.I.F本戦へ")]
        self.assertEqual([265, 1060, 200, 35], read_hif_start(context, None))
        context.run_recognition.side_effect = [result("開始確認"), result("H.I.F本戦への説明")]
        self.assertIsNone(read_hif_start(context, None))

    def test_qualifier_end_routes_through_home_and_existing_count_limit(self):
        base = json.loads((ROOT / 'assets/resource/base/pipeline/Produce.json').read_text('utf-8'))
        hif = json.loads((ROOT / 'assets/resource/base/pipeline/ProduceHIF.json').read_text('utf-8'))
        for name in ('ProduceLoop', 'ProduceEntry', 'ProduceFinished'):
            self.assertIn('ProduceHIFSelectionComplete', base[name]['next'])
        self.assertEqual('ProduceBackHome', hif['ProduceHIFSelectionComplete']['next'][-1])
        self.assertEqual(['ProduceLoop', 'ProduceComplete'], base['ProduceBackHome']['next'][-2:])

    def test_hif_routes_survive_skip_idol_and_preserve_item_settings(self):
        nodes = {
            "ProduceEntryFlag": {"next": "ProduceEntryHIF"},
            "ProduceLoop": {"next": ["[JumpBack]ProduceDisconnectError", "ProduceSkipPreparation", "ProduceHomeFlag"]},
            "ProduceChooseDifficulty": {"next": ["ProduceLackAP", "ProduceChooseIdolNext"]},
            "ProduceChooseIdolNext": {"next": ["ProduceChooseSupport"]},
        }
        context = Mock()
        context.get_node_data.side_effect = lambda name: nodes.get(name, {})
        self.assertTrue(configure_hif_start_routes(context))
        updates = context.override_pipeline.call_args.args[0]
        self.assertEqual(["ProduceHIFBeginFlag", "ProduceLackAP", "ProduceChooseIdolNext"], updates["ProduceChooseDifficulty"]["next"])
        self.assertEqual(["ProduceHIFBeginFlag", "ProduceChooseSupport"], updates["ProduceChooseIdolNext"]["next"])
        loop = updates["ProduceLoop"]["next"]
        self.assertEqual("[JumpBack]ProduceDisconnectError", loop[0])
        self.assertLess(loop.index("ProduceHomeFlag"), loop.index("ProduceSkipPreparation"))
        self.assertNotIn("ProduceUseNote", updates)
        self.assertNotIn("ProduceUsePt", updates)
        self.assertNotIn("ProduceLoop", updates["ProduceLoop"]["next"])

    def test_normal_scenarios_do_not_change(self):
        for entry in ("ProduceEntry", "ProduceEntryNIA", None):
            context = Mock()
            context.get_node_data.return_value = {"next": entry} if entry else None
            self.assertFalse(configure_hif_start_routes(context))
            context.override_pipeline.assert_not_called()

    def test_framework_parsed_next_targets_are_supported(self):
        context = Mock()
        nodes = {"ProduceEntryFlag": {"next": [{"name": "ProduceEntryHIF", "jump_back": False, "anchor": False}]},
                 "ProduceLoop": {"next": [{"name": "ProduceDisconnectError", "jump_back": True, "anchor": False},
                                          {"name": "ProduceHomeFlag", "jump_back": False, "anchor": False}]}}
        context.get_node_data.side_effect = lambda name: nodes.get(name, {})
        self.assertTrue(configure_hif_start_routes(context))
        updates = context.override_pipeline.call_args.args[0]
        self.assertEqual(["[JumpBack]ProduceDisconnectError", "ProduceHIFBeginFlag", "ProduceHIFResumeFlag",
                          "ProduceHIFChooseIdolFlag", "ProduceHomeFlag"],
                         updates["ProduceLoop"]["next"])

    def test_hif_uses_saved_memory_selection_and_copies_the_requested_identity(self):
        identity = {"idol_name": "篠澤広", "song_name": "みちなるひろがる"}
        nodes = {
            "ProduceEntryFlag": {"next": "ProduceEntryHIF"},
            "ProduceChooseDifficulty": {"next": ["ProduceLackAP", "ProduceChooseIdolFlag"]},
            "ProduceChooseIdol": {"recognition": {"param": {"custom_recognition_param": identity}}},
        }
        context = Mock()
        context.get_node_data.side_effect = lambda name: nodes.get(name, {})
        self.assertTrue(configure_hif_start_routes(context))
        updates = context.override_pipeline.call_args.args[0]
        self.assertEqual(["ProduceHIFBeginFlag", "ProduceLackAP", "ProduceHIFChooseIdolFlag"],
                         updates["ProduceChooseDifficulty"]["next"])
        self.assertEqual(identity, updates["ProduceHIFChooseIdol"]["recognition"]["param"]["custom_recognition_param"])
        self.assertEqual(["ProduceHIFChooseIdol", "[JumpBack]ProduceHIFChooseNextIdol"],
                         updates["ProduceHIFChooseIdolFlag"]["next"][-2:])
        self.assertNotIn("ProduceChooseIdol", updates)
        self.assertNotIn("ProduceChooseIdolFlag", updates)

    def test_skip_idol_does_not_search_for_the_configured_card(self):
        nodes = {"ProduceEntryFlag": {"next": "ProduceEntryHIF"},
                 "ProduceChooseDifficulty": {"next": ["ProduceLackAP", "ProduceChooseIdolNext"]}}
        context = Mock()
        context.get_node_data.side_effect = lambda name: nodes.get(name, {})
        configure_hif_start_routes(context)
        updates = context.override_pipeline.call_args.args[0]
        self.assertEqual("ProduceChooseIdolNext", updates["ProduceHIFChooseIdolFlag"]["next"][-1])
        self.assertNotIn("ProduceHIFChooseIdol", updates["ProduceHIFChooseIdolFlag"]["next"])

    def test_hif_target_starts_confirmation_and_carousel_requires_the_same_page(self):
        data = json.loads((ROOT / "assets/resource/base/pipeline/ProduceHIF.json").read_text(encoding="utf-8"))
        self.assertEqual("ProduceHIFBeginFlag", data["ProduceHIFChooseIdol"]["next"][-1])
        self.assertEqual("ProduceHIFIdolSelection",
                         data["ProduceHIFChooseNextIdol"]["recognition"]["param"]["custom_recognition"])
        self.assertNotIn("ProduceChooseSupport", data["ProduceHIFChooseIdol"]["next"])

    def test_active_entry_cannot_reenter_preparation_on_a_stale_frame(self):
        data = json.loads((ROOT / "assets/resource/base/pipeline/ProduceHIF.json").read_text(encoding="utf-8"))
        self.assertNotIn("ProduceHIFBeginFlag", data["ProduceEntryHIF"]["next"])

    def test_resume_requires_a_cultivation_specific_match(self):
        context = Mock()
        context.run_recognition.return_value = SimpleNamespace(hit=False)
        self.assertIsNone(read_hif_resume(context, None))
        names = [call.args[0] for call in context.run_recognition.call_args_list]
        self.assertNotIn("ProduceButton", names)
        self.assertNotIn("ProduceEntryHIF", names)
        self.assertNotIn("Click_1", names)
        context.run_recognition.return_value = SimpleNamespace(hit=True, best_result=SimpleNamespace(box=[60, 920, 130, 160]))
        self.assertEqual([60, 920, 130, 160], read_hif_resume(context, None))

    def test_repeated_setup_does_not_duplicate_confirmation(self):
        context = Mock()
        nodes = {"ProduceEntryFlag": {"next": ["[JumpBack]ProduceDisconnectError", "ProduceEntryHIF"]}}
        context.get_node_data.side_effect = lambda name: nodes.get(name, {"next": ["ProduceHIFBeginFlag", "ProduceChooseSupport"]})
        configure_hif_start_routes(context)
        updates = context.override_pipeline.call_args.args[0]
        for name in ("ProduceLoop", "ProduceChooseDifficulty", "ProduceChooseIdolNext"):
            self.assertEqual(1, updates[name]["next"].count("ProduceHIFBeginFlag"))


if __name__ == "__main__":
    unittest.main()
