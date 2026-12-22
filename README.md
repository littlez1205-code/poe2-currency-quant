# PoE 2 被动通货交易系统 (`poe2-currency-quant`)

专为《流放之路 2》国际服最新挑战赛季**通货交易所（Currency Exchange）**打造的零服务器被动交易辅助工具。

- **在线访问（GitHub Pages 免费托管）**：https://littlez1205-code.github.io/poe2-currency-quant/
- **数据自动更新**：GitHub Actions 计划在每小时第 9、29、49 分钟检查已发布的行情，落后时从 GGG 官方 CDN 拉取快照并发布，无需自备服务器。
- **隐私与独立账本**：在线版将你的仓位、挂单与历史结算保存在当前浏览器的 `localStorage` 中，不同访客互不干扰，打开即用。

## 核心特点

- **只做最新挑战赛季**：自动识别当前活跃挑战赛季（排除 `Standard` / `Early Access` / `HC` / 私享服），页面无需选择赛季。
- **全自动刷新 + 挂单状态联动**：
  - 浏览器切回窗口与定时静默同步最新快照；
  - 在途总单数上限 `5` 笔、待动手订单 `≥ 3` 笔时暂停推新买单；
  - 刚撤单的标的进入 45 分钟冷却期不立刻原样重推；
  - 多币种（`D / C / E`）均衡分配，单笔软上限约 `6,000 E / 12 万金`。
- **对照游戏 Faustus 左右栏的双步执行卡**：
  - 清楚列出「第 1 步买单：`左 · 我需要 (I Want)` ⇄ `右 · 我拥有 (I Have)`」与第 2 步卖出预告；
  - 买入成交后按区间**保守下沿**推算可用仓位并转为待售持仓；第 2 腿卖单撤单自动回退为待售持仓而非退回 `E`；
  - 历史轮次结算支持一键清空（行内两步防误触确认）。
- **金币税不计入盈亏**：内置 `data/currency_metadata.json`（国际服 `1.0.0.5.3` 解包 724 种商品的精确 `GoldPurchaseFee`），按“换回数量 × 单件基础税”计算归一化金币权重，仅用于排序压低高耗金路径。

## 本地运行（可选）

页面自动识别运行环境：托管在 GitHub Pages 时走纯静态 JSON + `localStorage`；本地运行 Python 服务时走 SQLite 接口：

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install --no-build-isolation --no-deps -e .
.venv/bin/poe2-quant sync --hours 72
.venv/bin/poe2-quant serve --host 127.0.0.1 --port 8765
```

## 手动构建静态包

```bash
.venv/bin/poe2-quant export-static --sync --hours 72 --out site
```

## 测试

```bash
.venv/bin/python3 -m pytest -q
node --check src/poe2_quant/static/engine.js
node --check src/poe2_quant/static/app.js
```

## 国际服通货名称与图标

页面使用游戏数据中的繁体中文和英文原名。按物品 ID 关联同版客户端的 BaseItemTypes 和 ItemVisualIdentity，以 DDSFile 为准。GGG 交易目录中的英文名和图像路径均匹配时使用官方链接，否则通过 PoE2DB CDN 加载对应的 WebP。图片加载失败时保留文字。更新解包数据后，确保旁边有 poe2-ai-qa 主分支的 public/js/t2s.js，再在仓库根目录重新生成两种部署方式共用的目录。

```bash
curl -fsSL https://www.pathofexile.com/api/trade2/data/static -o /tmp/poe2-trade-static.json
git clone --depth 1 --branch kb-unpack https://github.com/littlez1205-code/poe2-ai-qa.git /tmp/poe2-unpack
python3 scripts/export_metadata.py /tmp/poe2-unpack --t2s ../poe2-ai-qa/public/js/t2s.js
python3 scripts/export_currency_labels.py /tmp/poe2-trade-static.json /tmp/poe2-unpack
```


## 更新验证

- [定时检查记录](https://github.com/littlez1205-code/poe2-currency-quant/actions/workflows/market-clock.yml?query=event%3Aschedule) 只列出 GitHub 定时触发。状态已最新时跳过发布，检查仍会留有记录。
- [最近发布信息](https://littlez1205-code.github.io/poe2-currency-quant/data/status.json) 的 trigger 保留 GitHub 原始事件。source 区分 schedule 定时、backup 备用、push 代码发布和 manual 人工更新。仓库机器人调用自动归为备用。外部定时脚本使用个人账号时请调用 `gh workflow run market-clock.yml -R littlez1205-code/poe2-currency-quant -f backup=true`，否则与人工点击无法区分。页面右上角行情时间的悬停提示分开显示后台生成和浏览器检查时间。
- 只有通过检查、测试和数据验证的版本才会部署。失败时保留现有站点。浏览器在前台每 30 秒检查版本，收到更新后重新计算，保留本地账本。
- 在安装 Python 3.12、Chrome 和 Node 22 的环境中，先安装依赖 `pip install -e . pytest playwright`，然后依次运行 `python -m pytest -q`、`node tests/market_freshness.cjs`、`node --test tests/refresh.test.cjs` 和 `python -m tests.browser_refresh`。

### 行情备用触发

本仓库的 `market-watchdog.yml` 使用独立的 GitHub 环境 `market-delay`，等待规则设为 10 分钟，无人工审批。每次等待结束后先通过 workflow_dispatch 排队下一次检查，再核对线上 status.json。仅当数据落后且没有发布正在运行时补触发 market-clock。主定时任务仍保留。采集窗口为最近 72 个完整小时，未封账数据不入库。

- 同一时间只运行一条备用链。每小时第 37 分钟的 cron 或手动运行可恢复中断的链。若等待不足 9 分钟会停止续排，防止误删环境导致高频运行。
- 关闭备用链可在 Actions 中禁用 Market freshness watchdog 并取消剩余等待任务。环境配置保存在 GitHub 仓库设置中，复制仓库时不会随 Git 自动迁移。
- 检查间隔还受 GitHub 队列、Pages 发布及 GGG 封账时间影响。备用任务使用仓库内置令牌，仅需 contents: read 与 actions: write。无需本机常驻服务。
