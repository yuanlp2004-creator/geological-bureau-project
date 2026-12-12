import pytest

from backend.modules.acquisition.execution import (
    AttemptAction,
    StepAction,
    capture_completed,
    countdown_tick,
    frame_received,
    plan_step,
    resolve_attempt,
    serial_countdown_finished,
)
from backend.modules.acquisition.values import AcquisitionError


@pytest.mark.parametrize(
    ('status', 'serial', 'single_repeat', 'pre_seconds', 'action'),
    [
        ('countdown', False, False, 0, StepAction.TICK_COUNTDOWN),
        ('countdown', True, False, 0, StepAction.READ_SERIAL),
        ('pre_excitation', False, False, 1, StepAction.FINISH_PRE_EXCITATION),
        ('pre_excitation', False, False, 0, StepAction.READ_INITIAL_SIMULATION),
        ('pre_excitation', True, False, 1, StepAction.READ_SERIAL),
        ('burn', False, False, 0, StepAction.READ_SIMULATION),
        ('dark', True, False, 0, StepAction.READ_SERIAL),
        ('between_repeats', False, False, 0, StepAction.START_REPEAT),
        ('between_repeats', False, True, 0, StepAction.WAIT_FOR_REPEAT),
        ('between_repeats', True, False, 0, StepAction.WAIT_FOR_REPEAT),
    ],
)
def test_poll_action_depends_on_state_and_capture_mode(status, serial, single_repeat, pre_seconds, action):
    assert plan_step(status, serial=serial, single_repeat=single_repeat, pre_excitation_seconds=pre_seconds) is action


@pytest.mark.parametrize('status', ['draft', 'paused', 'stopping', 'stopped', 'failed', 'completed'])
def test_non_collecting_states_cannot_advance_from_poll(status):
    with pytest.raises(AcquisitionError) as error:
        plan_step(status, serial=False, single_repeat=False, pre_excitation_seconds=0)
    assert error.value.code == 'acquisition_task_not_running'
    assert error.value.details == {'status': status}


def test_countdown_advances_only_after_simulator_tick_or_serial_completion():
    assert countdown_tick(1, 0.25) == ('countdown', .75)
    assert countdown_tick(.25, .5) == ('pre_excitation', 0)
    assert not serial_countdown_finished('countdown', 'turning')
    assert not serial_countdown_finished('countdown', 'countdown')
    assert serial_countdown_finished('countdown', 'pre_excitation')
    assert not serial_countdown_finished('pre_excitation', 'burn')


def test_frame_counts_finish_the_attempt_before_turn_or_repeat_advancement():
    assert frame_received('burn', burn_captured=0, dark_captured=0, burn_count=2, dark_count=1) == (1, 0, 'burn')
    assert frame_received('burn', burn_captured=1, dark_captured=0, burn_count=2, dark_count=1) == (2, 0, 'dark')
    assert frame_received('dark', burn_captured=2, dark_captured=0, burn_count=2, dark_count=1) == (2, 1, None)
    assert frame_received('burn', burn_captured=1, dark_captured=0, burn_count=2, dark_count=0) == (2, 0, None)

    assert capture_completed(more_turns=True, single_turn=True, completed_repeats=1, repeat_count=1) == 'paused'
    assert capture_completed(more_turns=True, single_turn=False, completed_repeats=1, repeat_count=1) == 'burn'
    assert capture_completed(more_turns=False, single_turn=False, completed_repeats=1, repeat_count=2) == 'between_repeats'
    assert capture_completed(more_turns=False, single_turn=False, completed_repeats=2, repeat_count=2) == 'completed'


@pytest.mark.parametrize(
    ('complete', 'damaged', 'has_anomalies', 'policy', 'limit', 'retries', 'can_restart', 'action'),
    [
        (True, False, False, 'stop', 1, 0, False, AttemptAction.ACCEPT),
        (True, False, True, 'warn', 0, 0, False, AttemptAction.WARN),
        (True, False, True, 'warn', 1, 0, True, AttemptAction.RETRY),
        (False, True, True, 'manual', 1, 0, True, AttemptAction.RETRY),
        (False, True, True, 'manual', 1, 1, True, AttemptAction.MANUAL),
        (False, True, True, 'manual', 1, 0, False, AttemptAction.STOP),
        (True, False, True, 'stop', 1, 1, True, AttemptAction.STOP),
        (False, True, True, 'warn', 0, 0, True, AttemptAction.FAIL),
        (False, False, True, 'warn', 0, 0, True, AttemptAction.STOP),
    ],
)
def test_attempt_decision_respects_completeness_retry_limit_and_stop(
    complete, damaged, has_anomalies, policy, limit, retries, can_restart, action,
):
    assert resolve_attempt(complete=complete, damaged=damaged, has_anomalies=has_anomalies, policy=policy,
                           limit=limit, retries=retries, can_restart=can_restart) is action
