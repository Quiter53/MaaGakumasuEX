"""Shop capacity comes from occupied slots plus the current full control."""

import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
from custom.produce.shop import ProduceHIFIntervalShoppingAuto, ProduceShoppingAuto
from custom.shop import TARGET_DRINK_NAMES, choose_discard, owned_targets_complete


def context(capacity=None):
    ctx = Mock()
    ctx.tasker.stopping = False
    nodes = {"ProduceShoppingFlag": {"attach": {"automatic_visit": {"drink_capacity": capacity}}}}
    ctx.get_node_data.side_effect = lambda name: nodes.get(name, {})
    ctx.override_pipeline.side_effect = lambda update: nodes.update(update)
    ctx.run_recognition.return_value = SimpleNamespace(hit=False)
    ctx.tasker.controller.post_screencap.return_value.wait.return_value.get.return_value = np.zeros((1280, 720, 3), np.uint8)
    return ctx


def owned(*ids):
    return {
        i: {"id": key, "name": TARGET_DRINK_NAMES[key] if key else "初星水", "verified": True}
        for i, key in enumerate(ids)
    }


class ShopDrinkCapacityTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch("time.sleep"))
        self.stack.enter_context(patch("custom.produce.shared._detect_disconnect_screen", return_value=False))

    def read_capacity(self, ctx, slots, markers):
        ctx.run_recognition.side_effect = [SimpleNamespace(hit=value) for value in markers]
        with patch("custom.shop.shop_occupied", side_effect=slots):
            return ProduceShoppingAuto()._drink_inventory_full(ctx, None)

    def test_three_without_full_marker_does_not_learn_capacity(self):
        ctx = context()
        self.assertFalse(self.read_capacity(ctx, [{0, 1, 2}] * 2, [False] * 2))
        self.assertIsNone(ProduceShoppingAuto._visit_state(ctx)["drink_capacity"])

    def test_full_marker_and_three_occupied_learn_three(self):
        ctx = context()
        self.assertTrue(self.read_capacity(ctx, [{0, 1, 2}] * 2, [True] * 2))
        self.assertEqual(3, ProduceShoppingAuto._visit_state(ctx)["drink_capacity"])

    def test_both_marker_and_occupancy_must_be_stable(self):
        ctx = context()
        self.assertTrue(self.read_capacity(ctx, [{0, 1, 2}] * 3, [False, True, True]))
        self.assertEqual(3, ProduceShoppingAuto._visit_state(ctx)["drink_capacity"])

    def test_incomplete_full_occupancy_does_not_invent_slots(self):
        ctx = context()
        self.assertIsNone(self.read_capacity(ctx, [{0, 1}] * 2, [True] * 2))
        self.assertIsNone(ProduceShoppingAuto._visit_state(ctx)["drink_capacity"])

    def test_four_actual_bottles_correct_prior_three_capacity(self):
        ctx = context(3)
        self.assertTrue(self.read_capacity(ctx, [{0, 1, 2, 3}] * 2, [False] * 2))
        self.assertEqual(4, ProduceShoppingAuto._visit_state(ctx)["drink_capacity"])

    def test_full_marker_cannot_downgrade_four_capacity_after_missed_slot(self):
        ctx = context()
        self.assertTrue(self.read_capacity(ctx, [{0, 1, 2, 3}] * 2, [False] * 2))
        self.assertIsNone(self.read_capacity(ctx, [{0, 1, 2}] * 2, [True] * 2))
        self.assertEqual(4, ProduceShoppingAuto._visit_state(ctx)["drink_capacity"])
        self.assertTrue(self.read_capacity(ctx, [{0, 1, 2, 3}] * 2, [True] * 2))
        ctx.tasker.controller.post_click.assert_not_called()

    def test_four_capacity_keeps_valid_three_bottle_free_space(self):
        ctx = context(4)
        self.assertFalse(self.read_capacity(ctx, [{0, 1, 2}] * 2, [False] * 2))
        self.assertEqual(4, ProduceShoppingAuto._visit_state(ctx)["drink_capacity"])

    def test_confirmed_three_capacity_recognizes_space_after_discard(self):
        ctx = context(3)
        self.assertFalse(self.read_capacity(ctx, [{0, 1}] * 2, [False] * 2))
        self.assertEqual(3, ProduceShoppingAuto._visit_state(ctx)["drink_capacity"])

    def test_visit_reset_discards_learned_capacity(self):
        ctx = context(3)
        ProduceShoppingAuto._reset_visit(ctx)
        self.assertIsNone(ProduceShoppingAuto._visit_state(ctx)["drink_capacity"])
        self.assertFalse(self.read_capacity(ctx, [{0, 1, 2}] * 2, [False] * 2))

    def test_three_slot_replacement_requires_known_capacity_and_names(self):
        bottles = owned("429282", "767772", None)
        self.assertIsNone(choose_discard(bottles, "235611"))
        self.assertEqual(2, choose_discard(bottles, "235611", capacity=3, non_target_only=True))
        bottles[2]["verified"] = False
        self.assertIsNone(choose_discard(bottles, "235611", capacity=3, non_target_only=True))
        targets = owned("429282", "767772", "235611")
        self.assertTrue(owned_targets_complete(targets, capacity=3))
        self.assertIsNone(choose_discard(targets, "679991", capacity=3, non_target_only=True))

    def test_three_slot_discard_checks_two_remaining_instead_of_three(self):
        ctx = context(3)
        action = ProduceShoppingAuto()
        action._owned_drinks = owned(None, "767772", "235611")
        invoice = {"name": "初星水", "yes": [488, 1138, 66, 37], "no": [191, 1139, 92, 35]}
        with patch("custom.shop.owned_throw_box", return_value=[570, 920, 67, 29]), \
             patch("custom.shop.read_discard_confirmation", side_effect=[invoice, invoice, None, None]), \
             patch("custom.shop.shop_occupied", side_effect=[{0, 1, 2}, {0, 1}, {0, 1}]):
            self.assertTrue(action._make_drink_space(ctx, "429282", non_target_only=True))
        self.assertEqual(3, ctx.tasker.controller.post_click.call_count)

    def test_changed_inventory_prevents_discard_click(self):
        ctx = context(3)
        action = ProduceShoppingAuto()
        action._owned_drinks = owned(None, "767772", "235611")
        with patch("custom.shop.shop_occupied", return_value={0, 1}):
            self.assertFalse(action._make_drink_space(ctx, "429282", non_target_only=True))
        ctx.tasker.controller.post_click.assert_not_called()

    def test_purchase_learns_three_from_verified_full_control_without_buy_click(self):
        ctx = context()
        ctx.run_recognition.return_value = SimpleNamespace(hit=True)
        action = ProduceShoppingAuto()
        with patch.object(action, "_recognize_points", return_value=100), \
             patch.object(action, "_comment_bubble_present", return_value=False), \
             patch("custom.shop.selected_drink_matches", return_value=True), \
             patch("custom.shop.shop_occupied", return_value={0, 1, 2}):
            self.assertEqual("full", action._purchase(ctx, [220, 670, 126, 126], "target",
                is_drink=True, drink_id="429282", expected_price=75))
        self.assertEqual(3, action._visit_state(ctx)["drink_capacity"])
        ctx.tasker.controller.post_click.assert_called_once_with(283, 733)

    def run_full_retry(self, interval, after_retry):
        ctx = context()
        image = ctx.tasker.controller.post_screencap().wait().get()
        action = ProduceHIFIntervalShoppingAuto() if interval else ProduceShoppingAuto()
        product = {"id": "429282", "name": TARGET_DRINK_NAMES["429282"], "price": 75, "box": [374, 690, 126, 126]}
        events = []
        def purchase(*args, **kwargs):
            events.append("purchase")
            action._visit_state(ctx, drink_capacity=3)
            return "full" if events.count("purchase") == 1 else after_retry
        def discard(*args, **kwargs):
            events.append("discard")
            return True
        with ExitStack() as stack:
            stack.enter_context(patch("custom.shop.read_interval_health", return_value=(80, 80)))
            stack.enter_context(patch("custom.produce.shared._load_card_lists", return_value={
                key: {"enabled": False, "cards": []} for key in ("blacklist", "whitelist")}))
            stack.enter_context(patch("custom.shop.is_interval_shop", return_value=False))
            stack.enter_context(patch("custom.shop.read_refresh", return_value=None))
            for name, value in (("_is_shop_scene", True), ("_wait_shop_ready", image), ("_dismiss_comment_bubble", True),
                                ("_find_shop_delete_entry", None), ("_recognize_points", 330), ("_recognize_shop_cards", []),
                                ("_read_owned_drinks", owned(None, "767772", "235611")), ("_reenter_shop", True)):
                stack.enter_context(patch.object(action, name, return_value=value))
            stack.enter_context(patch.object(action, "_recognize_drinks", side_effect=lambda *_:
                [product] if events.count("purchase") < 2 else []))
            stack.enter_context(patch.object(action, "_purchase", side_effect=purchase))
            make_space = stack.enter_context(patch.object(action, "_make_drink_space", side_effect=discard))
            states = iter([False, True, False, True])
            stack.enter_context(patch.object(action, "_drink_inventory_full", side_effect=lambda *_: next(states, True)))
            self.assertTrue(action.run(ctx, SimpleNamespace()))
        self.assertEqual(["purchase", "discard", "purchase"], events)
        make_space.assert_called_once_with(ctx, "429282", non_target_only=True)

    def test_both_shop_loops_retry_after_first_actual_full_response(self):
        for interval in (False, True):
            with self.subTest(interval=interval):
                self.run_full_retry(interval, "bought")

    def test_both_shop_loops_stop_if_full_response_repeats(self):
        for interval in (False, True):
            with self.subTest(interval=interval):
                self.run_full_retry(interval, "full")


if __name__ == "__main__":
    unittest.main()
