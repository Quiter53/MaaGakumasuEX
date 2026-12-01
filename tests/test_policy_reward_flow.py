"""External reward decisions reuse the verified EX refresh transaction."""
from contextlib import ExitStack
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from custom.produce.rewards import ProduceChooseRewardAuto
from custom.produce import shared


@pytest.mark.parametrize('after,expected_remaining', [(3, 3), (4, 0), (None, 0)])
def test_external_reroll_observes_counter_before_another_decision(after, expected_remaining):
    shared._reset_produce_card_run_state()
    shared._REWARD_BUDGETS['refresh'].observe(4)
    shared._REWARD_BUDGETS['remove'].observe(0)
    frame = object()
    controller = Mock()
    controller.post_screencap.return_value.wait.return_value.get.return_value = frame
    context = NS(tasker=NS(stopping=False, controller=controller))
    cards = [dict(name='card'+str(i), name_key='card'+str(i), rarity='SSR', extra_action='yes',
                  priority=100, name_confidence=1, label='cards', detector_score=1,
                  box=[100+i*150, 800, 120, 120]) for i in range(3)]
    experiment = NS(controls_cards=True, continuous=True, strict=True, stop=Mock(),
                    choose=Mock(side_effect=[{'policy_action': 'reroll'}, cards[1]]))
    action = ProduceChooseRewardAuto()
    lists = {key: {'enabled': False, 'cards': []} for key in ('blacklist', 'whitelist')}
    with ExitStack() as stack:
        for name, value in [('_reward_kind', 'card'), ('_wait_for_stable_cards', (frame, cards)),
                            ('_sync_reward_action_counts', {'remove': 0, 'refresh': 4}),
                            ('_stable_action_counts', {'remove': 0, 'refresh': after}), ('_reward_overlay', False)]:
            stack.enter_context(patch.object(action, name, return_value=value))
        select = stack.enter_context(patch.object(action, '_select', return_value=True))
        stack.enter_context(patch.object(shared, '_load_card_lists', return_value=lists))
        stack.enter_context(patch.object(shared, '_detect_disconnect_screen', return_value=False))
        stack.enter_context(patch('custom.policy_experiment.current', return_value=experiment))
        stack.enter_context(patch('custom.hif_selection_route.active_profile', return_value={'enabled': True}))
        stack.enter_context(patch('custom.hif_selection_route._state', return_value={'day': 3}))
        stack.enter_context(patch('custom.produce.rewards.time.sleep'))
        assert action.run(context, None)
    controller.post_click.assert_called_once_with(*action.REFRESH_BUTTON)
    assert experiment.choose.call_args_list[0].kwargs['reward_controls']['reroll_remaining'] == 4
    assert experiment.choose.call_args_list[1].kwargs['reward_controls']['reroll_remaining'] == expected_remaining
    assert select.call_args.args[1] is cards[1]
    experiment.stop.assert_not_called()
