"""状态机全路径：合法链、所有非法对、自环、未知状态、重复 move。"""

from __future__ import annotations

from enum import Enum

import pytest

from bridge.core import InvalidTransition, StateMachine
from bridge.services.outbox import TRANSITIONS, SendState


def _sm() -> StateMachine:
    return StateMachine(TRANSITIONS, SendState.PENDING)


class TestLegalPaths:
    def test_full_send_chain(self):
        sm = _sm()
        sm.move(SendState.CLAIMED)
        sm.move(SendState.TYPING)
        sm.move(SendState.SUBMITTED)
        sm.move(SendState.CONFIRMED)
        assert sm.state is SendState.CONFIRMED

    def test_short_circuit_confirmed(self):
        """M2 的 driver 一步到位：CLAIMED 直接 CONFIRMED。"""
        sm = _sm()
        sm.move(SendState.CLAIMED)
        sm.move(SendState.CONFIRMED)
        assert sm.state is SendState.CONFIRMED

    def test_draft_dirty_path(self):
        for target in (SendState.DRAFT_DIRTY, SendState.FAILED):
            sm = _sm()
            sm.move(SendState.CLAIMED)
            sm.move(target)
            assert sm.state is target

    def test_unconfirmed_path(self):
        sm = _sm()
        sm.move(SendState.CLAIMED)
        sm.move(SendState.TYPING)
        sm.move(SendState.SUBMITTED)
        sm.move(SendState.UNCONFIRMED)
        assert sm.state is SendState.UNCONFIRMED


class TestIllegalPaths:
    def test_all_illegal_pairs_raise(self):
        """遍历所有 (from, to) 组合，不在表里的必须抛。"""
        all_states = list(SendState)
        for start in all_states:
            for target in all_states:
                sm = StateMachine(TRANSITIONS, start)
                allowed = target in TRANSITIONS.get(start, frozenset())
                if allowed:
                    sm.move(target)  # 不该抛
                else:
                    with pytest.raises(InvalidTransition):
                        sm.move(target)

    def test_self_loop_illegal(self):
        sm = _sm()
        with pytest.raises(InvalidTransition):
            sm.move(SendState.PENDING)

    def test_terminal_states_have_no_exit(self):
        for terminal in (SendState.CONFIRMED, SendState.UNCONFIRMED,
                         SendState.DRAFT_DIRTY, SendState.FAILED):
            assert not TRANSITIONS.get(terminal), f"{terminal} 不该有出口"

    def test_unknown_state_raises(self):
        class Weird(Enum):
            X = "x"

        sm = _sm()
        with pytest.raises(InvalidTransition):
            sm.move(Weird.X)
