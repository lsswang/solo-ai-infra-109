"""原水浊度稳健中心与波动诊断引擎.

数据流水语义
------------
每条遥测 ``Sample`` 携带:

* ``sample_id``   单次采样凭证 (幂等键; 同一凭证的重包只保留最新校正值)
* ``correction_seq`` 校正序号 (单调版本号; 过时序号直接丢弃)
* ``shift``       取水班次归属 (统计与缓存的最小粒度)
* ``turbidity``   浊度实测值 (Decimal, 进入时规范到 1e-6 度)

引擎行为:

1. 去重: 同一 ``(shift, sample_id)`` 只留存 ``correction_seq`` 最大的版本.
   若来件序号 <= 已存序号, 视为重包/过时, 忽略且缓存不失效.
2. "只留最新校正值": 校正改值 (更大序号) 会替换旧值; 两种存储实现都通过
   局部更新完成, 不做全量重算.

两条可互换实现 (满足题目要求的两条达标路线), 结果按有效数字完全一致:

* ``EngineMode.INDEXED``  (路线一): 每班次维护有序检索序列 (块数组).
  单笔校正改值 = 局部删/插 (O(B) + O(log n) 定位), 微秒级响应; 常驻索引
  更占空间.
* ``EngineMode.COMPACT``  (路线二): 只紧致存最新值与班次归属; 校正命中后
  对该班次切片局部重排求值. 批量装载更省内存, 单笔刷新延迟随单班样本量
  线性增长.

统计口径 (稳健):
    稳健中心 center = median;  稳健波动 dispersion = MAD = median(|x-center|).
"""

from __future__ import annotations

import bisect
from array import array
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Dict, Iterable, List, Optional, Tuple, Union

from .precision import TURBIDITY_QUANTUM, canonical_turbidity

# 定点整数刻度: 浊度 / 1e-6 = 整数. 排序与求值全部在整数域完成, 保证精确
# 且对任意平移/正缩放都无浮点误差.
_BLOCK = 128         # 有序块大小 (路线一的检索序列块)


def _to_ticks(value) -> int:
    """把任意浊度值规范到 1e-6 度并转成定点整数刻度."""
    return int(canonical_turbidity(value) / TURBIDITY_QUANTUM)


def _median2(sorted_ints: List[int]) -> int:
    """有序整数序列中位数的 *两倍* (整数精确值). 避免 .5 tick 的取整."""
    n = len(sorted_ints)
    mid = n >> 1
    if n & 1:
        return 2 * sorted_ints[mid]
    return sorted_ints[mid - 1] + sorted_ints[mid]


def _mad_ticks(sorted_vals: List[int], center2: int) -> Decimal:
    """MAD (tick 的 Decimal 精确值). ``center2`` 为 2*中位数.

    用加倍刻度 ``|2*v - center2|`` 求偏差中位数的两倍后再折半, 全程整数,
    精确且比 Decimal 排序快。
    """
    if not sorted_vals:
        raise ValueError("MAD 需要非空样本")
    devs = [abs(v + v - center2) for v in sorted_vals]
    devs.sort()
    # devs 的每个元素已是 2*|x-center|; 其"两倍中位数" _median2 再翻一倍,
    # 故折回原 tick 需除以 4.
    return Decimal(_median2(devs)) / 4


@dataclass(frozen=True)
class Sample:
    """一条遥测采样流水记录."""

    sample_id: str
    correction_seq: int
    shift: str
    turbidity: Union[Decimal, float, int, str]

    def ticks(self) -> int:
        return _to_ticks(self.turbidity)


class EngineMode(str, Enum):
    INDEXED = "indexed"
    COMPACT = "compact"


class ShiftStats:
    """一个取水班次的稳健统计快照 (只读视图)."""

    __slots__ = ("center", "dispersion", "count")

    def __init__(self, center: Decimal, dispersion: Decimal, count: int):
        self.center = center
        self.dispersion = dispersion
        self.count = count

    def __iter__(self):
        yield self.center
        yield self.dispersion
        yield self.count

    def __eq__(self, other) -> bool:
        if not isinstance(other, ShiftStats):
            return NotImplemented
        return (
            self.center == other.center
            and self.dispersion == other.dispersion
            and self.count == other.count
        )

    def __hash__(self) -> int:
        return hash((self.center, self.dispersion, self.count))

    def __repr__(self) -> str:
        return (
            f"ShiftStats(center={self.center}, "
            f"dispersion={self.dispersion}, count={self.count})"
        )


# --------------------------------------------------------------------------
# 单班次存储: 路线一 (有序检索序列)
# --------------------------------------------------------------------------
class _OrderedShiftStore:
    """分块有序序列. 单点删/插 O(B) + O(log n) 定位; 中位数 O(log n) 级定位,
    MAD 需对偏差做一次排序 O(n log n)."""

    __slots__ = ("_blocks", "_count")

    def __init__(self) -> None:
        # 每个块是升序 array('q'); 块之间整体升序.
        self._blocks: List[array] = []
        self._count = 0

    @property
    def count(self) -> int:
        return self._count

    def _locate(self, value: int) -> Tuple[int, int]:
        """二分定位 value 应落在的 (块索引, 块内索引)."""
        if not self._blocks:
            return 0, 0
        # 块尾值的升序数组用于块级二分.
        block = self._blocks
        lo, hi = 0, len(block) - 1
        # 二分第一个块尾 >= value 的块.
        while lo < hi:
            mid = (lo + hi) >> 1
            if block[mid][-1] < value:
                lo = mid + 1
            else:
                hi = mid
        target = block[lo]
        idx = bisect.bisect_left(target, value)
        return lo, idx

    def add(self, value: int) -> None:
        if not self._blocks:
            self._blocks.append(array("q", [value]))
            self._count = 1
            return
        bi, idx = self._locate(value)
        blk = self._blocks[bi]
        blk.insert(idx, value)
        self._count += 1
        if len(blk) > 2 * _BLOCK:
            self._split(bi)

    def remove(self, value: int) -> None:
        bi, idx = self._locate(value)
        blk = self._blocks[bi]
        # _locate 可能返回块尾之后的 idx; 用 bisect 精确核对.
        if idx >= len(blk) or blk[idx] != value:
            # 定位函数保证, 但保守校验.
            pos = bisect.bisect_left(blk, value)
            if pos >= len(blk) or blk[pos] != value:
                raise KeyError(value)
            idx = pos
        blk.pop(idx)
        self._count -= 1
        if not blk:
            self._blocks.pop(bi)

    def _split(self, bi: int) -> None:
        blk = self._blocks[bi]
        half = len(blk) >> 1
        left = array("q", blk[:half])
        right = array("q", blk[half:])
        self._blocks[bi : bi + 1] = [left, right]

    def kth(self, k: int) -> int:
        """第 k 小 (0-based)."""
        for blk in self._blocks:
            if k < len(blk):
                return blk[k]
            k -= len(blk)
        raise IndexError(k)

    def median2(self) -> int:
        """中位数的两倍 (整数精确值)."""
        n = self._count
        mid = n >> 1
        if n & 1:
            return 2 * self.kth(mid)
        return self.kth(mid - 1) + self.kth(mid)

    def mad(self, center2: int) -> Decimal:
        """MAD (tick 的 Decimal 精确值), ``center2`` = 2*中位数."""
        devs: List[int] = []
        for blk in self._blocks:
            devs.extend(abs((v << 1) - center2) for v in blk)
        devs.sort()
        return Decimal(_median2(devs)) / 4

    def as_list(self) -> List[int]:
        out: List[int] = []
        for blk in self._blocks:
            out.extend(blk)
        return out


# --------------------------------------------------------------------------
# 单班次存储: 路线二 (紧致 dict, 命中后局部重排)
# --------------------------------------------------------------------------
class _CompactShiftStore:
    """紧致存 ``sample_id -> ticks``; 求值时对该班次切片局部重排."""

    __slots__ = ("_values",)

    def __init__(self) -> None:
        self._values: Dict[str, int] = {}

    @property
    def count(self) -> int:
        return len(self._values)

    def upsert(self, sample_id: str, value: int) -> None:
        self._values[sample_id] = value

    def sorted_values(self) -> List[int]:
        return sorted(self._values.values())

    def median_and_mad(self) -> Tuple[int, Decimal]:
        vals = sorted(self._values.values())
        center2 = _median2(vals)
        mad = _mad_ticks(vals, center2)
        return center2, mad


# --------------------------------------------------------------------------
# 版本登记: (shift, sample_id) -> correction_seq, 以及班次当前 ticks 映射
# --------------------------------------------------------------------------
class DiagnosisEngine:
    """稳健中心 / 波动诊断引擎 (支持两条可互换存储路线)."""

    def __init__(self, mode: EngineMode = EngineMode.INDEXED):
        self.mode = EngineMode(mode)
        # (shift, sample_id) -> 最新 correction_seq
        self._versions: Dict[Tuple[str, str], int] = {}
        # (shift, sample_id) -> 当前 ticks (供替换/删除时定位旧值)
        self._ticks: Dict[Tuple[str, str], int] = {}
        if self.mode is EngineMode.INDEXED:
            self._stores: Dict[str, _OrderedShiftStore] = {}
        else:
            self._stores: Dict[str, _CompactShiftStore] = {}  # type: ignore[assignment]
        # 每班次统计缓存, 惰性失效.
        self._cache: Dict[str, Tuple[int, Decimal, int]] = {}

    # -- 内部工具 --------------------------------------------------------
    def _store_for(self, shift: str):
        st = self._stores.get(shift)
        if st is None:
            if self.mode is EngineMode.INDEXED:
                st = _OrderedShiftStore()
            else:
                st = _CompactShiftStore()
            self._stores[shift] = st
        return st

    def _invalidate(self, shift: str) -> None:
        self._cache.pop(shift, None)

    # -- 写入 ------------------------------------------------------------
    def ingest(self, sample: Sample) -> bool:
        """吸收一条采样. 返回是否实际改变了该班次状态.

        规则: 仅接受严格更大的 correction_seq; 相等或更小视为重包/过时.
        """
        key = (sample.shift, sample.sample_id)
        seq = int(sample.correction_seq)
        prev = self._versions.get(key)
        if prev is not None and seq <= prev:
            return False  # 重包或过时序号: 丢弃, 缓存不变.
        old_ticks = self._ticks.get(key)
        new_ticks = sample.ticks()
        store = self._store_for(sample.shift)
        if self.mode is EngineMode.INDEXED:
            if old_ticks is not None:
                if old_ticks != new_ticks:
                    store.remove(old_ticks)
                    store.add(new_ticks)
            else:
                store.add(new_ticks)
        else:
            store.upsert(sample.sample_id, new_ticks)
        self._versions[key] = seq
        self._ticks[key] = new_ticks
        self._invalidate(sample.shift)
        return True

    def ingest_many(self, samples: Iterable[Sample]) -> int:
        changed = 0
        for s in samples:
            if self.ingest(s):
                changed += 1
        return changed

    def remove(self, shift: str, sample_id: str) -> bool:
        """撤销一笔采样 (例如化验室判定无效)."""
        key = (shift, sample_id)
        if key not in self._versions:
            return False
        ticks = self._ticks.pop(key)
        self._versions.pop(key, None)
        store = self._stores[shift]
        if self.mode is EngineMode.INDEXED:
            store.remove(ticks)
        else:
            store._values.pop(sample_id, None)
        self._invalidate(shift)
        return True

    # -- 读取 ------------------------------------------------------------
    def _compute(self, shift: str) -> Tuple[int, Decimal, int]:
        cached = self._cache.get(shift)
        if cached is not None:
            return cached
        store = self._stores.get(shift)
        if store is None or store.count == 0:
            raise KeyError(f"班次 {shift!r} 无有效样本")
        if self.mode is EngineMode.INDEXED:
            center2 = store.median2()
            mad = store.mad(center2)
        else:
            center2, mad = store.median_and_mad()
        count = store.count
        result = (center2, mad, count)
        self._cache[shift] = result
        return result

    def shift_stats(self, shift: str) -> ShiftStats:
        """某取水班次的稳健中心 (median) 与波动幅度 (MAD)."""
        center2, mad, count = self._compute(shift)
        return ShiftStats(
            (Decimal(center2) / 2) * TURBIDITY_QUANTUM,
            mad * TURBIDITY_QUANTUM,
            count,
        )

    # 别名: 方便外部按 "stats / center / dispersion" 直觉调用.
    stats = shift_stats

    def shift_center(self, shift: str) -> Decimal:
        return self.shift_stats(shift).center

    def shift_dispersion(self, shift: str) -> Decimal:
        return self.shift_stats(shift).dispersion

    def shifts(self) -> List[str]:
        return [s for s, st in self._stores.items() if st.count > 0]

    def sample_count(self, shift: str) -> int:
        st = self._stores.get(shift)
        return st.count if st else 0

    def current_ticks(self, shift: str, sample_id: str) -> Optional[int]:
        return self._ticks.get((shift, sample_id))

    def current_seq(self, shift: str, sample_id: str) -> Optional[int]:
        return self._versions.get((shift, sample_id))
