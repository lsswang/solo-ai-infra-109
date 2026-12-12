"""水厂门面: 把诊断端与审批台串成端到端流程.

``publish`` 在诊断完成后递增发布序号, 并把该班次的稳健水位/波动幅度连同
序号推送到审批台, 返回新批件 (或 None 表示停留原态).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Dict, Iterable, Optional

from .approval import DosingApprovalDesk, DoseOrder
from .engine import DiagnosisEngine, EngineMode, Sample, ShiftStats
from .precision import (
    robust_center_high_precision,
    robust_dispersion_high_precision,
    significant_digits,
)


class Waterworks:
    """诊断 + 审批一体化门面."""

    def __init__(
        self,
        mode: EngineMode = EngineMode.INDEXED,
        desk: Optional[DosingApprovalDesk] = None,
    ) -> None:
        self.engine = DiagnosisEngine(mode=mode)
        self.desk = desk or DosingApprovalDesk()
        self._issue_seq: Dict[str, int] = {}

    # -- 采样吸收 --------------------------------------------------------
    def ingest(self, sample: Sample) -> bool:
        return self.engine.ingest(sample)

    def ingest_many(self, samples: Iterable[Sample]) -> int:
        return self.engine.ingest_many(samples)

    # -- 诊断 ------------------------------------------------------------
    def diagnose(self, shift: str) -> ShiftStats:
        return self.engine.shift_stats(shift)

    # -- 发布 -> 审批 ----------------------------------------------------
    def publish(
        self,
        shift: str,
        station: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Optional[DoseOrder]:
        """诊断后发布到审批台. 班次空则抛 KeyError."""
        stats = self.engine.shift_stats(shift)
        station = station or shift
        seq = self._issue_seq.get(shift, 0) + 1
        self._issue_seq[shift] = seq
        return self.desk.consider(
            station,
            stats.center,
            stats.dispersion,
            issue_seq=seq,
            now=now,
        )

    def current_issue_seq(self, shift: str) -> Optional[int]:
        return self._issue_seq.get(shift)

    # -- 高精对账 --------------------------------------------------------
    def reconcile(self, shift: str, digits: int = 9) -> Dict[str, object]:
        """用独立高精路径重算并比对实时引擎, 返回有效数字对齐的结果."""
        store = self.engine._stores[shift]
        if self.engine.mode is EngineMode.INDEXED:
            ticks = store.as_list()
        else:
            ticks = store.sorted_values()
        values = [Decimal(t) * Decimal("0.000001") for t in ticks]
        ref_center = robust_center_high_precision(values)
        ref_disp = robust_dispersion_high_precision(values)
        live = self.engine.shift_stats(shift)
        return {
            "live_center": live.center,
            "live_dispersion": live.dispersion,
            "hp_center": ref_center,
            "hp_dispersion": ref_disp,
            "center_sig": significant_digits(ref_center, digits),
            "dispersion_sig": significant_digits(ref_disp, digits),
            "live_center_sig": significant_digits(live.center, digits),
            "live_dispersion_sig": significant_digits(live.dispersion, digits),
            "center_match": significant_digits(ref_center, digits)
            == significant_digits(live.center, digits),
            "dispersion_match": significant_digits(ref_disp, digits)
            == significant_digits(live.dispersion, digits),
        }
