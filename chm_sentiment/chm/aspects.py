"""Aspect-level extraction with a FIXED output schema.

For every review the extractor emits zero or more mentions shaped like::

    {"aspect": "Logistics", "sentiment": "Negative", "severity": 3,
     "evidence": "It took nine days from order to delivery",
     "actionable": true}

Rules (deliberately transparent / explainable, no model required):

1. The review is split into clauses on punctuation.
2. A clause is attached to every aspect whose keywords occur in it.
3. Clause polarity comes from a polarity lexicon with negation handling;
   when a clause carries no cue the review-level sentiment is inherited.
4. ``severity`` (1-5) is an *issue* severity: positive mentions are 1,
   neutral starts at 2, negative at 3, plus boosts for intensifiers,
   severe terms and 1-star ratings.
5. ``actionable`` is True when the mention points at an operationally
   fixable problem (negative, or neutral with severity >= 3).
6. Per (review, aspect) only the highest-severity mention is kept, so a
   review never double-counts in the aggregates.
"""

from __future__ import annotations

import logging
import re

from .config import MAX_EVIDENCE_LEN
from .models import AspectMention

log = logging.getLogger(__name__)

EXTRACTOR_VERSION = "rule-v1"

_CLAUSE_SPLIT_RE = re.compile(r"[，。！？；,.!?;、\n\r:：~～…]+")

ASPECT_TAXONOMY: list[dict] = [
    {
        "key": "Efficacy",
        "label_zh": "疗效",
        "label_en": "Efficacy",
        "category": "product",
        "actionable": True,
        "keywords": (
            "效果", "疗效", "功效", "有效", "无效", "管用", "不管用", "见效",
            "作用", "改善", "缓解", "治愈", "调理", "见效快", "没效果", "没用",
            "不起作用", "没作用", "效果明显",
        ),
    },
    {
        "key": "Quality",
        "label_zh": "品质",
        "label_en": "Quality",
        "category": "product",
        "actionable": True,
        "keywords": (
            "质量", "品质", "成色", "色泽", "干净", "饱满", "颗粒", "杂质",
            "掺假", "掺了", "发霉", "霉变", "变质", "潮湿", "受潮", "结块",
            "虫", "干瘪", "碎", "稀", "渣", "沉淀", "品相", "做工",
        ),
    },
    {
        "key": "Taste",
        "label_zh": "口感气味",
        "label_en": "Taste & Smell",
        "category": "product",
        "actionable": True,
        "keywords": (
            "味道", "口感", "口味", "气味", "难喝", "好喝", "难吃", "好吃",
            "苦", "甜", "香", "腥", "酸", "怪味", "异味", "刺鼻", "难闻",
            "呛", "涩",
        ),
    },
    {
        "key": "Packaging",
        "label_zh": "包装",
        "label_en": "Packaging",
        "category": "fulfillment",
        "actionable": True,
        "keywords": (
            "包装", "盒子", "瓶子", "袋子", "密封", "外包装", "内包装", "塑封",
            "破损", "压坏", "压扁", "漏液", "漏了", "洒", "罐子", "瓶口",
            "开口", "封口",
        ),
    },
    {
        "key": "Logistics",
        "label_zh": "物流",
        "label_en": "Logistics",
        "category": "fulfillment",
        "actionable": True,
        "keywords": (
            "物流", "快递", "配送", "发货", "送货", "运送", "运输", "到货",
            "收货", "送达", "顺丰", "邮", "几天才到", "迟迟", "慢", "时效",
            "驿站", "取件",
        ),
    },
    {
        "key": "Freshness",
        "label_zh": "日期新鲜",
        "label_en": "Expiry & Freshness",
        "category": "product",
        "actionable": True,
        "keywords": (
            "日期", "保质期", "有效期", "生产日期", "新鲜", "临期", "过期",
            "失效", "年限", "批号",
        ),
    },
    {
        "key": "Price",
        "label_zh": "价格",
        "label_en": "Price",
        "category": "product",
        "actionable": False,          # pricing is a business decision, not a fix
        "keywords": (
            "价格", "价钱", "贵", "便宜", "实惠", "性价比", "划算", "超值",
            "优惠", "打折", "活动", "促销", "涨价", "不值", "值这个价",
            "白菜价", "花钱",
        ),
    },
    {
        "key": "Authenticity",
        "label_zh": "正品真伪",
        "label_en": "Authenticity",
        "category": "product",
        "actionable": True,
        "keywords": (
            "正品", "假货", "假的", "真伪", "防伪", "授权", "山寨", "冒牌",
            "仿", "旗舰", "专柜", "药店同款", "渠道",
        ),
    },
    {
        "key": "Service",
        "label_zh": "服务",
        "label_en": "Service",
        "category": "service",
        "actionable": True,
        "keywords": (
            "服务", "客服", "态度", "售后", "店家", "卖家", "商家", "老板",
            "回复", "解答", "处理", "解决", "快递员", "小哥", "咨询",
        ),
    },
    {
        "key": "SideEffect",
        "label_zh": "副作用",
        "label_en": "Side Effects",
        "category": "product",
        "actionable": True,
        "keywords": (
            "副作用", "过敏", "过敏体质", "拉肚子", "腹泻", "恶心", "呕吐",
            "头晕", "上火", "反胃", "不舒服", "刺激", "伤身", "肝肾", "中毒",
            "依赖",
        ),
    },
    {
        "key": "Description",
        "label_zh": "描述相符",
        "label_en": "Description Match",
        "category": "product",
        "actionable": True,
        "keywords": (
            "描述", "图文", "详情页", "宣传", "广告", "相符", "一致",
            "跟说的不一样", "和图片", "图片不符", "实物", "实际上",
            "货不对板", "份量", "分量", "克数", "规格",
        ),
    },
    {
        "key": "Usage",
        "label_zh": "用法用量",
        "label_en": "Usage & Dosage",
        "category": "service",
        "actionable": True,
        "keywords": (
            "用法", "用量", "剂量", "服用", "吃法", "泡水", "煎", "煮",
            "说明书", "冲服", "疗程", "一天几次", "饭前", "饭后", "叮嘱",
        ),
    },
]

ACTIONABLE_ASPECTS = {a["key"] for a in ASPECT_TAXONOMY if a["actionable"]}
_ASPECT_ORDER = {a["key"]: i for i, a in enumerate(ASPECT_TAXONOMY)}

POSITIVE_CUES = (
    "很好", "挺好", "不错", "效果好", "效果明显", "满意", "喜欢", "有效",
    "管用", "见效", "改善", "缓解", "舒服", "治愈", "干净", "饱满", "新鲜",
    "完好", "完好无损", "密封", "香", "好喝", "好吃", "方便", "便宜", "实惠",
    "划算", "超值", "性价比", "正宗", "正品", "值得", "回购", "再来", "周到",
    "热情", "耐心", "专业", "仔细", "清晰", "赞", "棒", "惊喜", "放心",
    "信任", "认可", "快", "迅速", "及时", "当天", "精致", "精美", "严实",
    "结实", "态度好", "贴心", "细心", "解答", "挺不错", "还可以", "挺不错的",
)

NEGATIVE_CUES = (
    "差评", "不好", "不行", "不满意", "失望", "后悔", "垃圾", "差劲", "糟糕",
    "坑", "骗", "忽悠", "虚假", "无效", "没效果", "没用", "没作用",
    "不起作用", "没得效果", "假货", "假的", "山寨", "冒牌", "掺假", "变质",
    "发霉", "霉变", "过期", "临期", "不新鲜", "破损", "压坏", "压扁", "漏液",
    "漏了", "洒了", "脏", "虫子", "异味", "怪味", "难闻", "难喝", "难吃",
    "刺鼻", "过敏", "拉肚子", "腹泻", "恶心", "呕吐", "头晕", "上火",
    "反胃", "不舒服", "副作用", "刺激", "中毒", "依赖", "伤身", "慢",
    "迟迟", "催", "贵", "太贵", "不值", "涨价", "态度差", "敷衍", "不耐烦",
    "推脱", "拖延", "不理", "没人管", "发错", "漏发", "少发", "缺", "不符",
    "不一致", "货不对板", "受潮", "结块", "干瘪", "杂质", "退货", "退款",
    "投诉", "浪费", "闲置", "不好用", "不行了", "差", "涩", "腥", "呛",
)

SEVERE_CUES = (
    "假货", "变质", "发霉", "霉变", "过期", "中毒", "过敏", "拉肚子", "腹泻",
    "呕吐", "头晕", "恶心", "投诉", "山寨", "冒充", "掺假", "虫子", "漏液",
    "爆炸", "伤身", "肝肾", "住院",
)

INTENSIFIERS = (
    "非常", "特别", "极其", "十分", "格外", "相当", "严重", "超级", "巨",
    "贼", "爆", "极", "太", "很", "死", "透顶", "透", "完全", "根本",
    "一点都", "一点也", "丝毫",
)

NEGATION_CHARS = "不没无未别勿毫"
NEGATION_WINDOW = 3
NEGATION_PHRASES = (
    "不用担心", "不用怕", "不必担心", "不存在", "并没有", "并无",
    "没有出现", "没出现", "不会出现", "杜绝假", "没买到假", "不是假",
    "没有假", "远离假",
)
NEGATION_PHRASE_WINDOW = 8

_CUE_WEIGHT: dict[str, int] = {}
for _w in POSITIVE_CUES:
    _CUE_WEIGHT[_w] = max(_CUE_WEIGHT.get(_w, 0), 1)
for _w in NEGATIVE_CUES:
    _CUE_WEIGHT[_w] = min(_CUE_WEIGHT.get(_w, 0), -1)
for _w in SEVERE_CUES:
    _CUE_WEIGHT[_w] = min(_CUE_WEIGHT.get(_w, 0), -2)


def _alternation(words) -> str:
    return "|".join(sorted(set(words), key=len, reverse=True))


_POLARITY_RE = re.compile(_alternation(_CUE_WEIGHT))
_SEVERE_RE = re.compile(_alternation(SEVERE_CUES))
_INTENSIFIER_RE = re.compile(_alternation(INTENSIFIERS))
_ASPECT_RES = {
    a["key"]: re.compile(_alternation(a["keywords"])) for a in ASPECT_TAXONOMY
}


def split_clauses(text: str) -> list[str]:
    return [c.strip() for c in _CLAUSE_SPLIT_RE.split(text or "") if c.strip()]


def _is_negated(clause: str, start: int, word: str) -> bool:
    """True when a negation token or phrase precedes the cue word."""
    left = clause[max(0, start - NEGATION_WINDOW):start]
    if any(ch in NEGATION_CHARS for ch in left):
        return True
    window = clause[max(0, start - NEGATION_PHRASE_WINDOW):start + len(word)]
    return any(phrase in window for phrase in NEGATION_PHRASES)


def clause_polarity(clause: str) -> int:
    """Sum of polarity cue weights in one clause (positive > 0)."""
    total = 0
    for match in _POLARITY_RE.finditer(clause):
        word = match.group(0)
        weight = _CUE_WEIGHT.get(word, 0)
        if _is_negated(clause, match.start(), word):
            weight = -weight
        total += weight
    return total


def severity_of(sentiment: str, clause: str, rating: int) -> int:
    """Issue severity on a 1-5 scale (positive mentions are always 1)."""
    if sentiment == "positive":
        severity = 1
    elif sentiment == "negative":
        severity = 3
    else:
        severity = 2
    if _SEVERE_RE.search(clause):
        severity += 2
    elif _INTENSIFIER_RE.search(clause):
        severity += 1
    if rating == 1:
        severity += 1
    return min(5, severity)


def _clip_evidence(clause: str) -> str:
    if len(clause) > MAX_EVIDENCE_LEN:
        return clause[:MAX_EVIDENCE_LEN].rstrip() + "…"
    return clause


def extract_mentions(text: str, rating: int, sentiment: str) -> list[AspectMention]:
    """Extract aspect mentions from one cleaned review text."""
    found: list[AspectMention] = []
    for clause in split_clauses(text):
        polarity = clause_polarity(clause)
        if polarity > 0:
            clause_sentiment = "positive"
        elif polarity < 0:
            clause_sentiment = "negative"
        else:
            clause_sentiment = sentiment

        for key, pattern in _ASPECT_RES.items():
            if not pattern.search(clause):
                continue
            severity = severity_of(clause_sentiment, clause, rating)
            actionable = (
                clause_sentiment == "negative"
                or (clause_sentiment == "neutral" and severity >= 3)
            )
            found.append(
                AspectMention(
                    aspect=key,
                    sentiment=clause_sentiment,
                    severity=severity,
                    evidence=_clip_evidence(clause),
                    actionable=bool(actionable and key in ACTIONABLE_ASPECTS),
                )
            )

    best: dict[str, AspectMention] = {}
    for mention in found:
        current = best.get(mention.aspect)
        if current is None or mention.severity > current.severity:
            best[mention.aspect] = mention
    return sorted(
        best.values(),
        key=lambda m: (-m.severity, _ASPECT_ORDER.get(m.aspect, 99)),
    )
