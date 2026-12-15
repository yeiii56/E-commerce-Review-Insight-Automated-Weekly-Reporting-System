# 呈现层交付 · Dashboard & Automated Weekly Report

> 负责人：羊翊宁（Front End & Visualisation）
> 所属项目：E-commerce Review Insight and Automated Weekly Operations Reporting System
> 对应 Project Plan 第 6 节职责：**Dashboard & drill-down interaction, weekly report pages, CloudStudio / EdgeOne deployment**

本目录是四层架构中的**第④层（呈现层）**。它不重新实现任何抽取或聚合逻辑，
而是直接复用数据工程组的 `chm.aggregate`（日粒度汇总、风险分、告警）与
SQLite 仓库，把结论变成可交互看板和可打印的周报。

```
SQLite 仓库 (data/chm.db)
      │  service.py        只读查询层（KPI / 矩阵 / 趋势 / 证据下钻）
      ▼
server.py              REST API + 静态托管   ←→   static/  (HTML + ECharts)
      │
      ▼  build_static.py
site/                  纯静态包（data/bundle.json，可直接上 EdgeOne Pages）
```

---

## 1. 交付物

| 文件 | 作用 |
|---|---|
| `service.py` | 只读数据服务：概览（含环比）、方面榜、`aspect × sentiment` 矩阵、严重度直方图、趋势（日/周/月）、商品排行榜、证据下钻 join 原文 |
| `weekly.py` | 自动周报：Top3 问题 + 原文佐证 + 建议动作/责任人/优先级 + 环比改善 + 重点观察商品，附 Markdown 渲染 |
| `server.py` | 仅用标准库的 HTTP 服务：`/api/*` 返回 JSON，`/` 托管静态页，默认绑定 `0.0.0.0` |
| `build_static.py` | 导出静态包到 `site/`，无需 Python 后端即可访问 |
| `static/` | 前端：index.html、css、js（原生 JS），`vendor/echarts.min.js` 已内置（离线可用） |

## 2. 启动方式

```bash
cd <项目根>                        # 仓库根，chm/ 包的上级目录

python dashboard/server.py                     # 本机访问：http://127.0.0.1:8777
python dashboard/server.py --port 8080         # 换端口
python dashboard/server.py --host 0.0.0.0      # 默认值，局域网/其他电脑可访问
python dashboard/server.py --db <其它路径/chm.db>
```

环境变量：`CHM_DB` 指定数据库路径。停止服务：`Ctrl + C`。

### 让其他电脑也能打开（同一 Wi-Fi / 校园网）

```bash
python dashboard/server.py --host 0.0.0.0 --port 8777
```

控制台会打印类似 `http://192.168.1.23:8777/` 的地址，同网任何人（含手机）直接打开即可。
若打不开，99% 是 Windows 防火墙拦了入站：以管理员身份执行一次即可放行——

```powershell
New-NetFirewallRule -DisplayName "CHM Dashboard 8777" -Direction Inbound -Protocol TCP -LocalPort 8777 -Action Allow
```

### 让别人在任何网络都能打开（云端）

数据库 240 MB 不适合上传，所以云端用**静态包**：

```bash
python dashboard/build_static.py                # -> dashboard/site/（约 4.6 MB）
python -m http.server 8080 --directory dashboard/site   # 本地验证
```

`site/` 是纯静态资源（HTML/CSS/JS + `data/bundle.json`），可直接部署到
EdgeOne Pages / GitHub Pages / 对象存储，或用 CloudStudio 沙箱的静态方式托管。
静态包默认导出「近 90 天 + 全部时间」×「全部商品 + Top 8 商品」共 18 种组合，
页面右上角会显示「静态包模式」。需要更多组合：

```bash
python dashboard/build_static.py --top-products 15 --windows "90d,365d,all" --evidence-per-aspect 20
```

## 3. 接口清单

全部 GET，参数通用：`product`（`__ALL__` 或 SKU）、`start`、`end`、`window`（`30d/90d/365d/all`，省略 start/end 时生效）。

| 端点 | 说明 |
|---|---|
| `/api/meta` | 课程/团队信息、方面分类法、商品列表、时间窗、数据更新时间 |
| `/api/overview` | KPI + 与等长上一窗口的环比 |
| `/api/aspects` | 方面榜：提及、情感构成、严重度、风险分、样例原文、严重度直方图 |
| `/api/trend?gran=day\|week\|month` | 各方面时间序列（差评率 / 提及量 / 风险分 / 严重度前端可算） |
| `/api/volume` | 评论量、平均星级序列 |
| `/api/compare?days=30` | 当前窗口 vs 等长上一窗口的 Δ差评率 |
| `/api/alerts` | 严重/警告/突增三类自动告警 |
| `/api/products?limit=N` | 商品健康度：评论数、评分、差评率、Top3 负面方面、风险分 |
| `/api/evidence?aspect=&sentiment=&min_severity=&q=&limit=&offset=` | 证据下钻，join 回完整评论原文 |
| `/api/weekly` | 自动生成的运营周报数据 |
| `/api/health` | 健康检查 |

## 4. 页面功能（对应 Project Plan §5 验收项）

- **总览看板**：6 个 KPI（含环比）、方面风险排行榜、`aspect × sentiment` 矩阵热力图、
  趋势（日/周/月切换 + 差评率/提及量/风险分/严重度切换）、评论量与评分双轴图、环比 Δ、自动告警。
- **商品与问题**：商品气泡分布（评论数对数 × 差评率，气泡=风险分，点击即筛选）、
  最多 4 个商品的多方面对比柱状图、商品明细表。
- **证据下钻**：任意图表点一下 → 定位到该方面/情感的原始评论，逐字证据在原句中高亮，
  支持关键词搜索、严重度过滤、翻页。看板上的每个结论都能追回原文。
- **自动周报**：Top3 问题（含优先级 P0/P1/P2、责任方、建议动作、原文佐证）、
  环比改善项、重点观察商品表、告警摘要；**「导出 / 打印周报」**按钮直接调起打印，
  浏览器「另存为 PDF」即可放进中期报告附录。
- 顶部/页脚内置课程信息、团队成员与数据来源署名，截图可直接用于报告。

## 5. 与其它层的关系

- 数据源：`Chinese-Herbal-Medicine-Sentiment`（OpenModels, HuggingFace, MIT）。
- 抽取层（`chm_llm/llmx`）与规则基线（`chm/aspects.py`）共用同一套输出 schema
  `{aspect, sentiment, severity, evidence, actionable}`，落库后本层无需改动即可同时呈现
  `rule-v1` 与 LLM 两种抽取结果；切换只需把 `aspect_mentions.extractor` 纳入筛选。
- 本层只读，不写库：重跑 pipeline 后刷新页面即为最新数据。

## 6. GitHub 合并与公开 Demo

**公开 Demo · API 模式（推荐，全量 230717 条评论 + 259 商品，实时点击下钻）**  
<http://0ad1d5cd1d5a4b7fba77db5b93c69811.codebuddy.cloudstudio.run>

云端用原始 parquet 通过 `chm.cli`（init-db → ingest → extract → stats）重建了**完整数据库**，未做任何抽样或压缩：
reviews 230888 / mentions 368716 / 259 个商品全部可点，点气泡、切商品、热力图下钻都是实时查询。
若只需纯静态部署（无需后端/数据库），用 `python dashboard/build_static.py` 生成 `site/`，其中气泡点击仅对预置的 Top8 商品有效，其它商品会给出提示。

部署的是 `dashboard/site/` 静态包（含 `data/bundle.json`），无需后端和 240 MB 的 `chm.db`。
任何改动前端后，先同步到 `site/` 或在能访问 `chm.db` 的环境执行 `python dashboard/build_static.py`。

**合并到小组 GitHub 仓库**

```bash
# 在小组仓库根目录（与 chm_sentiment/ 同级）放入 dashboard/ 目录后
git add dashboard/
git commit -m "feat(dashboard): portable paths, printable weekly report, heatmap sizing"
git push origin <你的分支>
# 然后在 GitHub 上开 Pull Request，至少一位组员 review 后合并到 main
```

- 代码已位置无关：`service.py / weekly.py / server.py / build_static.py` 会自动查找 `chm_sentiment/chm`；
  若仓库目录结构不同，设置环境变量 `CHM_PYTHON_PATH=<包含 chm/ 的目录>` 即可。
- `dashboard/.gitignore` 已排除 `*.db`、`__pycache__/`、临时文件，不会把 LFS 指针或本地缓存提交上去。
- 全部代码不含真实 API 密钥；LLM 部分的密钥只从 `DEEPSEEK_API_KEY` 环境变量读取，与本看板无关。

**打印 / PDF 验收**

点击右上角「导出 / 打印周报」会自动切到周报页并调起浏览器打印，选择「另存为 PDF」即可。
打印样式已修正：只显示周报面板（不再整页空白），A4 分页避免卡片被截断，热力图行数多时容器自动增高。
