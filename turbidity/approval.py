"""加药工艺审批台.

输入
----
* 诊断端发布的班次稳健水位 ``center``, 波动幅度 ``dispersion`` 与发布序号
  ``issue_seq``.
* 本台独管的排泥池检修闭锁态 ``dredge_locked`` 与絮凝剂药罐实时余量
  ``chemical_kg``.

判定 (阈值默认 center>28.0 或 dispersion>4.5 为浊度警报):

1. ``dredge_locked``      -> ``BLOCKED``      (闭锁暂缓)
2. ``chemical_kg < 500``  -> ``INSUFFICIENT`` (余料不足待补)
3. 浊度警报               -> ``ENHANCED``     (强化加药)
4. 否则                   -> ``NORMAL``       (常规投药)

安全闭锁/余料不足优先于投药强度判定: 二者先于"是否越线"短路, 但浊度警报
状态本身 (``water_blend``) 仍如实记录, 便于审计。相邻取水口互不影响 (状态
按 ``station`` 隔离)。

发布序号
--------
``issue_seq`` 单调。若来件序号 <= 该取水口已消费的最大发布序号, 视为"错读
旧发布序号", 停留在原态 (不重开批件, 返回 None). 受控并发问题由调用方串行
化; 台内对同班次亦做序号单调保护。

批件不可篡改
------------
每次实际出件都冻结一份 *签发当刻快照* (含全部输入/阈值/结论/序号/时间),
并附 SHA-256 签名。``DoseOrder`` 为 frozen 数据类, 快照为只读
``MappingProxyType``; 凭单号调阅永远返回签发当刻的同一不可变批件。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from types import MappingProxyType
from typing import Dict, Optional, Tuple

# 结论
DOSING_NORMAL = "NORMAL"            # 常规投药
DOSING_ENHANCED = "ENHANCED"        # 强化加药
DOSING_BLOCKED = "BLOCKED"          # 闭锁暂缓
DOSING_INSUFFICIENT = "INSUFFICIENT"  # 余料不足待补

# 水位/浊度状态
WB_STABLE = "STABLE"
WB_ALERT = "ALERT"
WB_LOCKED = "LOCKED"
WB_INSUFFICIENT = "INSUFFICIENT"

# 默认阈值
CENTER_ALERT_LIMIT = Decimal("28")
DISPERSION_ALERT_LIMIT = Decimal("4.5")
CHEMICAL_SAFETY_KG = Decimal("500")

# 已越线但被安全因素压制的结论 -> 对应 water_blend
_WATER_BLEND_BY_CONCLUSION = {
    DOSING_NORMAL: WB_STABLE,
    DOSING_ENHANCED: WB_ALERT,
    DOSING_BLOCKED: WB_LOCKED,
    DOSING_INSUFFICIENT: WB_INSUFFICIENT,
}


def _canonical_snapshot_bytes(snapshot: Dict) -> bytes:
    return json.dumps(
        snapshot, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")


@dataclass(frozen=True, eq=False)
class DoseOrder:
    """一张不可篡改的投药批件 (签发当刻快照 + 批复)."""

    order_id: str
    station: str
    conclusion: str
    reason: str
    issue_seq: int
    issued_at: str
    snapshot: MappingProxyType
    signature: str

    def as_dict(self) -> Dict:
        return {
            "order_id": self.order_id,
            "station": self.station,
            "conclusion": self.conclusion,
            "reason": self.reason,
            "issue_seq": self.issue_seq,
            "issued_at": self.issued_at,
            "snapshot": dict(self.snapshot),
            "signature": self.signature,
        }

    def __repr__(self) -> str:
        return (
            f"DoseOrder(order_id={self.order_id!r}, station={self.station!r}, "
            f"conclusion={self.conclusion!r}, issue_seq={self.issue_seq})"
        )


class DosingApprovalDesk:
    """加药工艺审批台."""

    def __init__(
        self,
        center_alert_limit: Decimal = CENTER_ALERT_LIMIT,
        dispersion_alert_limit: Decimal = DISPERSION_ALERT_LIMIT,
        chemical_safety_kg: Decimal = CHEMICAL_SAFETY_KG,
    ) -> None:
        self.center_alert_limit = Decimal(center_alert_limit)
        self.dispersion_alert_limit = Decimal(dispersion_alert_limit)
        self.chemical_safety_kg = Decimal(chemical_safety_kg)

        # 台独管工艺状态 (按取水口隔离).
        self._dredge_locked: Dict[str, bool] = {}
        self._chemical_kg: Dict[str, Decimal] = {}
        # 已消费的最大发布序号 (每口).
        self._last_issue_seq: Dict[str, int] = {}
        # 批件库 (单号 -> 不可变批件).
        self._orders: Dict[str, DoseOrder] = {}
        self._seq: int = 0

    # -- 工艺状态维护 (本台独管) -----------------------------------------
    def set_dredge_locked(self, station: str, locked: bool) -> None:
        self._dredge_locked[station] = bool(locked)

    def dredge_locked(self, station: str) -> bool:
        return self._dredge_locked.get(station, False)

    def set_chemical_kg(self, station: str, kg) -> None:
        self._chemical_kg[station] = Decimal(kg)

    def chemical_kg(self, station: str) -> Decimal:
        return self._chemical_kg.get(station, Decimal("Infinity"))

    def last_issue_seq(self, station: str) -> Optional[int]:
        return self._last_issue_seq.get(station)

    # -- 判定核心 --------------------------------------------------------
    def classify(
        self,
        station: str,
        center,
        dispersion,
    ) -> Tuple[str, str, str]:
        """返回 (conclusion, reason, water_blend). 纯函数, 不读/写序号."""
        center = Decimal(center)
        dispersion = Decimal(dispersion)
        alert = (
            center > self.center_alert_limit
            or dispersion > self.dispersion_alert_limit
        )
        blend = WB_ALERT if alert else WB_STABLE

        if self.dredge_locked(station):
            return DOSING_BLOCKED, "排泥池检修闭锁", blend
        if self.chemical_kg(station) < self.chemical_safety_kg:
            return DOSING_INSUFFICIENT, "絮凝剂余量低于安全线", blend
        if alert:
            return DOSING_ENHANCED, "浊度越线, 强化加药", blend
        return DOSING_NORMAL, "水质平稳, 常规投药", blend

    # -- 出件 ------------------------------------------------------------
    def consider(
        self,
        station: str,
        center,
        dispersion,
        issue_seq: int,
        now: Optional[datetime] = None,
    ) -> Optional[DoseOrder]:
        """吸收一次诊断发布; 若序号新则出件, 序号过旧则停留原态返回 None."""
        issue_seq = int(issue_seq)
        last = self._last_issue_seq.get(station)
        if last is not None and issue_seq <= last:
            return None  # 错读旧发布序号: 停留原态.

        conclusion, reason, blend = self.classify(station, center, dispersion)
        self._last_issue_seq[station] = issue_seq

        self._seq += 1
        order_id = f"WO-{self._seq:08d}"
        issued = (now or datetime.now(timezone.utc)).isoformat()
        snapshot = {
            "order_id": order_id,
            "station": station,
            "issue_seq": issue_seq,
            "center": str(Decimal(center)),
            "dispersion": str(Decimal(dispersion)),
            "center_alert_limit": str(self.center_alert_limit),
            "dispersion_alert_limit": str(self.dispersion_alert_limit),
            "dredge_locked": self.dredge_locked(station),
            "chemical_kg": str(self.chemical_kg(station)),
            "chemical_safety_kg": str(self.chemical_safety_kg),
            "water_blend": blend,
            "conclusion": conclusion,
            "reason": reason,
            "issued_at": issued,
        }
        signature = hashlib.sha256(_canonical_snapshot_bytes(snapshot)).hexdigest()
        order = DoseOrder(
            order_id=order_id,
            station=station,
            conclusion=conclusion,
            reason=reason,
            issue_seq=issue_seq,
            issued_at=issued,
            snapshot=MappingProxyType(snapshot),
            signature=signature,
        )
        self._orders[order_id] = order
        return order

    # -- 调阅 ------------------------------------------------------------
    def get_order(self, order_id: str) -> DoseOrder:
        return self._orders[order_id]

    def order(self, order_id: str) -> DoseOrder:  # 别名
        return self.get_order(order_id)

    def order_count(self) -> int:
        return len(self._orders)

    def verify_order(self, order: DoseOrder) -> bool:
        """校验批件签名与快照自洽 (防篡改)."""
        expected = hashlib.sha256(
            _canonical_snapshot_bytes(dict(order.snapshot))
        ).hexdigest()
        return expected == order.signature
