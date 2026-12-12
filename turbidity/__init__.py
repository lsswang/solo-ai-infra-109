"""原水浊度稳健中心与波动诊断引擎 / 加药工艺审批台.

Public surface
--------------
Core engine (diagnosis side):
    Sample, DiagnosisEngine
    canonical_turbidity, significant_digits
High-precision reference math:
    robust_center_high_precision, robust_dispersion_high_precision
Dosing approval desk:
    DosingApprovalDesk
Convenience facade:
    Waterworks

See README.md for the full data contract and invariants.
"""

from .precision import (
    significant_digits,
    canonical_turbidity,
    robust_center_high_precision,
    robust_dispersion_high_precision,
)
from .engine import Sample, DiagnosisEngine, EngineMode, ShiftStats
from .approval import (
    DOSING_NORMAL,
    DOSING_ENHANCED,
    DOSING_BLOCKED,
    DOSING_INSUFFICIENT,
    WB_STABLE,
    WB_ALERT,
    WB_LOCKED,
    WB_INSUFFICIENT,
    DoseOrder,
    DosingApprovalDesk,
)
from .waterworks import Waterworks

__all__ = [
    "Sample",
    "DiagnosisEngine",
    "EngineMode",
    "ShiftStats",
    "canonical_turbidity",
    "significant_digits",
    "robust_center_high_precision",
    "robust_dispersion_high_precision",
    "DosingApprovalDesk",
    "DoseOrder",
    "DOSING_NORMAL",
    "DOSING_ENHANCED",
    "DOSING_BLOCKED",
    "DOSING_INSUFFICIENT",
    "WB_STABLE",
    "WB_ALERT",
    "WB_LOCKED",
    "WB_INSUFFICIENT",
    "Waterworks",
]
