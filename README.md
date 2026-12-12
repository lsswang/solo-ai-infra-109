# 原水浊度稳健中心与波动诊断引擎 + 加药工艺审批台

城区供水厂取水泵站的浊度遥测常用 **常规均值/波动** 汇总。短时强降雨或探头
挂气泡会掺入寥寥几条上千度的 **极端脏数**，把均值与波动瞬间拉高数倍甚至上百倍，
值班室误判全江浑浊、险些过量投矾。本套交付用 **稳健统计（中位数 / MAD）**
替换常规均值，配套一台 **加药工艺审批台**，把诊断结果与检修闭锁、药罐余量
结合出具投药批件。

---

## 1. 数据契约

一条遥测 `Sample`（`turbidity/engine.py`）：

| 字段 | 含义 |
|---|---|
| `sample_id` | 单次采样凭证（幂等键） |
| `correction_seq` | 校正序号（单调版本号） |
| `shift` | 取水班次归属（统计/缓存最小粒度） |
| `turbidity` | 浊度实测值（`Decimal`/float/int/str） |

**规范化**：进引擎即量化到 `1e-6` 度（`TURBIDITY_QUANTUM`，银行家舍入），之后
全程用**定点整数刻度**（tick = 浊度 / 1e-6）排序与求值，杜绝二进制浮点漂移。

**去重与最新校正值**：同一 `(shift, sample_id)` 只保留 `correction_seq` **最大**的
版本。来件序号 `<=` 已存序号视为重包/过时，**忽略且不使缓存失效**；更大序号替换
旧值（局部更新，不全量重算）。

## 2. 稳健统计口径

- **稳健中心** `center = median(x)`
- **稳健波动** `dispersion = MAD = median(|x - center|)`

中位数/MAD 都有 50% 崩溃点：只要尖峰占比 < 50%，中心恒等于清洁主体中位数，
波动维持正常量级。二者的关键性质：

| 性质 | 中心 | 波动 |
|---|---|---|
| 缩放平移 `x → a·x + b`（a>0） | `a·center + b` | `a·dispersion`（对 b 免疫） |
| 常值序列 | 原样还出该值 | `0` |
| 乱序 / 分批喂入 | 不变 | 不变 |

偶数个样本的中位数取中间两数**精确平均**（.5 tick 用 `Decimal` 承载），保证
缩放等变严格成立。

## 3. 两条可互换存储路线（`EngineMode`）

两条路线结果**逐 tick 完全一致**（`tests/test_engine.py::test_two_routes_identical`）：

1. **`INDEXED`（路线一）** — 每班次维护分块有序检索序列（`array('q')` 块，
   块大小 128）。单笔校正改值 = 局部删/插：`O(B) + O(log n)` 定位，
   实测约 **3–8 µs**。常驻索引更占空间，但单笔刷新微秒响应。
2. **`COMPACT`（路线二）** — 只紧致存 `sample_id → tick`，校正命中后对该班次
   切片 `sorted()` 局部重排求值。批量装载更省内存，单笔刷新延迟随单班样本量
   线性增长（`O(n log n)`）。

> 默认 `INDEXED`。15 万单班次下单笔刷新仍 < 10 µs，远低于 1 ms 红线。

## 4. 审批台（`DosingApprovalDesk`）

读取诊断端发布的 **稳健中心 / 波动 / 发布序号**，结合本台**独管**的：

- `dredge_locked` 排泥池检修闭锁态
- `chemical_kg` 絮凝剂药罐实时余量

判定优先级（严格 `>`）：`闭锁 → BLOCKED`；`余量 < 500kg → INSUFFICIENT`；
`center > 28 或 dispersion > 4.5 → ENHANCED`；否则 `NORMAL`。状态**按取水口
隔离**，邻口互不影响。

- **发布序号单调**：`issue_seq <= 已消费最大值` 视为错读旧序号 → 停留原态（返回
  `None`，不重开批件）。
- **批件不可篡改**：`DoseOrder` 为 frozen dataclass，`snapshot` 为
  `MappingProxyType` 只读映射，附 SHA-256 签名。每次出件冻结**签发当刻**的完整
  输入/阈值/结论/序号/时间快照；凭单号调阅永远返回同一不可变批件，后续工艺状态
  变更不影响历史批件。
- `water_blend` 字段如实记录**是否越线**（不受闭锁/料量影响），便于审计。

## 5. 高精十进制对账

`turbidity/precision.py` 提供**独立**的高精实现
`robust_center_high_precision` / `robust_dispersion_high_precision`（纯 `Decimal`，
50 位上下文）。当输入均为 1e-6 定点时，引擎结果与高精路径**逐 tick 精确相等**；
一般情形按**有效数字**（9 位）对齐。`Waterworks.reconcile(shift)` 同时给出两者。

---

## 6. 运行与核验

```bash
python3 verify.py          # 三关核验演示 (打印 PASS 证据)
python3 -m pytest -q       # 50 项测试
```

三道关卡（`tests/`）：

1. **`test_engine.py`** — 重现暴雨毛刺把常规均值/σ 拉歪数倍乃至数十倍；抗尖峰
   扫描（1%–40% 尖峰）；缩放平移等变；常值归零；乱序/分批零偏移；高精十进制
   对账；去重/过时序号；两路线一致。
2. **`test_approval.py`** — 补传越线切换强化；旧序号停留；排泥闭锁拦截；药罐
   见底拦截；邻口正常放行；旧批件不可篡改；签发当刻快照；端到端诊断→审批。
3. **`test_performance.py`** — 15 万条混杂重包+延迟校测 **< 2 s**（实测 ~0.3 s）；
   单笔校测刷新 **< 1 ms**（最坏 ~8 µs）；**独立进程**流式吸收 15 万条峰值
   RSS **< 128 MB**（实测 ~55–92 MB）。

## 7. 目录

```
turbidity/
  precision.py    定点规范化 + 独立高精基准
  engine.py       Sample / DiagnosisEngine / 两条存储路线
  approval.py     DosingApprovalDesk / DoseOrder（不可篡改批件）
  waterworks.py   Waterworks 端到端门面（诊断→发布→审批 + 对账）
verify.py         三关核验演示脚本
tests/            pytest 三道关卡测试
```
