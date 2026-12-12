"""高精十进制辅助: 定点浊度规范化 + 稳健统计的独立基准实现.

设计约定
--------
* 上报浊度以 ``Decimal`` 定点表示, 并统一规范到 ``TURBIDITY_QUANTUM`` = 1e-6
  度 (即小数点后 6 位). 规范 (quantize) 在进入引擎之前仅做一次, 之后的
  中心/波动计算全程使用十进制定点数做 *精确* 整数可行性判断, 避免任何
  二进制浮点的舍入漂移.
* 稳健中心 = 中位数 (median); 稳健波动 = 中位数绝对偏差 (MAD).
  这两者对离群尖峰 (上千度暴雨毛刺) 有 0% 崩溃点, 对平移等变、对缩放
  同系数等变, 对常值样本中心原样还出、波动归零.
* ``significant_digits`` 用于报告"独立性": 高精核算路径与实时引擎路径各自
  独立计算, 校验时按有效数字比较.
"""

from __future__ import annotations

from decimal import Decimal, localcontext, ROUND_HALF_EVEN
from typing import Iterable, List, Sequence, Tuple

# 浊度定点精度: 1e-6 度.
TURBIDITY_QUANTUM = Decimal("0.000001")
_QUANTUM_EXPONENT = -6


def _as_decimal(value) -> Decimal:
    """把 int/float/str/Decimal 安全转为 Decimal.

    ``float`` 走 ``repr`` 路径以取得其最短往返十进制表示, 避免把二进制
    噪声 (如 12.300000000000001) 引入定点域.
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        # repr 给出最短可往返的十进制字符串, 再交给 Decimal.
        return Decimal(repr(value))
    if isinstance(value, str):
        return Decimal(value)
    # 兜底: 其它数值类型
    return Decimal(str(value))


def canonical_turbidity(value) -> Decimal:
    """把任意数值规范到 1e-6 度的定点 Decimal (银行家舍入)."""
    dec = _as_decimal(value)
    return dec.quantize(TURBIDITY_QUANTUM, rounding=ROUND_HALF_EVEN)


def significant_digits(value, digits: int = 9) -> float:
    """把 Decimal/数值按有效数字 round 成 float, 供跨路径比对.

    统一以 ``digits`` 位有效数字表示, 抵消不同实现 (浮点 vs 十进制) 在
    末位的差异. 返回 float 以便测试直接比较/哈希.
    """
    dec = _as_decimal(value)
    if dec == 0:
        return 0.0
    with localcontext() as ctx:
        ctx.prec = digits
        # 强制一次算术以按上下文精度舍入.
        rounded = +dec
    return float(rounded)


# --------------------------------------------------------------------------
# 独立高精基准: 中位数 / MAD, 全程 Decimal 精确整数可行.
# --------------------------------------------------------------------------
def _sorted_decimals(values: Sequence) -> List[Decimal]:
    return sorted(values)


def robust_center_high_precision(values: Iterable) -> Decimal:
    """中位数, 纯 Decimal 精确计算 (偶数个取中间两数精确平均)."""
    xs = _sorted_decimals([_as_decimal(v) for v in values])
    n = len(xs)
    if n == 0:
        raise ValueError("robust_center_high_precision: 空样本")
    mid = n // 2
    if n % 2 == 1:
        return xs[mid]
    # (a+b)/2 在十进制上下文内精确到足够位数.
    with localcontext() as ctx:
        ctx.prec = 50
        return (xs[mid - 1] + xs[mid]) / 2


def robust_dispersion_high_precision(values: Iterable) -> Decimal:
    """MAD = median(|x - median(x)|), 纯 Decimal 精确计算."""
    xs = [_as_decimal(v) for v in values]
    if not xs:
        raise ValueError("robust_dispersion_high_precision: 空样本")
    center = robust_center_high_precision(xs)
    devs = [abs(x - center) for x in xs]
    return robust_center_high_precision(devs)
