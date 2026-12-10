# LLM 抽取层 · 交付说明

> 负责人：叶晶菁（LLM Engineering）
> 所属项目：E-commerce Review Insight and Automated Weekly Operations Reporting System
> 对应 Project Plan 第 6 节职责：**Prompt and schema design, batch extraction pipeline, gold set annotation and evaluation**

本目录是项目四层架构中的**第②层（抽取层 / Extraction Layer）**的完整实现。
它把一条非结构化的中文评论，变成结构化的 aspect 级别问题条目，并提供
可复算的评测框架来证明抽取质量。

---

## 0. LLM Engineering 提交说明（llm-engineering 分支）

### 0.1 功能与目录结构

本目录是独立抽取层，只依赖 `chm_sentiment` 产出的 SQLite（`reviews` / `products`），
不修改数据工程组源码。目录结构：

```
chm_llm/
├── llmx/                       # 核心包
│   ├── config.py               # 模型 registry、DB/cache/gold 路径、taxonomy
│   ├── prompts.py              # system/user prompt、few-shot 范例库、zero-shot 分支
│   ├── schema.py               # 输出校验：12 aspect / sentiment / severity / evidence / actionable
│   ├── extract.py              # 批处理、重试、缓存、落库；LLM 四表 DDL 定义于此
│   ├── providers/__init__.py   # OpenAI 兼容 provider（DeepSeek 等）+ local-sim
│   ├── goldset.py              # 默认读 Round1 正式金标；写工作流仍指向旧集
│   ├── evaluate.py             # aspect+情感 F1、schema validity、时延、成本
│   ├── cli.py                  # extract / evaluate / ab / report / gold / bench
│   ├── report.py               # 指标 JSON / Markdown 输出
│   ├── rules.py                # 规则基线桥接（local-sim / preannotation）
│   ├── bench.py                # 吞吐基准
│   └── hand_labels.py          # 旧金标人工标签源码（历史，勿用于评估）
├── tools/                      # evaluate_round1.py 等 4 个脚本
├── tests/                      # 74 个测试（test_llmx 24 / test_pipeline 39 / test_round1 11）
├── data/gold/                  # 正式 + 历史 Gold Set、标注指南
├── data/cache/responses.jsonl  # 历史真实 API 原始响应（禁重跑 API 时的复现依据）
├── data/pricing.json
├── README.md
└── requirements.txt
```

### 0.2 DeepSeek Flash 配置

- 模型 key：`deepseek-flash`（registry 见 `llmx/config.py`）；base URL `https://api.deepseek.com`；
  OpenAI 兼容 `/chat/completions`，`temperature=0.0`，`thinking={"type":"disabled"}`，
  `response_format={"type":"json_object"}`（DeepSeek 不支持 strict `json_schema`）。
- 密钥只从环境变量 `DEEPSEEK_API_KEY` 读取，**不写入任何文件**；shell 示例：

  ```bash
  export DEEPSEEK_API_KEY=sk-xxx        # 替换为自有密钥，勿提交
  ```

- 默认模型仍是 `local-sim`（离线模拟器）；真实调用必须显式 `--model deepseek-flash`。

### 0.3 Gold Set 正式评估口径

| 文件 | reviews | mentions | 地位 |
|---|---:|---:|---|
| `data/gold/gold_set_round1.jsonl` | 120 | **208** | **唯一正式评估基准**；默认路径 |
| `data/gold/gold_set.jsonl` | 120 | 238 | 历史版本（`yjj-hand-annotated`），**不是正式基准**，仅供 `--gold` 显式切换 |

正式集 SHA256：`6d8eb8216b0668c79f0c04607cb4178d706b5d0c6e967c960354b25ab7159ef2`。
`goldset.read_gold()`、`cli extract --gold-only`、`cli evaluate / ab / report`、
`tools/evaluate_round1.py` 默认全部读 Round1；`--gold` 可显式指定其他集。
**任何对外 F1 必须注明基于 208 口径。**

### 0.4 Run29 / Run30 实验结果（同一 208 口径）

| 指标 | Run29 Few-shot | Run30 Zero-shot |
|---|---:|---:|
| 预测 mentions | 218 | 220 |
| TP / FP / FN | 176 / 42 / 32 | 178 / 42 / 30 |
| Micro Precision | 0.8073 | 0.8091 |
| Micro Recall | 0.8462 | 0.8558 |
| **Micro-F1** | **0.8263** | **0.8318** |
| Macro-F1 | 0.7977 | 0.8164 |
| Aspect-F1 | 0.8592 | 0.8598 |
| Severity MAE | 0.216 | 0.191 |
| Schema validity | 12/12 | 10/10 |

结论：两组效果基本持平，**few-shot 的 8 条示例未带来可证实提升**。
Run29 有 10/12 批次命中缓存，其成本/时延不可与全真实调用的 Run30 直接比较。

### 0.5 本地评估与测试（不调用 API、不覆盖历史报告）

```bash
# 复现 Run29 / Run30（只读 stdout，不写库、不写报告）
python tools/evaluate_round1.py --run 29
python tools/evaluate_round1.py --run 30

# 单元测试（74 个，纯本地）
python tests/test_llmx.py
python tests/test_pipeline.py
python tests/test_round1.py
```

> 不要用 `python -m llmx.cli report` 做对比：它会重写 `data/reports/llm_metrics.json`
> 等历史报告。Run29/30 的评估脚本只打印，不落盘。

### 0.6 数据库要求（四张 LLM 表）

LLM 表与规则表在**同一个 SQLite** 中，由 `llmx/extract.py::LLM_SCHEMA_SQL`
通过 `CREATE TABLE IF NOT EXISTS` 幂等创建；`chm_sentiment/chm/schema.sql` 不含它们：

| 表 | 用途 |
|---|---|
| `llm_runs` | run 审计：模型、prompt 策略、token、成本、有效率 |
| `llm_mentions` | 预测结果：aspect / sentiment / severity / evidence / actionable / run_id |
| `llm_raw_responses` | 原始响应与缓存标记（复现依据） |
| `llm_review_status` | 每条评论处理状态（唯一键不含 run_id） |

四表均有外键指向 `reviews(id)` / `products(product_id)`，`llm_mentions.extractor='llm-v1'`
与规则表 `aspect_mentions.extractor='rule-v1'` 物理隔离。交付 DB 必须保留 Run29（218 条）
与 Run30（220 条）记录；DB 约 260 MB，仓库用 Git LFS 管理，不能当普通文件提交。

---

## 1. 交付物清单

| 交付物 | 位置 | 说明 |
|---|---|---|
| 固定输出 Schema | `llmx/schema.py` | aspect / sentiment / severity / evidence / actionable，含校验与容错修复 |
| Prompt 设计 | `llmx/prompts.py` | system prompt、aspect 分类说明、severity 评分标准、few-shot 范例库、zero-shot / few-shot 两种策略 |
| Provider 抽象 | `llmx/providers/__init__.py` | OpenAI 兼容端点（DeepSeek / 混元 / Qwen / OpenAI）+ 离线模拟器；**错误可重试性分类** |
| 批处理抽取管线 | `llmx/extract.py` | 批处理、并发、重试、缓存、限流、运行审计、结果落库 |
| 金标准集 | `data/gold/` | **正式基准 `gold_set_round1.jsonl`：120 条 / 208 mentions**；历史 `gold_set.jsonl`（238）非基准；附标注工具与校验，见 0.3 / 5.3 |
| 评测框架 | `llmx/evaluate.py` | aspect 级情感 F1、schema 有效率、时延、成本 |
| 吞吐基准 | `llmx/bench.py` | 5,000 条 / 30 分钟验收项的测算工具 |
| 指标报告 | `data/reports/`（未随本次提交） | 自动生成；历史报告为旧口径，勿与 Run29/30 混用 |
| 单元测试 | `tests/` | **74 个用例**：`test_llmx.py`（24，schema / prompt / 指标）、`test_pipeline.py`（39，重试 / 统计 / 缓存 / Parser 修复）、`test_round1.py`（11，标注流程 / 默认 208 口径） |

---

## 2. 固定输出 Schema

全系统唯一约定的输出格式（与数据工程组的规则基线 `rule-v1` 完全一致，
保证两者可直接对比）：

```json
{
  "aspect": "Logistics",
  "sentiment": "Negative",
  "severity": 3,
  "evidence": "物流太慢了，下单到收货等了九天",
  "actionable": true
}
```

| 字段 | 取值 | 说明 |
|---|---|---|
| `aspect` | 12 个固定枚举 | Efficacy / Quality / Taste / Packaging / Logistics / Freshness / Price / Authenticity / Service / SideEffect / Description / Usage |
| `sentiment` | `positive` / `neutral` / `negative` | 该 aspect 的极性 |
| `severity` | 1–5 整数 | **问题严重度**，不是情感强度：正向=1，中性=2，负向=3，严重词+2，程度副词+1，上限 5 |
| `evidence` | ≤ 60 字符 | **必须**是评论原文的逐字片段，可直接下钻到原评论 |
| `actionable` | 布尔 | 运营本周是否可修；`Price` 恒为 `false`（定价是经营决策，不是可修项） |

`schema.py` 除 JSON Schema 外，还强制两条 JSON Schema 表达不了的业务规则：

1. **evidence 必须是原文逐字片段** —— 保证看板任何结论都能下钻回原文；
2. **一条评论中同一 aspect 最多出现一次** —— 与仓库 `aspect_mentions`
   表 `(review_id, aspect)` 唯一键对齐，避免重复计数。

---

## 3. Prompt 设计

### 3.1 System prompt 的组成

```
角色设定 → aspect 分类法（含中文释义）→ 极性判定规则 → severity 评分标准
→ actionable 判定规则 → evidence 引用规则 → 输出契约 → 零 aspect 处理
```

关键设计：**severity 采用"问题严重度"而非"情感强度"**，与数据工程组
`chm/aspects.py` 的 `severity_of()` 口径完全对齐。否则 LLM 与规则基线
就是在用两把不同的尺子量，评测数字失去意义。

### 3.2 Few-shot 范例库

`llmx/prompts.py` 中 `FEW_SHOT_EXAMPLES` 收录 8 个**真实数据**中的样例，
刻意覆盖难例：

| 样例 | 考点 |
|---|---|
| 发货快 + 颜色喜欢 + 性价比高 | 一条评论多 aspect，拆成 3 条 |
| 物流太慢等了九天 | 单一负向，severity=4 |
| 用了过敏长痘痘 | 副作用识别，severity=5 |
| 茯苓茶日期新鲜 | 正向 + evidence 精确截取 |
| 包装破损盒子压扁 | 一个 aspect 内的严重度判断 |
| 感谢京东感谢商家 | **零 aspect → 空数组**（防硬凑） |
| 客服一直不回复 | 服务类负向 |
| 这家是正品 | 正品真伪（否定式陷阱的反例） |

### 3.3 Zero-shot vs Few-shot

两者的**分类法、评分标准、输出契约完全相同**，唯一差异是有没有范例。
这样 A/B 对比测出来的差距就只归因于"例子本身"这一个变量。

---

## 4. 批处理抽取管线

```
reviews 表 (is_informative=1)
      │  fetch_reviews  —— 支持 limit / product / 时间范围 / 指定 id
      ▼
分批 (默认 10 条/请求) + 构造 prompt
      │
      ▼
ResponseCache  —— 按 (model | prompt_style | prompt_version | 请求体) 哈希
      │            命中则直接复用，0 成本、0 延迟
      ▼
Provider.complete  —— 并发执行 (默认 8 路)
      │            失败 → 指数退避重试 (默认 3 次)
      ▼
parse_batched  —— 宽松 JSON 解析 → 字段强制归一 → 逐条校验
      │            单条 mention 损坏只丢这一条，不影响同批其他条
      ▼
llm_mentions 表 + llm_raw_responses 表（原始响应全留档，可复算有效率）
```

### 为什么这样设计

- **批量**：system prompt 很长（few-shot 约 1,800 token），摊到 10 条评论上
  才能把单条成本压到 ¥0.01 以内。
- **缓存**：按内容哈希，换 prompt 自动失效、换模型不会串味。二次运行
  零成本，任务中断后可断点续跑。
- **原始响应留档**：验收标准里的"schema 有效率 ≥ 98%"必须能从日志**复算**，
  而不是口头声明。`llm_raw_responses` 保存了每一次请求的原文、attempts、
  valid 标记和 problems 列表。
- **落库到新表**：`llm_mentions` 与数据工程组的 `aspect_mentions` 并存，
  **不覆盖** `rule-v1` 的结果，两条路线可以随时对比，也避免两个 workstream
  改同一个 schema 造成合并冲突。

### 新增表

| 表 | 内容 |
|---|---|
| `llm_runs` | 每次运行的审计：模型、prompt 策略、耗时、token、成本、有效率 |
| `llm_mentions` | 抽取结果，(run_id, review_id, aspect) 唯一 |
| `llm_raw_responses` | 原始模型响应 + 校验问题清单 |
| `llm_review_status` | **每条评论一行**的结果台账：成功/失败、错误文本、重试次数 |

`llm_review_status` 以 `(model, prompt_style, review_id)` 唯一，作用有二：
1. **跳过已处理**：`--skip-done` 时，已经成功的评论不再重复调用模型；
2. **保留失败原因**：provider 级失败没有响应体，错误文本只能存在这里。

> 建表语句是 `CREATE TABLE IF NOT EXISTS`，只新增不改动；
> 已有表和已有数据不受影响。

---

## 4.1 错误处理与重试

### 错误分级

`llmx/providers/__init__.py` 把所有失败归一为三种类型：

| 错误 | 何时发生 | 可重试 |
|---|---|---|
| `RetryableProviderError` | 超时、连接失败、DNS 失败、HTTP 408/425/429/5xx | ✅ |
| `NonRetryableProviderError` | HTTP 400/401/403/404、响应非 JSON、未知异常类型 | ❌ |
| `ProviderError` | 基类，`retryable = False` | 视子类 |

判断依据是 `is_retryable_status()` 和 `is_retryable_transport()`：

```
4xx（除 408 / 425 / 429）  → 永久性错误，不重试
5xx、408、425、429          → 瞬时错误，重试
超时 / 连接被拒 / DNS 失败  → 瞬时错误，重试
```

**一个 401（API Key 失效）只会发出 1 次请求**，而不是重试 3 次。

### 两条重试路径不叠加

| 层 | 负责 | 预算 |
|---|---|---|
| Provider 内部 | **传输层**失败（网络、5xx、429） | `max_retries`（默认 3） |
| Extractor 外层 | **内容层**失败（JSON 截断、schema 违规、provider 未重试的错误） | `max_retries`（默认 3） |

provider 用 `retries_transport = True` 声明"我自己重试传输错误"，
extractor 据此**不再重复调用**——否则两层相乘，一次失败会打出 9 次请求。
实测：修复前 `max_retries=3` 会产生 9 次 HTTP 请求，现在最多 3 次。

### 失败一定被记账

无论批次是**解析失败**还是**抛异常**，它的每条评论都会落到
`reviews_failed`，并在 `llm_review_status` 里留下错误文本。
并发模式下某个批次崩溃时，该批评论不会从统计里消失。

---

## 5. 金标准集（人工标注）

> **默认评估口径（重要）**：正式金标准集为
> `data/gold/gold_set_round1.jsonl` — **120 条评论 / 208 个 Gold mentions**，
> SHA256 `6d8eb8216b0668c79f0c04607cb4178d706b5d0c6e967c960354b25ab7159ef2`。
> `llmx.goldset.GOLD_FILE` 已指向该文件，`extract --gold-only`、`evaluate`、
> `ab`、`report` 以及 `tools/evaluate_round1.py` 全部默认使用它。
> 旧集 `data/gold/gold_set.jsonl`（120 条 / 238 mentions）仅作保留，
> **不是**官方评估基准；需要时可用 `--gold <path>` 显式指定。
> Run29（Few-shot，218 预测 mentions，Micro-F1 0.8263）与
> Run30（Zero-shot，220 预测 mentions，Micro-F1 0.8318）均在同一 208 口径下评测。

### 5.1 抽样策略

`goldset.sample_reviews()` 做**分层抽样**，不是均匀随机：

| 分层 | 目标占比 | 理由 |
|---|---|---|
| 负向（1–2 星） | 35% | 真实语料 75% 是五星好评，均匀抽样会让 F1 数字失去意义 |
| 中性（3 星） | 25% | 边界情况，考察"该不该抽、抽哪个" |
| 正向（4–5 星） | 40% | 运营日常最常见的一类 |

这一轮抽样产出 120 条样例。旧集 `data/gold/gold_set.jsonl` 含 238 条 mention
（5 条零 aspect）；官方 Round1 集 `data/gold/gold_set_round1.jsonl` 含 208 条。

### 5.2 标注来源（重要）

旧集 `data/gold/gold_set.jsonl` 中的标签是**逐条人工阅读原文后写下的**
（`llmx/hand_labels.py`），**不是**规则基线输出的复制。
但按项目决定，**官方评估口径以 Round1 集（208 mentions）为准**，
旧集只作历史留存，不作为任何对外 F1 的分母。

这一点很关键：规则基线是 LLM 抽取器**被评测的对象**，如果金标准直接抄它，
F1 就是自己和自己比，恒等于 1，评测框架就失去意义了。

`tools/build_gold_from_hand_labels.py` 在写入前会强制校验：
- evidence 必须是原文逐字子串
- aspect 必须在 12 类分类法内
- 同一评论不得有重复 aspect
- `Price` 不得 actionable
- severity 必须在 1–5

任何一条不通过就拒绝写文件。校验器在开发过程中确实拦下了两处
evidence 跨小句的错误。

### 5.3 Round 1 人工标注（重建金标准集）

旧的金标准集标签由我先写，可信度不够。这一轮**从空白表重来**，
由**一名标注者**独立完成，不再要求第二位标注者复核，
也不计算标注者间一致性。

```bash
# 1. 生成空白标注表（20 条）
python tools/make_round1_sheet.py

# 2. 填 data/gold/manual_annotation_round1.csv（口径见 ANNOTATION_GUIDE.md）

# 3. 预检查（只校验，不写任何文件）
python tools/import_manual_round1.py --check

# 4. 正式导入 -> 生成独立的 manual_round1_mentions.csv + gold_set_round1.jsonl
python tools/import_manual_round1.py

# 5. 用真实模型跑一次抽取，然后用 round-1 集评测
export DEEPSEEK_API_KEY=sk-xxx
python -m llmx.cli extract --model deepseek-flash --prompt-style few-shot --gold-only
python tools/evaluate_round1.py --run <run_id>
```

填表格式（每行一条 mention，字段以 `|` 分隔）：

```
Logistics|negative|4|true|物流太慢了，等了九天
Taste|positive|1|false|味道好闻
```

`import_manual_round1.py` 在写入前会强制校验：aspect 在 12 类之内、
sentiment 合法、severity 1–5、actionable 为 true/false、
**evidence 是原文逐字连续片段**、五列 `|` 数量一致、同一 aspect 不重复、
`Price` 不可 actionable。**任何一条不通过就整份拒绝写入。**

`evaluate_round1.py` 有两道保护：金标准里没有人工标注行 → 拒绝出分；
这次 run 没覆盖金标准评论 → 拒绝出分。若 run 来自离线模拟器 `local-sim`，
会打出醒目的 "SIMULATION TEST" 横幅，明确说明这不是模型性能。

**注意：`gold import` / `gold preannotate` / `build_gold_from_hand_labels.py`
只会写入旧集 `gold_set.jsonl`，不会覆盖官方 Round1 集。**
`gold template` / `gold import` 也只读取旧集，保持标注工作流原有行为。

若要用其他金标准集做实验（例如复现旧口径），所有读取入口都支持显式覆盖：

```bash
python -m llmx.cli evaluate --run 29 --gold data/gold/gold_set.jsonl
python -m llmx.cli ab --run 29 --run 30 --gold data/gold/gold_set.jsonl
python -m llmx.cli report --gold data/gold/gold_set.jsonl
python -m llmx.cli extract --gold-only --gold data/gold/gold_set.jsonl
python tools/evaluate_round1.py --run 29 --gold data/gold/gold_set.jsonl
```

---

## 6. 评测框架

### 6.1 主指标：Aspect 级情感分类 F1

匹配规则：预测条目要 **aspect 与极性同时命中** 才算 TP。
采用二分匹配，单条预测不会被重复计分；极性错误记为 1 个 FP + 1 个 FN，
不会被"部分正确"蒙混过去。

同时输出三个数：

| 指标 | 含义 | 用途 |
|---|---|---|
| `micro_f1` | 全局 aspect+极性 F1 | **验收主指标**（目标 ≥ 0.75） |
| `macro_f1` | 各 aspect F1 的均值 | 防止 `Taste` 这类高频项掩盖 `SideEffect` |
| `aspect_f1` | 忽略极性、只看 aspect 找对没 | 区分"找错方面"和"极性判错" |

### 6.2 其他指标

- **schema 有效率**：从 `llm_raw_responses` 的 `valid` 标记复算
- **severity MAE**：1–5 量表上的平均绝对误差
- **actionable 混淆矩阵**：TP/FP/FN/TN
- **时延 p50 / p95**、**单条成本**

### 6.3 A/B 对比

```bash
python -m llmx.cli ab
```

输出对照表：model × prompt 策略 → F1 / 有效率 / 时延 / 成本。
这正是 Plan 里 P1 项"Prompt A/B testing and metrics panel"所需的数据。

---

## 7. 怎么跑

```bash
cd chm_llm
pip install -r requirements.txt

# 单元测试（53 个用例，全部离线）
python tests/test_llmx.py        # 19 个：schema / prompt / 指标 / 标注
python tests/test_pipeline.py    # 25 个：provider 重试、extractor 统计、缓存、落库
python tests/test_round1.py      # 9 个：Round 1 单人标注流程、导入校验、评测保护

# 初始化（幂等，只建 LLM 侧的四张新表）
python -m llmx.cli init-db

# ① 建金标准集
python -m llmx.cli gold sample --size 120
python tools/build_gold_from_hand_labels.py     # 用人工标注写入

# ①' Round 1 重建（空白表，一名标注者）
python tools/make_round1_sheet.py
python tools/import_manual_round1.py --check
python tools/import_manual_round1.py

# ② 跑抽取（先用离线模拟器验证管线）
python -m llmx.cli extract --model local-sim --prompt-style few-shot --gold-only

# ③ 换真实模型
export DEEPSEEK_API_KEY=sk-xxx
python -m llmx.cli extract --model deepseek-flash --prompt-style few-shot --gold-only

# ④ 只补没跑成功的评论（不重复付费）
python -m llmx.cli extract --model deepseek-flash --skip-done

# ⑤ 评测与 A/B（默认 gold_set_round1.jsonl：120 条 / 208 mentions）
python -m llmx.cli evaluate --run 29
python -m llmx.cli ab --run 29 --run 30

# ⑥ 吞吐基准（5,000 条 / 30 分钟验收项）
python -m llmx.cli bench --reviews 5000 --latency-ms 1800 --model deepseek-flash

# ⑦ 生成指标报告
python -m llmx.cli report
```

### 支持的模型

配置在 `llmx/config.py` 的 `MODEL_REGISTRY`，全部走 OpenAI 兼容端点：

| key | 服务商 | base_url | API Key 环境变量 |
|---|---|---|---|
| `deepseek-flash` | DeepSeek | `api.deepseek.com` | `DEEPSEEK_API_KEY` |
| `deepseek-chat` | DeepSeek（旧模型名，已下线） | `api.deepseek.com/v1` | `DEEPSEEK_API_KEY` |
| `qwen-plus` | 阿里百炼 | `dashscope.aliyuncs.com/compatible-mode/v1` | `DASHSCOPE_API_KEY` |
| `hunyuan-standard` | 腾讯混元 | `api.hunyuan.cloud.tencent.com/v1` | `HUNYUAN_API_KEY` |
| `gpt-4o-mini` | OpenAI | `api.openai.com/v1` | `OPENAI_API_KEY` |
| `local-sim` | 离线模拟器 | — | 无 |

新增服务商只需往 `MODEL_REGISTRY` 加一条，`OpenAICompatibleProvider`
直接复用。

> **关于 `deepseek-flash`**：这是当前实际调用的模型。registry 的 key 即为
> 上线到 wire 的模型名（`payload["model"]`），所以 key 必须字面量就是
> `deepseek-flash`。DeepSeek 提供 JSON Output（`response_format` 设为
> `{"type":"json_object"}`）但**不支持** `json_schema` strict，因此该条目的
> `supports_json_schema` 必须为 `False`，否则 few-shot 会发出被 API 拒绝的
> 参数并收到不可重试的 400。DeepSeek 思考模式默认开启（effort=high），
> 既会挤占输出 token 又让 `temperature` 失效，该条目用
> `disable_thinking: True` 让 provider 发送官方文档化的
> `"thinking": {"type": "disabled"}`。

### 密钥管理

API Key **只从环境变量读取**（`DEEPSEEK_API_KEY`），代码与配置文件中不存
明文密钥：

```bash
export DEEPSEEK_API_KEY=sk-xxx        # POSIX shell
```

- 不要用 `--api-key` 传参：命令行会进 shell history，也容易出现在日志里。
- 项目根目录已有 `.gitignore`，`.env`、`*.key`、本地 `.db` 均被忽略；仓库
  根的 `.env.example` 是占位模板，填好真实值后另存为 `.env` 再加载。
- 缺密钥时报错会直接指出该设哪个环境变量，不会打印任何密钥内容。

---

## 8. 离线模拟器（`local-sim`）

没有 API Key 也能把整条管线跑通、跑出有意义的数字：

- 抽取结果来自规则基线（与数据工程组同一套逻辑），因此形态真实；
- 按可控比例注入真实模型常见的错误：**极性翻转 / 漏掉某个 aspect /
  severity 差一级**（noise_rate 默认 12%）；
- 按比例注入**截断的 JSON**（malformed_rate 默认 2%）与上游错误，
  用来真实地走通"解析失败 → 重试 → 落库为失败"这条路径；
- zero-shot 策略注入更高的噪声（×1.6），复现 few-shot 优于 zero-shot
  这一**方向性**结论；
- 完全确定性：同一条评论永远得到同样的输出，评测可复现。

> ⚠️ 模拟器的 F1 **不是**任何真实模型的成绩，只是管线自检的信号。
> 报告里的验收结论必须用真实模型重跑。

---

## 9. 与其他 workstream 的接口

| 对方 | 接口 | 说明 |
|---|---|---|
| 数据工程组（项翌轩） | 读 `reviews` 表 | 只读，不改对方的表结构 |
| 数据工程组 | 写 `llm_mentions` | **新增独立表**，不覆盖 `aspect_mentions` 的 `rule-v1` 结果 |
| 数据工程组 | `llmx/rules.py` | 复用对方的 12 类 aspect 分类法，保证两套口径一致 |
| 前端组（羊翊宁） | `llm_mentions` + `llm_runs` | 看板指标面板可读 `llm_runs` 的 F1 / 有效率 / 成本字段 |
| 项目管理（卢怡冰） | `data/reports/llm_metrics_report.md` | 每周报告可直接引用验收对照表 |

若最终决定以 LLM 结果替换规则基线，可由数据工程组把 `llm_mentions` 同步
进 `aspect_mentions`（`extractor` 字段已预留 `llm-v1` 取值），
下游聚合代码无需改动。

---

## 10. 已知限制

1. **金标准集只有一名标注者的标签**，没有标注者间一致性估计。
   因此报告中的 F1 是"模型与人工判断的吻合度"，
   标注口径本身是否存在系统性偏差无从量化。
   官方 Round 1 集 `data/gold/gold_set_round1.jsonl`（默认，120 条 / 208 mentions）
   同样是单人标注，因此 Run29 / Run30 的 F1 不含标注者间一致性估计。
2. **模拟器的 F1 不代表真实模型**（见第 8 节）。
3. **`Price` 恒不可 actionable** 是业务规则（定价是经营决策）。
   如果课程要求"价格问题也要能行动"，改这一条需同时改
   `schema.coerce_actionable` 和 prompt 两处。
4. **severity 的口径在 prompt 与规则基线之间靠人工对齐**，没有代码级
   断言保证两者永远一致。改动任一侧时，应重跑金标准集校验。
5. **成本估算依赖 `MODEL_REGISTRY` 里的价格表**，是写死的估算值。
   最终报告前应按服务商最新价目更新 `data/pricing.json`。
6. **重试只区分 HTTP 状态码和网络异常**。服务商返回 200 但 body 里带
   `{"error": ...}` 的情况（部分国产 API 会这么做）会被当成正常响应，
   然后在 schema 校验阶段失败并重试——能收敛，但错误信息不够直接。
7. **没有 provider 级的请求限速（rate limiter）**。当前靠 provider 的
   指数退避兜底；如果服务商有明确的 QPS 配额，需要在
   `OpenAICompatibleProvider` 里加一个令牌桶。
