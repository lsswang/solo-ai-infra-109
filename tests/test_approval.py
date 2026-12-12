"""第二道关卡: 审批台补传越线切换 / 旧序号停留 / 闭锁 / 药罐见底 / 邻口 / 不可篡改."""

from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from turbidity import (
    DOSING_BLOCKED,
    DOSING_ENHANCED,
    DOSING_INSUFFICIENT,
    DOSING_NORMAL,
    DosingApprovalDesk,
    Waterworks,
    Sample,
)


def desk():
    d = DosingApprovalDesk()
    d.set_chemical_kg("S1", "5000")
    d.set_chemical_kg("S2", "5000")
    return d


# --------------------------------------------------------------------------
# 1. 补传修订 -> 越线 -> 常规切换强化
# --------------------------------------------------------------------------
def test_revision_crosses_line_switches_to_enhanced():
    d = desk()
    # 初次发布: 平稳 -> 常规.
    o1 = d.consider("S1", center="15", dispersion="1.0", issue_seq=1)
    assert o1.conclusion == DOSING_NORMAL
    # 化验室补传修订后越线 (center > 28) -> 强化.
    o2 = d.consider("S1", center="29.0", dispersion="1.2", issue_seq=2)
    assert o2.conclusion == DOSING_ENHANCED
    assert o2.issue_seq == 2


def test_revision_crosses_dispersion_line():
    d = desk()
    o1 = d.consider("S1", center="15", dispersion="2.0", issue_seq=1)
    assert o1.conclusion == DOSING_NORMAL
    o2 = d.consider("S1", center="15", dispersion="4.6", issue_seq=2)
    assert o2.conclusion == DOSING_ENHANCED


def test_thresholds_are_strict_greater():
    d = desk()
    # 恰好等于阈值不算越线.
    assert d.consider("S1", "28", "4.5", 1).conclusion == DOSING_NORMAL
    assert d.consider("S1", "28.000001", "4.5", 2).conclusion == DOSING_ENHANCED


# --------------------------------------------------------------------------
# 2. 错读旧发布序号 -> 停留原态
# --------------------------------------------------------------------------
def test_stale_publish_seq_stays_put():
    d = desk()
    o1 = d.consider("S1", "29", "5.0", issue_seq=5)
    assert o1.conclusion == DOSING_ENHANCED
    before = d.order_count()
    # 旧序号 3 (重放/错读) -> 不出件, 停留原态.
    assert d.consider("S1", "10", "0.5", issue_seq=3) is None
    # 等序号也算旧.
    assert d.consider("S1", "10", "0.5", issue_seq=5) is None
    assert d.order_count() == before
    # 新序号才接受.
    o2 = d.consider("S1", "10", "0.5", issue_seq=6)
    assert o2.conclusion == DOSING_NORMAL


# --------------------------------------------------------------------------
# 3. 排泥池闭锁拦截
# --------------------------------------------------------------------------
def test_dredge_lock_blocks_enhanced():
    d = desk()
    d.set_dredge_locked("S1", True)
    o = d.consider("S1", "35", "6.0", issue_seq=1)
    assert o.conclusion == DOSING_BLOCKED
    assert o.snapshot["dredge_locked"] is True
    # 解除闭锁后恢复强化.
    d.set_dredge_locked("S1", False)
    o2 = d.consider("S1", "35", "6.0", issue_seq=2)
    assert o2.conclusion == DOSING_ENHANCED


# --------------------------------------------------------------------------
# 4. 药罐见底拦截
# --------------------------------------------------------------------------
def test_low_chemical_blocks():
    d = desk()
    d.set_chemical_kg("S1", "499.999")
    o = d.consider("S1", "35", "6.0", issue_seq=1)
    assert o.conclusion == DOSING_INSUFFICIENT
    # 恰好 500 不触发 (严格低于才拦截).
    d.set_chemical_kg("S1", "500")
    o2 = d.consider("S1", "35", "6.0", issue_seq=2)
    assert o2.conclusion == DOSING_ENHANCED


def test_lock_takes_priority_over_low_chemical():
    d = desk()
    d.set_dredge_locked("S1", True)
    d.set_chemical_kg("S1", "0")
    o = d.consider("S1", "35", "6.0", issue_seq=1)
    assert o.conclusion == DOSING_BLOCKED


# --------------------------------------------------------------------------
# 5. 邻口正常放行强化
# --------------------------------------------------------------------------
def test_neighbor_station_unaffected():
    d = desk()
    d.set_dredge_locked("S1", True)
    d.set_chemical_kg("S2", "5000")
    o1 = d.consider("S1", "35", "6.0", issue_seq=1)
    o2 = d.consider("S2", "35", "6.0", issue_seq=1)  # 邻口独立序号空间.
    assert o1.conclusion == DOSING_BLOCKED
    assert o2.conclusion == DOSING_ENHANCED
    # S2 未被 S1 的闭锁/低余料牵连.
    assert o2.snapshot["dredge_locked"] is False
    assert Decimal(o2.snapshot["chemical_kg"]) >= Decimal("500")


# --------------------------------------------------------------------------
# 6. 旧批件不可篡改
# --------------------------------------------------------------------------
def test_order_snapshot_immutable():
    d = desk()
    o = d.consider("S1", "35", "6.0", issue_seq=1)
    # frozen dataclass: 不能改字段.
    with pytest.raises(FrozenInstanceError):
        o.conclusion = DOSING_NORMAL  # type: ignore[misc]
    # 快照为只读映射.
    with pytest.raises(TypeError):
        o.snapshot["conclusion"] = "TAMPERED"  # type: ignore[index]
    # 后续再出件不影响旧批件.
    o2 = d.consider("S1", "10", "0.5", issue_seq=2)
    assert o.conclusion == DOSING_ENHANCED
    assert o2.conclusion == DOSING_NORMAL
    # 凭单号调阅永远返回同一不可变快照.
    again = d.get_order(o.order_id)
    assert again is o
    assert again.snapshot["center"] == "35"
    assert d.verify_order(again) is True
    # 用字典副本尝试篡改会改变签名校验 (原件签名不变).
    tampered = dict(again.snapshot)
    tampered["conclusion"] = "TAMPERED"
    import hashlib, json
    bad_sig = hashlib.sha256(
        json.dumps(tampered, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()
    assert bad_sig != again.signature


def test_snapshot_captures_issue_moment_state():
    """批件保留签发当刻快照: 之后改工艺状态不影响历史批件."""
    d = desk()
    o = d.consider("S1", "35", "6.0", issue_seq=1)
    assert o.snapshot["chemical_kg"] == "5000"
    d.set_chemical_kg("S1", "100")
    d.set_dredge_locked("S1", True)
    assert o.snapshot["chemical_kg"] == "5000"
    assert o.snapshot["dredge_locked"] is False
    assert o.conclusion == DOSING_ENHANCED


# --------------------------------------------------------------------------
# 7. 端到端: 诊断 -> 审批 (补传后越线自动切换)
# --------------------------------------------------------------------------
def test_end_to_end_diagnose_then_approve():
    w = Waterworks()
    w.desk.set_chemical_kg("shift1", "8000")
    # 平稳班次.
    for i in range(20):
        w.ingest(Sample(f"a{i}", 1, "shift1", "12.0"))
    o1 = w.publish("shift1")
    assert o1.conclusion == DOSING_NORMAL
    # 化验室补传 5 条修订, 把中心/波动拉过红线.
    for i in range(20):
        w.ingest(Sample(f"a{i}", 2, "shift1", "40.0"))
    o2 = w.publish("shift1")
    assert o2.conclusion == DOSING_ENHANCED
    assert o1.conclusion == DOSING_NORMAL  # 旧批件不受影响.
