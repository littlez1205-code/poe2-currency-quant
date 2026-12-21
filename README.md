# PoE 2 通货量化工作台 (`poe2-currency-quant`)

专为《流放之路 2》国际服**通货交易所（Currency Exchange）**打造的本地量化工作台。核心目标不是盲目寻找“纸面绝对涨幅最高”的品种，而是围绕 PoE 2 的真实瓶颈——**不可退还的金币税（`GoldPurchaseFee`）、有限本金与有限订单栏位**——综合评估**金币效率、周转耗时、盘口深度与趋势风险**，给出可直接在游戏内执行的**整数挂单置换路径**。

## 核心特性

- **官方零风控数据源**：直接增量拉取 GGG 公开 CDN 小时级成交聚合快照（`https://web.poecdn.com/api/currency-exchange/poe2/<hour_ts>`），免 OAuth、记录真实撮合成交量与盘口库存深度；自动跳过尚未封账的当期小时。
- **精确客户端金币税**：内置 `data/currency_metadata.json`（由 `scripts/export_metadata.py` 从国际服 `1.0.0.5.3` 客户端解包导出），覆盖 **724 种**可交易商品的简/繁/英名称、分类与精确 `GoldPurchaseFee`。双腿置换与三腿闭环均按实际腿数完整扣税。
- **修正 GGG 比率方向**：统一按 `p_min <= p_vwap <= p_max` 规范化 `lowest_ratio / highest_ratio`，避免跨币种方向反转。
- **多因子综合评分 & 帕累托前沿**：
  - 实盘整数挂单规划（`I Want / I Have` 均严格为整数且满足金币/本金预算）；
  - 4 维评分：**金币效率 / 周转速度 / 安全稳健 / 省心易挂**，支持 4 种预设权重与滑块微调；
  - 自动识别**单边缺买盘、下跌接刀风险、低频断档、高波动虚高价差、周转偏慢**等陷阱；
  - 提供**双边挂单置换（主策略）、三角闭环套利（3 跳）、超跌均值回归（Z ≤ -1.3）**三类引擎。
- **严格零前视滚动回测**：模拟 PoE 2 **撤单不退金币**机制，直观对比「多因子综合策略」与「盲目追最高纸面收益」的成交率、废金占比、最大回撤与实际每万金净收益。

## 快速开始

```bash
# 1. 创建虚拟环境并安装（复用系统 numpy/requests）
python3 -m venv --system-site-packages .venv
.venv/bin/pip install --no-build-isolation --no-deps -e .

# 2. 增量同步最近 36 小时官方 CDN 数据到 data/quant.sqlite3
.venv/bin/poe2-quant sync --hours 36

# 3. 命令行查看最优金币置换榜 / 跑回测
.venv/bin/poe2-quant rank --base exalted --gold 50000 --capital 100 --profile balanced --top 15
.venv/bin/poe2-quant backtest --base exalted --window 12 --profile balanced

# 4. 启动本地 Web 量化看板
.venv/bin/poe2-quant serve --host 127.0.0.1 --port 8765
```

浏览器打开 `http://127.0.0.1:8765` 即可使用。

## 测试

```bash
.venv/bin/pytest -q
```

## 更新客户端解包元数据

当国际服发布新补丁时，可从解包目录重新生成 `data/currency_metadata.json`：

```bash
python3 scripts/export_metadata.py <kb-unpack目录> --out data/currency_metadata.json --t2s <t2s.js路径>
```
