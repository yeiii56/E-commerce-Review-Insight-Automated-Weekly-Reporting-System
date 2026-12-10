# Round 1 人工标注指引

> 目标：重建一份**可信**的人工标注数据。
> 表：`data/gold/manual_annotation_round1.csv`（20 条，空白待填）
> 口径：`ANNOTATION_GUIDE.md`（务必先读一遍）
> 导入：`tools/import_manual_round1.py`
> 标注者：**一名**标注者独立完成即可，无需第二人复核。

> **评估口径说明**：`data/gold/gold_set_round1.jsonl` 现已是项目
> 正式 Gold Set（120 条评论 / 208 mentions，
> SHA256 `6d8eb8216b0668c79f0c04607cb4178d706b5d0c6e967c960354b25ab7159ef2`）。
> `llmx.goldset.GOLD_FILE` 与 CLI 的 `extract --gold-only` / `evaluate` / `ab` /
> `report` 全部默认指向它；旧 `gold_set.jsonl`（238 mentions）需通过
> `--gold` 显式指定才会被读取，且标注写入工作流永远不会覆盖 Round1 集。

---

## 一、这张表和之前有什么不同

之前的 `gold_set.jsonl` 是我用规则基线 + 人工阅读写的草稿。
这一轮**重新来一遍**：从空白表开始，由人独立标注。

两张表的关键区别：

| | 旧的 gold_set.jsonl | 新的 round1 表 |
|---|---|---|
| 标注来源 | 规则基线辅助 + 我事后校对 | **纯人工，空白起步** |
| 星级 / 总体情感 | 表里有 | **表里没有**（避免锚定） |
| 用途 | 初步基线 | 可对外引用的可信标签 |

**为什么必须藏掉星级和情感？**
标注者一旦看到「5 星 / positive」，就会不自觉地往这个方向靠。
那样测出来的 F1 反映的是"模型和我的先验是否一致"，不是"模型是否读对了评论"。
金标准集的全部价值就在于它是一份**独立**的人工判断。

原始 rating / sentiment 仍然保存在 `sample.jsonl` 里，
导入时会自动 join 回去（`tools/import_manual_round1.py` 做的），
所以评测流程完全不受影响。

---

## 二、逐条填写步骤

### 打开

用 Excel 或 WPS 打开 `data/gold/manual_annotation_round1.csv`。
文件是 **UTF-8 with BOM**，中文不会乱码。

### 一条一条来

1. 读 `review_text` 整句（**不要**先看别的列，避免被影响）
2. 判断它谈到了哪些方面 → 填 `aspects`
3. 每个方面判断褒贬 → 填 `sentiment`
4. 每个方面判断严重度 → 填 `severity`
5. 每个方面判断运营能否修 → 填 `actionable`
6. 每个方面摘一段**原文**作为证据 → 填 `evidence`
7. 填 `annotator`（你的名字）
8. 有拿不准的，在 `notes` 写一句说明

### 多个方面怎么填

**用 `|` 分隔，同一列里第 n 个值对应第 n 个方面。**

例：评论「物流太慢了，等了九天；味道好闻」

```
aspects      Logistics|Taste
sentiment    negative|positive
severity     4|1
actionable   true|false
evidence     物流太慢了，等了九天|味道好闻
```

⚠️ **五列的 `|` 数量必须一样。** 数量对不上时导入工具会直接报错并拒绝写入。

### 完全没有方面

纯夸奖、纯祝福、跟商品无关的评论，**五个标注列全部留空**，
但 `annotator` 一定要填上。

这是有意义的标注：它告诉评测器"这条评论里确实没有可标注的方面"。
如果也留空 `annotator`，工具会认为你还没开始标这条。

```
aspects      (空)
sentiment    (空)
severity     (空)
actionable   (空)
evidence     (空)
annotator    你的名字
notes        纯夸奖，无 aspect
```

---

## 三、填写规范速查

完整口径见 `ANNOTATION_GUIDE.md`，这里是最容易出错的几条：

### aspect 只能取这 12 个值

```
Efficacy  Quality  Taste  Packaging  Logistics  Freshness
Price     Authenticity  Service  SideEffect  Description  Usage
```

### sentiment 只能取这三个

```
positive  neutral  negative
```

否定式要注意：「没有假货」→ `Authenticity` 是 **positive**。

### severity 是"问题有多严重"，不是"情感有多强"

```
基准：positive=1  neutral=2  negative=3
+1   程度副词（非常/太/特别/完全/根本…）
+2   严重词（假货/发霉/变质/过期/中毒/过敏/住院…）
上限 5
```

**评论给了几星不参与计算。** 5 星评论里的负向 aspect，severity 照样是 3 或 4。

### actionable

负面提及，或中性但 severity ≥ 3，且该 aspect 运营能修 → `true`。
**`Price` 恒为 `false`**（定价是经营决策）。

### evidence 必须是原文逐字连续片段

- ✅ `物流太慢了，下单到收货等了九天`
- ❌ `物流慢，等了九天`（删了词）
- ❌ `物流太慢了，等了九天`（跨小句拼的）

导入工具会逐条核对 evidence 是否真的出现在 `review_text` 里，
**对不上就整份拒绝写入**。

---

## 四、导入

填完后：

```bash
cd chm_llm

# 先只校验，不写任何文件（推荐先跑这个）
python tools/import_manual_round1.py --check

# 确认没问题后再真正导入
python tools/import_manual_round1.py
```

工具会做这些检查：

| 检查 | 不通过的后果 |
|---|---|
| aspect 在 12 类之内 | 拒绝写入 |
| sentiment 在三个取值内 | 拒绝写入 |
| severity 是 1–5 的整数 | 拒绝写入 |
| actionable 是 true/false | 拒绝写入 |
| evidence 是原文逐字片段 | 拒绝写入 |
| evidence ≤ 60 字符 | 拒绝写入 |
| 同一 aspect 不重复 | 拒绝写入 |
| Price 不可 actionable | 拒绝写入 |
| 五列的 `|` 数量一致 | 拒绝写入 |
| 标注了但没写 annotator | 拒绝写入 |
| review_text 被改过 | 拒绝写入 |

**任何一条不通过，整个文件都不写** —— 宁可什么都不写，
也不要写进一份混着错标签的金标准集。

### 导入后会产生两个文件

| 文件 | 用途 |
|---|---|
| `data/gold/manual_round1_mentions.csv` | 转成 `mentions` 长格式，可直接喂给 `gold import` |
| `data/gold/gold_set_round1.jsonl` | 这 20 条的独立金标准（rating/sentiment 已从 sample join 回来） |

**`gold_set.jsonl` 不会被自动改动。** 导入只是生成新文件。

---

## 五、接入现有评估流程

### 方案 A：先独立评测（推荐，不动主金标准集）

```bash
# 1. 先用真实模型跑一次抽取
export DEEPSEEK_API_KEY=sk-xxx
python -m llmx.cli extract --model deepseek-chat --prompt-style few-shot --gold-only

# 2. 拿到 run_id（extract 输出的 "run_id = N"）
# 3. 用 round-1 金标准评测
python tools/evaluate_round1.py --run <run_id>
```

`evaluate_round1.py` 会输出 F1、schema 有效率、时延、成本，并且有两道保护：

- 金标准里没有任何人工标注行 → **拒绝出分**（机器草稿和自己比没有意义）
- 这次 run 没有覆盖金标准评论 → **拒绝出分**（避免给出一个自信的 0）

如果 run 来自离线模拟器 `local-sim`，脚本会打出醒目的
**"SIMULATION TEST — NOT A MODEL PERFORMANCE RESULT"** 横幅，
明确说明这分数只是管线自检，**不能当作真实模型性能对外引用**。

### 方案 B：合并进主金标准集

确认 round-1 标注没问题后：

```bash
python -m llmx.cli gold import data/gold/manual_round1_mentions.csv --annotator 你的名字
```

⚠️ **这一步会重写 `gold_set.jsonl`**（`write_gold` 是全量覆盖）。
建议先备份：

```bash
cp data/gold/gold_set.jsonl data/gold/gold_set.backup.jsonl
```

合并后照常用：

```bash
python -m llmx.cli gold stats    # 看覆盖情况
python -m llmx.cli evaluate
python -m llmx.cli ab
```

---

## 六、常见问题

**Q：我看不到 review_date，需要吗？**
不需要。这 20 条已经覆盖了正/中/负三种情况。

**Q：一条评论我觉得该标 6 个 aspect，正常吗？**
正常，但要检查是不是把「整句都是夸奖」硬拆成了多个方面。
纯夸奖应该 0 个方面。

**Q：evidence 太长被拒了？**
超过 60 字符会被拒。截取能独立看出问题的那一段即可。

**Q：填错了想改？**
直接改 CSV 再重跑导入工具，它是从 CSV 重新生成的，不会叠加。

**Q：能不能先填一半？**
可以。工具会跳过没填的行（`annotator` 为空且五列全空 = 还没开始），
已填的行照常导入，`gold stats` 里会看到覆盖率。

**Q：需要找第二个人复核吗？**
不需要。Round 1 由**一名**标注者完成即可，`annotator` 列记录是谁标的，
这就是一条标签的全部来源信息。
代价是：标注口径本身有没有系统性偏差，**无法量化**——
评测分数反映的是"模型与该标注者判断的吻合度"。
