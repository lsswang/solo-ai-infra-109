"""第三道关卡: 15 万条两秒内 / 单笔校测刷新 < 1ms / 独立进程 < 128MB."""

import os
import random
import subprocess
import sys
import time
from decimal import Decimal

from turbidity import DiagnosisEngine, EngineMode, Sample

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _gen(n, seed=11):
    """生成 n 条混杂重包 + 延迟校测的流水 (可重复)."""
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        sid = str(rng.randrange(int(n * 0.7)))      # ~30% 凭证会重复上送
        seq = rng.choice([1, 1, 1, 2, 3])            # 重包/延迟校测混合
        shift = "shift%d" % rng.randrange(4)
        val = Decimal(rng.randint(8_000_000, 16_000_000)) / Decimal(1_000_000)
        if rng.random() < 0.03:                       # 3% 暴雨尖峰
            val = Decimal(rng.randint(1_000_000_000, 2_000_000_000)) / Decimal(1_000_000)
        out.append(Sample(sid, seq, shift, val))
    return out


def test_150k_within_two_seconds():
    samples = _gen(150_000)
    e = DiagnosisEngine(EngineMode.INDEXED)
    t = time.perf_counter()
    changed = e.ingest_many(samples)
    elapsed = time.perf_counter() - t
    # 全部班次统计求值也要计入.
    for shift in e.shifts():
        e.shift_stats(shift)
    total = time.perf_counter() - t
    assert changed > 0
    assert total < 2.0, f"150k 流水耗时 {total:.3f}s 超过 2s 红线"


def test_150k_compact_within_two_seconds():
    samples = _gen(150_000)
    e = DiagnosisEngine(EngineMode.COMPACT)
    t = time.perf_counter()
    e.ingest_many(samples)
    for shift in e.shifts():
        e.shift_stats(shift)
    total = time.perf_counter() - t
    assert total < 2.0, f"compact 150k 耗时 {total:.3f}s 超过 2s"


def test_single_refresh_under_1ms_indexed():
    """司路一: 15 万样本单班次上做大批单笔校正刷新, 均应 < 1ms."""
    rng = random.Random(7)
    e = DiagnosisEngine(EngineMode.INDEXED)
    n = 150_000
    for i in range(n):
        e.ingest(Sample(str(i), 1, "S", Decimal(rng.randint(10_000_000, 13_000_000)) / Decimal(1_000_000)))

    ids = [str(rng.randrange(n)) for _ in range(3000)]
    worst = 0.0
    for k, sid in enumerate(ids):
        val = Decimal(rng.randint(10_000_000, 13_000_000)) / Decimal(1_000_000)
        t = time.perf_counter()
        e.ingest(Sample(sid, 2 + (k % 5), "S", val))
        dt = time.perf_counter() - t
        worst = max(worst, dt)
    assert worst < 1e-3, f"单笔刷新最坏 {worst*1e3:.3f}ms 超过 1ms"


def test_independent_process_memory_under_128mb():
    """独立进程逐条流式吸收 15 万条 (不驻留输入列表), 峰值 RSS < 128MB."""
    script = r"""
import random, resource, sys
from decimal import Decimal
sys.path.insert(0, %r)
from turbidity import DiagnosisEngine, EngineMode, Sample
rng = random.Random(11)
n = 150000
e = DiagnosisEngine(EngineMode.INDEXED)
for _ in range(n):
    sid = str(rng.randrange(int(n * 0.7)))
    seq = rng.choice([1, 1, 1, 2, 3])
    shift = "shift%%d" %% rng.randrange(4)
    val = Decimal(rng.randint(8_000_000, 16_000_000)) / Decimal(1_000_000)
    if rng.random() < 0.03:
        val = Decimal(rng.randint(1_000_000_000, 2_000_000_000)) / Decimal(1_000_000)
    e.ingest(Sample(sid, seq, shift, val))
for s in e.shifts():
    e.shift_stats(s)
peak_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(peak_kb)
""" % ROOT
    out = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    peak_mb = int(out.stdout.strip().splitlines()[-1]) / 1024
    assert peak_mb < 128, f"独立进程峰值内存 {peak_mb:.1f}MB 超过 128MB"
