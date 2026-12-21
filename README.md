# PoE 2 被动通货交易系统 (`poe2-currency-quant`)

专为《流放之路 2》国际服最新挑战赛季**通货交易所（Currency Exchange）**打造的零服务器被动交易辅助工具。

- **在线访问（GitHub Pages 免费托管）**：https://littlez1205-code.github.io/poe2-currency-quant/
- **数据自动更新**：GitHub Actions 每小时自动从 GGG 官方公开 CDN 拉取最新封账快照并打包为静态 JSON 发布，无需自备服务器。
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
