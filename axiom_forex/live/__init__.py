"""Contracts and workflow for the attach-only LIVE workstation.

This package contains no alternate broker venue or automatic strategy. An
embedding can propose an order only through the explicit approval
and workflow-owned MT5 dispatch boundaries.
"""

from .approval import LiveApprovalDecision, LiveApprovalGate, LiveOrderIntent
from .instruments import CurrencyPairSpec, InstrumentStatus, QuantityUnit
from .workflow import ARM_CONFIRMATION_PHRASE, LiveExecutionWorkflow, ReadinessBlocker

__all__ = [
    "ARM_CONFIRMATION_PHRASE",
    "CurrencyPairSpec",
    "InstrumentStatus",
    "LiveApprovalDecision",
    "LiveApprovalGate",
    "LiveExecutionWorkflow",
    "LiveOrderIntent",
    "QuantityUnit",
    "ReadinessBlocker",
]
