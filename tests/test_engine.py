"""第一道关卡: 抗尖峰 + 等变性 + 常值归零 + 乱序/分批零偏移 + 高精对账."""

import random
from decimal import Decimal

import pytest

from turbidity import (
    DiagnosisEngine,
    EngineMode,
    Sample,
    robust_center_high_precision,
    robust_dispersion_high_precision,
    significant_digits,
)
from turbidity.precision import TURBIDITY_QUANTUM

Q = TURBIDITY_QUANTUM
MODES = [EngineMode.INDEXED, EngineMode.COMPACT]


def build(mode, samples):
    e = DiagnosisEngine(mode)
    e.ingest_many(samples)
    return e


def mk(samples, shift="A"):
    return [Sample(f"s{i}", 1, shift, v) for i, v in enumerate(samples)]


def stats(e, shift="A"):
    return e.shift_stats(shift)


# --------------------------------------------------------------------------
# 1. 重现事故: 少量暴雨毛刺把常规均值/波动拉歪数倍乃至百倍
# --------------------------------------------------------------------------
def test_incident_replay_spikes_wreck_naive_but_not_robust():
    rng = random.Random(20261212)
    n = 200
    base = [Decimal("12.0") + Decimal(rng.choice([-2, -1, 0, 1, 2])) * Decimal("0.4")
            for _ in range(n)]
    # 掺入 4% 的上千度暴雨尖峰.
    spikes = [Decimal("1200"), Decimal("1500"), Decimal("1800"),
              Decimal("2500"), Decimal("3000"), Decimal("4000"),
              Decimal("1500"), Decimal("2200")]
    data = base + spikes
    rng.shuffle(data)

    naive_mean = sum(data) / len(data)
    naive_std = (sum((x - naive_mean) ** 2 for x in data) / len(data)).sqrt()

    for mode in MODES:
        e = build(mode, mk(data))
        st = stats(e)
        # 稳健中心贴近正常主体 (约 12 度), 不被拉高.
        assert abs(st.center - Decimal("12")) < Decimal("1")
        # 稳健波动维持在正常水体量级.
        assert st.dispersion < Decimal("2")
        # 常规均值被拉高数倍 (事故复现).
        assert naive_mean > Decimal("60")
        # 常规波动被拉爆 (数百倍).
        assert naive_std > st.dispersion * 20
        # 稳健中心比常规均值低一个数量级以上.
        assert naive_mean > st.center * 5


def test_spike_ratio_robustness_sweep():
    """扫描不同尖峰浓度: 只要尖峰占比 < 50%, 中心恒等于清洁主体中位数."""
    rng = random.Random(99)
    clean = [Decimal("11.0") + Decimal(rng.randint(-10, 10)) / 100 for _ in range(400)]
    clean_center = sorted(clean)[len(clean) // 2]
    for frac in (0.01, 0.02, 0.05, 0.10, 0.20, 0.40):
        k = int(len(clean) * frac)
        data = clean + [Decimal("1500")] * k
        rng.shuffle(data)
        for mode in MODES:
            st = stats(build(mode, mk(data)))
            # 中心仍落在清洁主体中位数附近 1 度内.
            assert abs(st.center - clean_center) < Decimal("1")
            # 波动仍为正常量级 (未爆炸).
            assert st.dispersion < Decimal("3")


# --------------------------------------------------------------------------
# 2. 缩放 + 平移等变: center -> a*center+b, dispersion -> a*dispersion
# --------------------------------------------------------------------------
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("a,b", [
    ("3", "7"), ("0.5", "0"), ("2.25", "-13"), ("1", "100"), ("10", "0.001"),
])
def test_affine_equivariance(mode, a, b):
    rng = random.Random(7)
    data = [Decimal(rng.randint(8, 16)) + Decimal(rng.randint(0, 99)) / 100
            for _ in range(51)]
    a = Decimal(a)
    b = Decimal(b)
    base = stats(build(mode, mk(data, "A")), "A")
    scaled = stats(build(mode, mk([a * x + b for x in data], "B")), "B")
    # 定点量化到 1e-6, 用有效数字比较.
    assert significant_digits(scaled.center) == significant_digits(a * base.center + b)
    # 波动对偏移免疫, 仅随正系数缩放.
    assert significant_digits(scaled.dispersion) == significant_digits(a * base.dispersion)


@pytest.mark.parametrize("mode", MODES)
def test_dispersion_translation_invariant(mode):
    data = [Decimal("10.5"), Decimal("11.0"), Decimal("12.0"),
            Decimal("13.5"), Decimal("40.0")]
    base = stats(build(mode, mk(data, "A")), "A")
    for offset in ("1000", "-500", "0.000001"):
        shifted = stats(build(mode, mk([x + Decimal(offset) for x in data], "B")), "B")
        assert shifted.dispersion == base.dispersion


# --------------------------------------------------------------------------
# 3. 常值归零: 中心原样还出, 波动归零
# --------------------------------------------------------------------------
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("value", ["0", "5", "12.345678", "999.999999", "1500"])
def test_constant_series(mode, value):
    v = Decimal(value)
    st = stats(build(mode, mk([v] * 37)))
    assert st.center == v
    assert st.dispersion == Decimal("0")


# --------------------------------------------------------------------------
# 4. 乱序 / 分批零偏移
# --------------------------------------------------------------------------
@pytest.mark.parametrize("mode", MODES)
def test_order_and_batching_invariance(mode):
    rng = random.Random(123)
    data = [Decimal(rng.randint(9, 15)) + Decimal(rng.randint(0, 999)) / 1000
            for _ in range(300)]
    data += [Decimal("1500")] * 6  # 混入少量尖峰.
    # 稳定凭证: 先建 Sample 对象, 再打乱/切批, 保证同一凭证始终对应同一值.
    samples = mk(data)
    ref = stats(build(mode, samples), "A")

    # 乱序喂入.
    shuffled = samples[:]
    rng.shuffle(shuffled)
    assert stats(build(mode, shuffled), "A") == ref

    # 分批喂入 (每次不同批次边界).
    e = DiagnosisEngine(mode)
    i = 0
    while i < len(shuffled):
        step = rng.randint(1, 40)
        e.ingest_many(shuffled[i:i + step])
        i += step
    assert stats(e, "A") == ref

    # 三批不同划分仍一致.
    for cuts in ([100, 200], [1, 150], [50, 51, 52]):
        e2 = DiagnosisEngine(mode)
        prev = 0
        for c in cuts + [len(shuffled)]:
            e2.ingest_many(shuffled[prev:c])
            prev = c
        assert stats(e2, "A") == ref


# --------------------------------------------------------------------------
# 5. 高精十进制对账
# --------------------------------------------------------------------------
@pytest.mark.parametrize("mode", MODES)
def test_high_precision_reconciliation(mode):
    rng = random.Random(2026)
    data = [Decimal(rng.randint(9000000, 16000000)) / Decimal(1000000)
            for _ in range(257)]
    data += [Decimal("1500"), Decimal("1200.5"), Decimal("999.999999")]
    e = build(mode, mk(data))

    ref_center = robust_center_high_precision(data)
    ref_disp = robust_dispersion_high_precision(data)
    st = stats(e)
    # 有效数字对齐 (高精路径独立于引擎).
    assert significant_digits(ref_center) == significant_digits(st.center)
    assert significant_digits(ref_disp) == significant_digits(st.dispersion)


@pytest.mark.parametrize("mode", MODES)
def test_high_precision_exact_on_quantized_decimal(mode):
    """输入均为 1e-6 定点时, 引擎结果应与高精路径逐 tick 精确一致."""
    rng = random.Random(55)
    data = [Decimal(rng.randint(0, 50000000)) / Decimal(1000000) for _ in range(101)]
    e = build(mode, mk(data))
    st = stats(e)
    assert st.center == robust_center_high_precision(data)
    assert st.dispersion == robust_dispersion_high_precision(data)


# --------------------------------------------------------------------------
# 6. 去重 / 过时序号 / 只留最新校正值
# --------------------------------------------------------------------------
@pytest.mark.parametrize("mode", MODES)
def test_dedup_and_stale_seq(mode):
    e = DiagnosisEngine(mode)
    assert e.ingest(Sample("s1", 1, "A", "10")) is True
    # 同凭证同序号的重包 -> 忽略.
    assert e.ingest(Sample("s1", 1, "A", "999")) is False
    # 更旧序号 -> 忽略.
    assert e.ingest(Sample("s1", 0, "A", "999")) is False
    assert e.sample_count("A") == 1
    assert e.shift_center("A") == Decimal("10.000000")
    # 更新校正值 (更大序号) -> 生效, 只留最新.
    assert e.ingest(Sample("s1", 5, "A", "20")) is True
    assert e.sample_count("A") == 1
    assert e.shift_center("A") == Decimal("20.000000")
    # 迟到的旧校正被拒.
    assert e.ingest(Sample("s1", 4, "A", "777")) is False
    assert e.shift_center("A") == Decimal("20.000000")


@pytest.mark.parametrize("mode", MODES)
def test_dedup_across_many_ids(mode):
    rng = random.Random(3)
    e = DiagnosisEngine(mode)
    truth = {}
    for step in range(2000):
        sid = f"s{rng.randrange(50)}"
        seq = rng.randrange(0, 10)
        val = Decimal(rng.randint(0, 20000000)) / Decimal(1000000)
        changed = e.ingest(Sample(sid, seq, "A", val))
        prev = truth.get(sid)
        if prev is None or seq > prev[0]:
            truth[sid] = (seq, val)
            assert changed is True
        else:
            assert changed is False
    assert e.sample_count("A") == len(truth)
    # 高精对账.
    data = [v for _, v in truth.values()]
    st = e.shift_stats("A")
    assert significant_digits(st.center) == significant_digits(
        robust_center_high_precision(data))


# --------------------------------------------------------------------------
# 7. 两路线结果一致
# --------------------------------------------------------------------------
def test_two_routes_identical():
    rng = random.Random(42)
    data = [Decimal(rng.randint(0, 30000000)) / Decimal(1000000) for _ in range(500)]
    a = stats(build(EngineMode.INDEXED, mk(data)))
    b = stats(build(EngineMode.COMPACT, mk(data)))
    assert a.center == b.center
    assert a.dispersion == b.dispersion
    assert a.count == b.count
