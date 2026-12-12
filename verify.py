#!/usr/bin/env python3
"""三关核验演示脚本.

直接 ``python3 verify.py`` 运行, 打印三道关卡的关键证据:

  关卡一: 重现暴雨毛刺拉歪常规均值/波动, 并演示稳健引擎的抗尖峰、
          缩放平移等变、常值归零、乱序分批零偏移、高精十进制对账.
  关卡二: 审批台补传越线切换、旧序号停留、排泥闭锁、药罐见底、
          邻口正常、旧批件不可篡改.
  关卡三: 15 万条两秒内、单笔校测 < 1ms、独立进程 < 128MB.
"""

from __future__ import annotations

import random
import subprocess
import sys
import os
from decimal import Decimal

from turbidity import (
    DOSING_BLOCKED,
    DOSING_ENHANCED,
    DOSING_INSUFFICIENT,
    DOSING_NORMAL,
    DiagnosisEngine,
    DosingApprovalDesk,
    EngineMode,
    Sample,
    Waterworks,
    robust_center_high_precision,
    robust_dispersion_high_precision,
    significant_digits,
)

ROOT = os.path.dirname(os.path.abspath(__file__))
OK = "\033[32mPASS\033[0m"
BAD = "\033[31mFAIL\033[0m"


def _check(name, cond, detail=""):
    print(f"  [{OK if cond else BAD}] {name}" + (f"  ({detail})" if detail else ""))
    if not cond:
        raise SystemExit(f"核验失败: {name}")


def gate1():
    print("\n=== 关卡一: 稳健中心/波动诊断引擎 ===")
    rng = random.Random(20261212)
    clean = [Decimal("12.0") + Decimal(rng.choice([-2, -1, 0, 1, 2])) * Decimal("0.4")
             for _ in range(200)]
    spikes = [Decimal("1200"), Decimal("1500"), Decimal("1800"), Decimal("2500"),
              Decimal("3000"), Decimal("4000"), Decimal("1500"), Decimal("2200")]
    data = clean + spikes
    rng.shuffle(data)

    naive_mean = sum(data) / len(data)
    naive_std = (sum((x - naive_mean) ** 2 for x in data) / len(data)).sqrt()

    e = DiagnosisEngine(EngineMode.INDEXED)
    e.ingest_many([Sample(str(i), 1, "A", v) for i, v in enumerate(data)])
    st = e.shift_stats("A")
    print(f"  常规均值={naive_mean:.2f}  常规波动(σ)={naive_std:.2f}")
    print(f"  稳健中心={st.center}  稳健波动(MAD)={st.dispersion}  样本={st.count}")
    _check("尖峰把常规均值拉高数倍", naive_mean > Decimal("60"),
           f"{naive_mean:.1f}° vs 主体~12°")
    _check("常规波动被拉爆数十倍", naive_std > st.dispersion * 20)
    _check("稳健中心紧贴正常主体", abs(st.center - Decimal("12")) < Decimal("1"))
    _check("稳健波动维持正常量级", st.dispersion < Decimal("2"))

    # 缩放平移等变.
    a, b = Decimal("3"), Decimal("7")
    e2 = DiagnosisEngine()
    e2.ingest_many([Sample(str(i), 1, "B", a * v + b) for i, v in enumerate(data)])
    st2 = e2.shift_stats("B")
    _check("中心缩放平移等变 (a·center+b)",
           significant_digits(st2.center) == significant_digits(a * st.center + b),
           f"{st2.center} == {a*st.center+b}")
    _check("波动对偏移免疫、随正系数缩放",
           significant_digits(st2.dispersion) == significant_digits(a * st.dispersion))

    # 常值归零.
    ec = DiagnosisEngine()
    ec.ingest_many([Sample(str(i), 1, "C", "12.345678") for i in range(37)])
    stc = ec.shift_stats("C")
    _check("常值中心原样还出", stc.center == Decimal("12.345678"))
    _check("常值波动彻底归零", stc.dispersion == Decimal("0"))

    # 乱序/分批零偏移.
    base = [Sample(str(i), 1, "D", v) for i, v in enumerate(data)]
    ref = (_stats_of(base))
    sh = base[:]; rng.shuffle(sh)
    e3 = DiagnosisEngine()
    i = 0
    while i < len(sh):
        step = rng.randint(1, 37)
        e3.ingest_many(sh[i:i + step]); i += step
    _check("乱序+分批喂入零偏移", e3.shift_stats("D") == ref)

    # 高精十进制对账.
    _check("高精中心对账", significant_digits(robust_center_high_precision(data))
           == significant_digits(st.center))
    _check("高精波动对账", significant_digits(robust_dispersion_high_precision(data))
           == significant_digits(st.dispersion))

    # 去重/过时序号.
    ed = DiagnosisEngine()
    assert ed.ingest(Sample("x", 1, "E", "10"))
    stale = ed.ingest(Sample("x", 1, "E", "999")) or ed.ingest(Sample("x", 0, "E", "999"))
    ed.ingest(Sample("x", 2, "E", "20"))
    _check("重复/过时序号被剔除且只留最新校正值",
           (not stale) and ed.sample_count("E") == 1 and ed.shift_center("E") == Decimal("20.000000"))


def _stats_of(samples):
    e = DiagnosisEngine()
    e.ingest_many(samples)
    return e.shift_stats(samples[0].shift)


def gate2():
    print("\n=== 关卡二: 加药工艺审批台 ===")
    d = DosingApprovalDesk()
    d.set_chemical_kg("S1", "5000"); d.set_chemical_kg("S2", "5000")

    o1 = d.consider("S1", "15", "1.0", issue_seq=1)
    _check("平稳 -> 常规投药", o1.conclusion == DOSING_NORMAL)

    o2 = d.consider("S1", "29.0", "1.2", issue_seq=2)
    _check("补传修订越线 -> 强化加药", o2.conclusion == DOSING_ENHANCED)

    n_before = d.order_count()
    stale = d.consider("S1", "99", "9", issue_seq=1)
    _check("错读旧发布序号 -> 停留原态", stale is None and d.order_count() == n_before)

    d.set_dredge_locked("S1", True)
    ob = d.consider("S1", "35", "6.0", issue_seq=3)
    _check("排泥池闭锁 -> 闭锁暂缓", ob.conclusion == DOSING_BLOCKED)
    d.set_dredge_locked("S1", False)

    d.set_chemical_kg("S1", "300")
    oi = d.consider("S1", "35", "6.0", issue_seq=4)
    _check("药罐余量 < 500kg -> 余料不足待补", oi.conclusion == DOSING_INSUFFICIENT)
    d.set_chemical_kg("S1", "5000")

    on = d.consider("S2", "35", "6.0", issue_seq=1)
    _check("相邻未闭锁且料足口 -> 顺利放行强化加药", on.conclusion == DOSING_ENHANCED)

    from dataclasses import FrozenInstanceError
    immut = False
    try:
        o2.conclusion = DOSING_NORMAL
    except FrozenInstanceError:
        immut = True
    try:
        o2.snapshot["conclusion"] = "TAMPERED"
    except TypeError:
        immut = immut and True
    _check("旧批件快照凭单号不可篡改",
           immut and d.get_order(o2.order_id).snapshot["center"] == "29.0"
           and d.verify_order(o2))


def gate3():
    import random, time, resource
    print("\n=== 关卡三: 性能与内存 ===")
    rng = random.Random(11)
    n = 150_000
    e = DiagnosisEngine(EngineMode.INDEXED)
    t = time.perf_counter()
    for _ in range(n):
        sid = str(rng.randrange(int(n * 0.7)))
        seq = rng.choice([1, 1, 1, 2, 3])
        shift = "S%d" % rng.randrange(4)
        val = Decimal(rng.randint(8_000_000, 16_000_000)) / Decimal(1_000_000)
        if rng.random() < 0.03:
            val = Decimal(rng.randint(1_000_000_000, 2_000_000_000)) / Decimal(1_000_000)
        e.ingest(Sample(sid, seq, shift, val))
    for s in e.shifts():
        e.shift_stats(s)
    elapsed = time.perf_counter() - t
    _check("15 万条混杂流水两秒内", elapsed < 2.0, f"{elapsed*1000:.0f} ms")

    # 单笔刷新 (15 万单班次).
    big = DiagnosisEngine(EngineMode.INDEXED)
    for i in range(n):
        big.ingest(Sample(str(i), 1, "B", Decimal(rng.randint(10_000_000, 13_000_000)) / Decimal(1_000_000)))
    worst = 0.0
    for k in range(2000):
        sid = str(rng.randrange(n))
        t0 = time.perf_counter()
        big.ingest(Sample(sid, 2 + (k % 5), "B", Decimal(rng.randint(10_000_000, 13_000_000)) / Decimal(1_000_000)))
        worst = max(worst, time.perf_counter() - t0)
    _check("单笔校测刷新 < 1ms", worst < 1e-3, f"worst {worst*1e6:.0f} µs")

    # 独立进程内存.
    script = (
        "import random,resource,sys\n"
        f"sys.path.insert(0,{ROOT!r})\n"
        "from decimal import Decimal\n"
        "from turbidity import DiagnosisEngine,EngineMode,Sample\n"
        "rng=random.Random(11); n=150000; e=DiagnosisEngine(EngineMode.INDEXED)\n"
        "for _ in range(n):\n"
        "    sid=str(rng.randrange(int(n*0.7))); seq=rng.choice([1,1,1,2,3])\n"
        "    shift='S%d'%rng.randrange(4)\n"
        "    val=Decimal(rng.randint(8_000_000,16_000_000))/Decimal(1_000_000)\n"
        "    e.ingest(Sample(sid,seq,shift,val))\n"
        "for s in e.shifts(): e.shift_stats(s)\n"
        "print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)\n"
    )
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    peak_mb = int(out.stdout.strip().splitlines()[-1]) / 1024
    _check("独立进程峰值内存 < 128MB", peak_mb < 128, f"{peak_mb:.1f} MB")


def main():
    print("原水浊度稳健中心与波动诊断引擎 + 加药工艺审批台 —— 三关核验")
    gate1()
    gate2()
    gate3()
    print("\n全部三关核验通过 ✅")


if __name__ == "__main__":
    main()
