"""Prompt design: system prompt, taxonomy briefing, and the few-shot bank.

This module is the "prompt and schema design" deliverable of the LLM
engineering workstream. Everything the model is told lives here as data, so
that a prompt change is a version bump in the database rather than a code
edit, and so that the zero-shot / few-shot A/B comparison is a single
switch.

Design notes
------------
* The severity scale is *issue severity*, identical to the rule-based
  baseline in the data-engineering workstream. Keeping the two
  interpretations aligned is what makes the F1 comparison in the metrics
  panel meaningful rather than a comparison of two different rubrics.
* The taxonomy briefing lists the twelve aspects with Chinese trigger words.
  The rule baseline encodes the same vocabulary in a lexicon; giving it to
  the model is what moves the system from "keyword collision" to "clause
  level aspect attribution".
* Few-shot examples are drawn from the real dataset and are deliberately
  hard: negated statements, implicit complaints, mixed polarity inside one
  review, and a review with no aspect at all.
"""

from __future__ import annotations

import json

from .config import ASPECT_TAXONOMY, PROMPT_VERSION

# --------------------------------------------------------------------------
# Taxonomy briefing
# --------------------------------------------------------------------------
ASPECT_BRIEFING: dict[str, str] = {
    "Efficacy": "疗效——服用后是否有效、见效快慢、有没有起作用",
    "Quality": "品质——药材本身的质量、颗粒饱满度、杂质、发霉变质、掺假",
    "Taste": "口感气味——味道好不好喝、甜苦、腥味、异味",
    "Packaging": "包装——盒子袋子、密封、破损、漏液、外包装",
    "Logistics": "物流——快递发货速度、配送时效、到货时间、派送",
    "Freshness": "日期新鲜——生产日期、保质期、是否临期过期",
    "Price": "价格——贵不贵、性价比、划算与否、活动优惠",
    "Authenticity": "正品真伪——是否正品、有没有假货、防伪、旗舰店",
    "Service": "服务——客服态度、售后、回复速度、卖家服务",
    "SideEffect": "副作用——过敏、腹泻、恶心、上火、不适等身体反应",
    "Description": "描述相符——实物与详情页描述是否一致、规格分量",
    "Usage": "用法用量——怎么吃、怎么泡、剂量、疗程、说明书",
}

# Aspects that operations can actually act on within a week. `Price` is
# excluded on purpose: it is a business decision, not a fix.
ACTIONABLE_NOTE = (
    "价格（Price）属于经营决策，不是运营可修复项，因此 actionable 永远为 false。"
)

SEVERITY_RUBRIC = """severity 表示问题的严重程度（issue severity，1–5），不是情感强度：
- 1：明确的好评（正向提及）
- 2：中性描述，没有问题
- 3：一般性不满或轻微问题
- 4：明显影响体验的问题（假货、发霉、变质、严重过敏、物流长期不到、描述严重不符等）
- 5：造成实际损失或人身伤害的问题（中毒、住院、买到假货、货不对板且要求退款等）
计算方式：正向→1，中性→2，负向→3；命中严重词（假货、发霉、变质、中毒、过敏、住院、漏液、货不对板等）再 +2；命中程度副词（非常、太、特别、根本、完全等）再 +1；整条评论为 1 星再 +1；上限 5。"""

SENTIMENT_RULES = """sentiment 取值：
- positive：该方面被称赞、令人满意
- neutral：该方面只是被陈述，没有明显褒贬
- negative：该方面被抱怨、令人不满
注意否定与转折："没有假货" 对正品真伪是 positive，不是 negative；"物流快，但是味道差" 是两个不同的 aspect，各自独立判定。
若某个 aspect 的分句本身没有情感线索，则继承整条评论的总体情感；仍无法判断时记 neutral。"""

EVIDENCE_RULES = """【evidence 硬性规则 — 违反会使整条评论校验失败，整批重试】
evidence 必须是从该评论原文中直接复制的一个连续字符串，逐字一致，不改动任何一个字：
1. 直接复制：只能从下面「内容：」后那条评论原文里整段照抄，不能自己写、改写、概括、翻译或补充任何文字。
2. 必须连续：必须是原文中一段紧挨着的文字。禁止跳过中间文字后把前后拼在一起（原文是「A，B，C」，就不允许输出「A，C」）。
3. 禁止拼接：不能把原文中两个不同位置的片段合并成一条 evidence。一个 aspect 只对应原文里一处连续片段。
4. 允许最短片段：若只有一个词能代表该 aspect（例如「过敏」「日期新鲜」「跟老版本的不一样了」），就只照抄那个词或那一小段，不要为了说清楚而扩展或拼接。
5. 输出前自检：逐条确认你写的 evidence 能作为一个连续子串、逐字出现在该评论原文中。只要有一个字不同、中间被跳过、或来自别处，就必须改成原文里真实存在的连续片段。
6. 不得为躲校验而漏标：若某 aspect 确实被提到，即使找不到长片段，也要选一个最短但确实连续出现在原文中的片段（可只是一个关键词）照抄；不要因此删掉该 aspect 或返回空 mentions。
长度不超过 60 个字符。一句话涉及多个 aspect 时，为每个 aspect 分别复制各自那段连续原文；实在无法拆分时允许多个 aspect 共用同一段连续原文。"""

OUTPUT_CONTRACT = """严格只输出 JSON，不要输出任何解释文字、不要用 markdown 代码块。
单条评论的输出格式：
{"mentions": [{"aspect": "...", "sentiment": "...", "severity": 0, "evidence": "...", "actionable": false}]}
多条评论的输出格式（按评论顺序，用一个 JSON 数组返回）：
[{"index": 0, "mentions": [...]}, {"index": 1, "mentions": [...]}]
- aspect 只能取下面列出的 12 个英文枚举值之一
- sentiment 只能是 positive / neutral / negative
- severity 是 1–5 的整数
- actionable 是 JSON 布尔值 true / false（不是字符串）
- 如果某条评论没有涉及任何 aspect（例如纯五星好评、纯祝福语），它的 mentions 为空数组 []
- 一个 aspect 在一条评论中最多出现一次；同一 aspect 有多处描述时，取最严重的那个作为一条 mention
- evidence 必须是对应评论原文中逐字连续的片段，禁止拼接/改写/省略中间文字；输出前自查它能在原文中原样找到
- 字段顺序保持 aspect, sentiment, severity, evidence, actionable"""

TRIVIAL_REVIEW_NOTE = (
    "纯五星好评、纯祝福语、纯表情、与商品无关的内容，返回空数组，不要硬凑 aspect。"
)


def taxonomy_block() -> str:
    lines = ["可选的 aspect 枚举值（共 12 个）："]
    for item in ASPECT_TAXONOMY:
        brief = ASPECT_BRIEFING.get(item["key"], "")
        lines.append(f'- "{item["key"]}"（{item["label_zh"]}）：{brief}')
    return "\n".join(lines)


# --------------------------------------------------------------------------
# System prompt
# --------------------------------------------------------------------------
def build_system_prompt(style: str = "few-shot") -> str:
    """Assemble the system prompt for a given prompting strategy.

    ``zero-shot`` states the task and the contract only; ``few-shot`` adds the
    worked examples. The taxonomy, rubric and contract are identical in both
    so the A/B comparison isolates the contribution of the examples.
    """
    if style not in ("zero-shot", "few-shot"):
        raise ValueError(f"unknown prompt style {style!r}")

    sections = [
        "你是中药类电商旗舰店的运营分析助手。你的任务是把一条中文商品评论，"
        "拆解为「方面（aspect）级别的结构化问题清单」，供运营团队定位本周该修什么。",
        taxonomy_block(),
        SENTIMENT_RULES,
        SEVERITY_RUBRIC,
        f"actionable 判定：负面提及，或中性但 severity ≥ 3，且该 aspect 属于运营可修复范围，则为 true；否则为 false。{ACTIONABLE_NOTE}",
        EVIDENCE_RULES,
        OUTPUT_CONTRACT,
        TRIVIAL_REVIEW_NOTE,
    ]
    if style == "few-shot":
        sections.append("下面是若干已标注的例子，请严格模仿其标注口径。")
    else:
        sections.append("请直接依据上述规则输出结果。")
    return "\n\n".join(sections)


# --------------------------------------------------------------------------
# Few-shot bank
# --------------------------------------------------------------------------
# Hand-annotated from the real dataset. `rating` and `sentiment` are given to
# the model because the review-level polarity is legitimate context when a
# clause carries no cue of its own — but the model is told to override it
# whenever a clause does carry a cue.
FEW_SHOT_EXAMPLES: list[dict] = [
    {
        "review": "发货很快，两三天就到了，这个颜色我很喜欢，性价比很高，非常nice",
        "rating": 5,
        "sentiment": "positive",
        "mentions": [
            {
                "aspect": "Logistics",
                "sentiment": "positive",
                "severity": 1,
                "evidence": "发货很快，两三天就到了",
                "actionable": False,
            },
            {
                "aspect": "Taste",
                "sentiment": "positive",
                "severity": 1,
                "evidence": "这个颜色我很喜欢",
                "actionable": False,
            },
            {
                "aspect": "Price",
                "sentiment": "positive",
                "severity": 1,
                "evidence": "性价比很高",
                "actionable": False,
            },
        ],
    },
    {
        "review": "物流太慢了，下单到收货等了九天，等得我花儿都谢了",
        "rating": 1,
        "sentiment": "negative",
        "mentions": [
            {
                "aspect": "Logistics",
                "sentiment": "negative",
                "severity": 4,
                "evidence": "物流太慢了，下单到收货等了九天",
                "actionable": True,
            }
        ],
    },
    {
        "review": "用了过敏，长痘痘脸也痒，我一直用的一叶子，第一次在京东买",
        "rating": 1,
        "sentiment": "negative",
        "mentions": [
            {
                "aspect": "SideEffect",
                "sentiment": "negative",
                "severity": 5,
                "evidence": "用了过敏，长痘痘脸也痒",
                "actionable": True,
            }
        ],
    },
    {
        "review": "收到货了，茯苓茶日期新鲜，配料表干净，没有瞎添加，每个茶包都挺干净的",
        "rating": 5,
        "sentiment": "positive",
        "mentions": [
            {
                "aspect": "Freshness",
                "sentiment": "positive",
                "severity": 1,
                "evidence": "茯苓茶日期新鲜",
                "actionable": False,
            },
            {
                "aspect": "Quality",
                "sentiment": "positive",
                "severity": 1,
                "evidence": "配料表干净，没有瞎添加",
                "actionable": False,
            },
        ],
    },
    {
        "review": "包装破损，盒子都压扁了，里面的药材撒了一地，还漏液",
        "rating": 1,
        "sentiment": "negative",
        "mentions": [
            {
                "aspect": "Packaging",
                "sentiment": "negative",
                "severity": 5,
                "evidence": "包装破损，盒子都压扁了",
                "actionable": True,
            },
            {
                "aspect": "Quality",
                "sentiment": "negative",
                "severity": 3,
                "evidence": "里面的药材撒了一地",
                "actionable": True,
            },
        ],
    },
    {
        "review": "感谢京东提供好的购物平台，感谢商家提供好的商品，感恩人们辛勤的劳动",
        "rating": 5,
        "sentiment": "positive",
        "mentions": [],
    },
    {
        "review": "客服一直不回复，问了三次都没人理，后来好不容易回复了态度还很差",
        "rating": 1,
        "sentiment": "negative",
        "mentions": [
            {
                "aspect": "Service",
                "sentiment": "negative",
                "severity": 4,
                "evidence": "客服一直不回复，问了三次都没人理",
                "actionable": True,
            }
        ],
    },
    {
        "review": "这家是正品，我在京东自营买过很多次了，放心回购",
        "rating": 5,
        "sentiment": "positive",
        "mentions": [
            {
                "aspect": "Authenticity",
                "sentiment": "positive",
                "severity": 1,
                "evidence": "这家是正品",
                "actionable": False,
            }
        ],
    },
]


def build_few_shot_messages() -> list[dict]:
    """Turn the example bank into chat messages."""
    messages: list[dict] = []
    for example in FEW_SHOT_EXAMPLES:
        user = (
            f"评论：{example['review']}\n"
            f"评分：{example['rating']}星\n"
            f"评论总体情感：{example['sentiment']}\n"
            "请输出 JSON："
        )
        assistant = json.dumps(
            {"mentions": example["mentions"]}, ensure_ascii=False
        )
        messages.append({"role": "user", "content": user})
        messages.append({"role": "assistant", "content": assistant})
    return messages


# --------------------------------------------------------------------------
# User prompt
# --------------------------------------------------------------------------
def build_user_prompt(reviews: list[dict]) -> str:
    """Build the user turn for a batch of reviews.

    ``reviews`` is a list of ``{"index": int, "text": str, "rating": int,
    "sentiment": str}``. Batching several reviews into one call amortises
    the (long) system prompt, which is what keeps cost per review low.
    """
    blocks = []
    for review in reviews:
        blocks.append(
            f"### 评论 {review['index']}\n"
            f"评分：{review.get('rating', '')}星\n"
            f"评论总体情感：{review.get('sentiment', '')}\n"
            f"内容：{review['text']}\n"
            f"输出："
        )
    body = "\n\n".join(blocks)
    tail = (
        "\n\n请为上面每一条评论分别输出一组结果，"
        "并用一个 JSON 数组按评论顺序返回，"
        '格式为 [{"index": 评论编号, "mentions": [...]}]，'
        "不要输出任何多余文字。"
        "\n输出前对每条 evidence 做一次自查：它必须是该条评论原文里一字不改的连续片段；"
        "若它是拼接、改写或跳过了中间文字，就改成原文中真实存在的最短连续片段，"
        "不要因此删掉真实存在的 aspect。"
    )
    return body + tail
