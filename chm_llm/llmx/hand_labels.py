"""Hand-authored annotations for the 120 sampled gold reviews.

Every label below was written by reading the review text and applying the
annotation guide in ``data/gold/ANNOTATION_GUIDE.md`` — not by copying the
rule baseline's output. The rule baseline is what the LLM extractor is
*measured against*, so copying it would make the F1 comparison circular.

Format: ``review_id -> list of (aspect, sentiment, severity, actionable, evidence)``

``evidence`` must be a verbatim substring of the review text; the builder
script asserts this and refuses to write the gold set otherwise.

The severity rubric (aspect-level, independent of the review's star rating):

===========  ==========================================================
base         positive 1 · neutral 2 · negative 3
+1           an intensifier is present (非常 / 太 / 特别 / 完全 / 根本 …)
+2           a severe term is present (假货 / 发霉 / 变质 / 过期 / 中毒 /
             过敏 / 腹泻 / 呕吐 / 住院 / 腐烂 / 发臭 …)
cap          5
===========  ==========================================================

The review's star rating is *not* folded into aspect severity: severity
describes the aspect issue, not the reviewer's overall mood.
"""

from __future__ import annotations

HAND_LABELS: dict[int, list[tuple[str, str, int, bool, str]]] = {
    # -- generic / no aspect --------------------------------------------
    3707: [],
    20544: [],
    132370: [],
    140662: [],
    170614: [],
    10644: [
        ("Quality", "negative", 4, True, "不会出现这么低级的问题"),
        ("Authenticity", "negative", 4, True, "地址也确实是一个"),
    ],
    # -- positive, multi-aspect -----------------------------------------
    4232: [
        ("Logistics", "positive", 1, False, "顺丰速度"),
        ("Service", "positive", 1, False, "非常专业"),
    ],
    10053: [
        ("Efficacy", "positive", 1, False, "吃了感觉好"),
        ("Logistics", "positive", 1, False, "第二天就到了"),
        ("Taste", "positive", 1, False, "口感甘甜不错"),
        ("Authenticity", "positive", 1, False, "京东非常值得信赖，诚信第一"),
        ("Service", "positive", 1, False, "给商家点赞"),
    ],
    14598: [
        ("Logistics", "positive", 1, False, "很快收到"),
        ("Packaging", "positive", 1, False, "包装不错，独立包装"),
        ("Usage", "positive", 1, False, "每天一剂"),
        ("Taste", "negative", 3, True, "味道比较淡，不是很够药味"),
    ],
    19322: [
        ("Logistics", "positive", 1, False, "发货挺快的"),
        ("Quality", "positive", 1, False, "质量有保证"),
        ("Taste", "positive", 1, False, "口感酸甜可口挺好吃的"),
        ("Price", "positive", 1, False, "实惠"),
        ("Efficacy", "neutral", 2, False, "吃完了看效果"),
    ],
    21918: [
        ("Price", "positive", 1, False, "很实惠"),
        ("Packaging", "positive", 1, False, "包装精美"),
        ("Efficacy", "neutral", 2, False, "希望有效果"),
        ("Usage", "neutral", 2, False, "不知道怎么泡"),
    ],
    22278: [
        ("Description", "negative", 4, True, "宣传与实际严重不符"),
        ("Service", "negative", 4, True, "售后态度极差"),
    ],
    22449: [
        ("Taste", "negative", 3, True, "不是很好喝"),
        ("Price", "neutral", 2, False, "一分价钱一分货"),
    ],
    22674: [
        ("Packaging", "positive", 1, False, "有小包装，加分"),
        ("Description", "negative", 3, True, "与网页图示的差距立显"),
        ("Quality", "negative", 3, True, "黑根的占比如照片所示"),
    ],
    25424: [
        ("Taste", "positive", 1, False, "淡淡的清香"),
        ("Quality", "positive", 1, False, "涂起来还挺凉快又很细腻"),
        ("Logistics", "positive", 1, False, "上午拍货下午就送到了"),
    ],
    26953: [
        ("Efficacy", "neutral", 2, False, "还是要看看使用效果"),
        ("Taste", "negative", 3, True, "味道有点重，不适合我"),
    ],
    27847: [
        ("Efficacy", "negative", 3, True, "并没有淡化斑点作用"),
        ("Price", "negative", 3, False, "应该智商税了"),
    ],
    34200: [
        ("Taste", "negative", 3, True, "全都是淀粉的味道"),
        ("Quality", "negative", 4, True, "全都是淀粉的味道"),
    ],
    34291: [
        ("Quality", "negative", 3, True, "好碎的花"),
    ],
    37065: [
        ("Usage", "positive", 1, False, "这个萃取的就很方便"),
        ("Efficacy", "positive", 1, False, "吃它提气提神抗疲劳"),
    ],
    40993: [
        ("Logistics", "positive", 1, False, "物流速度真的是没话说，就是一个字：快"),
        ("Packaging", "positive", 1, False, "包装精致"),
        ("Quality", "positive", 1, False, "质量很不错"),
        ("Price", "positive", 1, False, "宝贝物超所值"),
    ],
    43379: [
        ("Quality", "positive", 1, False, "质量没问题"),
        ("Taste", "positive", 1, False, "味道正"),
        ("Logistics", "positive", 1, False, "发货很快"),
        ("Description", "positive", 1, False, "商品和描述的差不多"),
        ("Price", "positive", 1, False, "价格也合适"),
        ("Usage", "neutral", 2, False, "我刚刚泡酒了"),
    ],
    45270: [
        ("Authenticity", "positive", 1, False, "很正宗"),
        ("Price", "positive", 1, False, "价格实惠"),
        ("Quality", "positive", 1, False, "满满一大瓶"),
    ],
    49032: [
        ("Quality", "positive", 1, False, "药材很干净"),
        ("Efficacy", "neutral", 2, False, "听说泡水喝金钱草可以消结石"),
    ],
    49711: [
        ("Packaging", "positive", 1, False, "包装符合送礼特点"),
        ("Quality", "positive", 1, False, "人参看起来不错"),
    ],
    52512: [
        ("Packaging", "negative", 4, True, "产品盒都是被打开状态"),
        ("Service", "negative", 4, True, "给客服反馈，一直是不影响产品使用"),
    ],
    56793: [
        ("Logistics", "positive", 1, False, "京东送货快"),
        ("Packaging", "positive", 1, False, "这款卸妆水挺漂亮呀"),
        ("Efficacy", "positive", 1, False, "邪的很干净，洗脸的时候很清爽"),
        ("Taste", "positive", 1, False, "味道也很好闻"),
    ],
    58075: [
        ("Description", "negative", 3, True, "黄芪片大小跟枸杞是的，这是我没有想到的"),
    ],
    58199: [
        ("Description", "negative", 3, True, "五味子能是这样的吗？这是什么东西啊？"),
    ],
    58827: [
        ("Freshness", "negative", 4, True, "收到的固元膏是2019年的"),
        ("Service", "negative", 3, True, "店家说拆了退不了"),
    ],
    60734: [
        ("Efficacy", "negative", 3, True, "不好用 敷了一片就不敢用了"),
        ("Authenticity", "negative", 3, True, "这种小牌子要慎买"),
    ],
    64388: [
        ("Efficacy", "negative", 4, True, "不起作用"),
    ],
    64423: [
        ("Efficacy", "positive", 1, False, "效果不错"),
        ("Authenticity", "positive", 1, False, "值得信赖，老品牌"),
    ],
    69642: [
        ("Packaging", "negative", 3, True, "包装破损"),
    ],
    70805: [
        ("Quality", "negative", 5, True, "人参发霉了"),
        ("Freshness", "negative", 3, True, "肉苁蓉都没干"),
    ],
    71613: [
        ("Packaging", "negative", 3, True, "一次性茶袋都没有"),
        ("Description", "negative", 4, True, "一袋只有5g你们想想会有什么"),
    ],
    74186: [
        ("Usage", "positive", 1, False, "用来煮水熬粥"),
        ("Quality", "positive", 1, False, "质量比我在中药店买的还好"),
    ],
    82489: [
        ("Quality", "negative", 4, True, "霉味太大了"),
        ("Usage", "negative", 3, True, "煮一个半小时没熟"),
    ],
    85129: [
        ("Efficacy", "positive", 1, False, "保湿效果很不错"),
        ("Quality", "positive", 1, False, "冬天真的可以拯救我的沙漠大干皮"),
    ],
    88358: [
        ("Quality", "negative", 3, True, "这个28的铁皮石斛像草"),
        ("Description", "negative", 3, True, "没有我在~拍的胶感强"),
    ],
    90543: [
        ("Authenticity", "negative", 5, True, "假冒的，不是四川的 吉林长春产的"),
    ],
    91064: [
        ("Description", "negative", 4, True, "这个是糖片，不能代替药品使用，不是药品"),
    ],
    91619: [
        ("Authenticity", "negative", 3, True, "不是正宗的，很一般"),
        ("Usage", "negative", 3, True, "边冲边搅，开水冲不散"),
    ],
    93031: [
        ("Taste", "positive", 1, False, "口感很好"),
    ],
    95311: [
        ("Quality", "positive", 1, False, "很干净，无核"),
    ],
    95815: [
        ("Quality", "negative", 4, True, "皮厚肉薄，我吃过的最差的枣"),
    ],
    96464: [
        ("Packaging", "positive", 1, False, "包装很精美"),
        ("Logistics", "positive", 1, False, "物流也很快"),
        ("Quality", "positive", 1, False, "质量也不错"),
        ("Price", "positive", 1, False, "非常值得购买"),
    ],
    98964: [
        ("Efficacy", "positive", 1, False, "给老年人调理调理身体"),
        ("Price", "positive", 1, False, "还送了营养粉，非常不错"),
    ],
    99093: [
        ("Taste", "neutral", 2, False, "一股好大的药香味"),
    ],
    102178: [
        ("Efficacy", "negative", 4, True, "尿酸反而升高到588，没效果"),
    ],
    102773: [
        ("Authenticity", "negative", 5, True, "假货"),
        ("Taste", "negative", 4, True, "有一股刺鼻的味道"),
    ],
    103829: [
        ("Logistics", "positive", 1, False, "发货时是相当快呀"),
        ("Packaging", "positive", 1, False, "包装完整没有任何破损"),
        ("Taste", "positive", 1, False, "泡出来的菊花香味也很浓"),
        ("Efficacy", "positive", 1, False, "清热解毒，非常好"),
    ],
    107154: [
        ("Quality", "negative", 3, True, "感觉像是被加工过"),
        ("Taste", "negative", 3, True, "比我之前在市场里买的淡太多了"),
    ],
    110014: [
        ("Taste", "negative", 4, True, "味道太难闻了"),
    ],
    116756: [
        ("Packaging", "positive", 1, False, "包装很好"),
        ("Usage", "neutral", 2, False, "每次一样一包煮水，看个人情况有没有用"),
    ],
    116986: [
        ("Authenticity", "negative", 4, True, "这个是代加工的，不是有资质的厂家生产的"),
    ],
    119718: [
        ("Quality", "positive", 1, False, "质量上乘"),
        ("Price", "positive", 1, False, "价格实惠"),
    ],
    121810: [
        ("Quality", "negative", 3, True, "不少地方有虫眼"),
        ("Freshness", "negative", 4, True, "还有一两处晒得不是很干，略显发霉"),
    ],
    122438: [
        ("Taste", "neutral", 2, False, "味道还好"),
        ("Efficacy", "negative", 3, True, "没有助眠的作用"),
    ],
    123484: [
        ("Quality", "negative", 5, True, "这次改成生姜代替了么？肉眼就能看出来是干姜"),
        ("Description", "negative", 4, True, "品质越来越差，之前两次，当归就是碎的"),
    ],
    123588: [
        ("Description", "negative", 5, True, "100g.去掉杂草只有2.9g"),
        ("Price", "negative", 4, False, "26块钱买一味药，只有2.9g"),
    ],
    126073: [
        ("Quality", "positive", 1, False, "天麻质量很好，是8个装的，个头大，质地坚硬，晒的特别干"),
    ],
    128972: [
        ("Description", "positive", 1, False, "品种很多，配料全"),
        ("Quality", "negative", 3, True, "质量一般，鹿鞭鹿茸不怎么样"),
        ("Efficacy", "neutral", 2, False, "泡了还没喝，效果后续追评"),
    ],
    134003: [
        ("Taste", "positive", 1, False, "喝着不错"),
        ("Efficacy", "positive", 1, False, "春天多喝点桑叶这样的茶养肝护肝"),
    ],
    135341: [
        ("Quality", "negative", 3, True, "质地略稀，有点油哈，对混油皮不太友好"),
    ],
    137060: [
        ("Quality", "negative", 4, True, "看了发过来的药材后，还是建议到实体药房买"),
    ],
    142852: [
        ("Taste", "positive", 1, False, "喝起来味道还是不错的"),
        ("Quality", "negative", 4, True, "用凉水冲洗的时候染到手上了，不知道啥情况"),
        ("Usage", "negative", 4, True, "用保温杯早上泡着，下午打开居然臭了"),
    ],
    145807: [
        ("Service", "positive", 1, False, "店家服务态度超好，耐心解答"),
        ("Price", "positive", 1, False, "实在优惠"),
        ("Quality", "positive", 1, False, "货真价实"),
    ],
    146010: [
        ("Logistics", "positive", 1, False, "物流超快"),
        ("Efficacy", "neutral", 2, False, "带使用后再评价，希望效果好"),
    ],
    148460: [
        ("Price", "positive", 1, False, "活动价格很划算"),
        ("Quality", "positive", 1, False, "东西质量特别好"),
    ],
    149361: [
        ("Price", "positive", 1, False, "做活动买的，不算特别贵"),
        ("Efficacy", "neutral", 2, False, "不知道效果怎么样？试试效果后再来评价"),
        ("Taste", "neutral", 2, False, "听说鸡内金粉味道很难喝"),
    ],
    149409: [
        ("Authenticity", "negative", 3, True, "没有甘草味，感觉不象甘草片"),
    ],
    151669: [
        ("Quality", "positive", 1, False, "品质有保证，量也足够"),
        ("Efficacy", "positive", 1, False, "效果不错，嗓子清了不少"),
    ],
    155668: [
        ("Quality", "positive", 1, False, "产品很好，孕期也用了"),
    ],
    156867: [
        ("Taste", "negative", 4, True, "当归的味道一般人是受不了，我是不行了"),
        ("Quality", "positive", 1, False, "东西不错"),
        ("Logistics", "positive", 1, False, "京东物流也非常快"),
    ],
    159029: [
        ("Quality", "positive", 1, False, "很好，值得信赖"),
        ("Service", "positive", 1, False, "客服也很热心周到"),
    ],
    159175: [
        ("Logistics", "positive", 1, False, "送货快"),
        ("Quality", "positive", 1, False, "质量好"),
    ],
    159679: [
        ("Price", "neutral", 2, False, "一般，毕竟价格在这"),
    ],
    160623: [
        ("Efficacy", "positive", 1, False, "这家的饮片的真是太好用了，用了第一次就还想再用一次"),
        ("Quality", "positive", 1, False, "饮片我真的是非常喜欢买这个"),
        ("Logistics", "positive", 1, False, "收到快递后迫不及待的拆了包装"),
        ("Service", "positive", 1, False, "最后看到这家店的评价不错就决定在这家店买"),
    ],
    160642: [
        ("Description", "negative", 4, True, "我的里面有一盒就3张"),
    ],
    162054: [
        ("SideEffect", "negative", 4, True, "用了皮肤变得很红很红"),
    ],
    169346: [
        ("Price", "positive", 1, False, "双十一价格特别便宜"),
        ("Quality", "negative", 3, True, "但是质量堪忧"),
        ("Taste", "negative", 4, True, "白色的那个有股塑料味，刺鼻，不敢用了"),
    ],
    171359: [
        ("Packaging", "positive", 1, False, "包装都挺好的"),
        ("Quality", "negative", 3, True, "有部分还是有比较多的**的。看来纯度不好，胶质不是很多"),
    ],
    173130: [
        ("Quality", "positive", 1, False, "一如既往的好品质，非常喜欢的一款产品"),
    ],
    174026: [
        ("Quality", "positive", 1, False, "质量真的很好"),
        ("Description", "positive", 1, False, "与卖家描述的一样"),
    ],
    178701: [
        ("Packaging", "negative", 3, True, "这次连密封都没有了"),
        ("Freshness", "negative", 3, True, "感觉不是太干啊"),
    ],
    178714: [
        ("Description", "negative", 4, True, "虚假宣传 赠送5片的字特别大 赠完即止的字体根本看不见"),
    ],
    178838: [
        ("Taste", "negative", 4, True, "味道很怪，不能喝这东西"),
    ],
    179374: [
        ("Authenticity", "negative", 4, True, "这个长白山人参怎么是安徽产的"),
    ],
    184112: [
        ("Description", "positive", 1, False, "产品与描述基本一致"),
        ("Logistics", "positive", 1, False, "快递很给力"),
    ],
    184853: [
        ("Authenticity", "negative", 4, True, "怀疑不是新会的陈皮"),
        ("Taste", "negative", 4, True, "味道太淡"),
    ],
    191707: [
        ("Quality", "negative", 4, True, "延误多天发过来压根是坏的"),
        ("Logistics", "negative", 4, True, "延误多天发过来"),
        ("Service", "negative", 4, True, "快递不处理！商家也不做处理！一味的推脱坑害消费者"),
    ],
    194464: [
        ("Packaging", "negative", 4, True, "袋子发过来破损的"),
        ("Logistics", "negative", 4, True, "8号补发到14号还没到"),
        ("Service", "negative", 4, True, "说再补发一个袋子走普通快递"),
    ],
    201663: [
        ("Description", "negative", 4, True, "总256克，有23克的干燥剂，还有超过八角的"),
        ("Price", "negative", 4, False, "不值得购买，谁买谁上当"),
    ],
    202052: [
        ("Authenticity", "negative", 3, True, "产地是日本"),
        ("Description", "negative", 3, True, "跟老版本的不一样了"),
        ("Service", "negative", 4, True, "没有签收就自动显示收货了"),
        ("SideEffect", "negative", 4, True, "加了水杨酸，敏感肌用不了了"),
    ],
    202949: [
        ("Packaging", "negative", 3, True, "外面包装有点破损，不过保护的还行，里面没破"),
    ],
    204100: [
        ("Efficacy", "positive", 1, False, "保湿效果很好"),
    ],
    204202: [
        ("Logistics", "positive", 1, False, "京东自营发货很快"),
        ("Price", "positive", 1, False, "价格优惠"),
        ("Packaging", "positive", 1, False, "包装完好"),
    ],
    205336: [
        ("Quality", "positive", 1, False, "无坏枣，价格优惠这个商品的质量非常可靠"),
        ("Price", "positive", 1, False, "价格优惠"),
        ("Service", "positive", 1, False, "卖家的服务态度也很好"),
    ],
    205608: [
        ("Quality", "neutral", 2, False, "东西看着还可以"),
    ],
    206778: [
        ("Description", "negative", 3, True, "不明白为什么产品名字是压片糖果"),
    ],
    209701: [
        ("Efficacy", "positive", 1, False, "吃了后嗓子很舒服，清凉的"),
        ("Price", "positive", 1, False, "价格比较优惠"),
    ],
    211403: [
        ("Quality", "positive", 1, False, "东西质量非常好"),
        ("Description", "positive", 1, False, "与卖家描述的完全一致"),
        ("Logistics", "positive", 1, False, "发货速度非常快"),
        ("Packaging", "positive", 1, False, "包装非常仔细、严实"),
        ("Service", "positive", 1, False, "物流公司服务态度很好"),
    ],
    211468: [
        ("Quality", "negative", 4, True, "里面有头发"),
    ],
    216697: [
        ("Quality", "negative", 4, True, "人参有点发白霉了"),
    ],
    219356: [
        ("Authenticity", "negative", 4, True, "我可以断定这组不是正宗三七粉"),
        ("Taste", "negative", 3, True, "感觉口感不是很好"),
    ],
    219902: [
        ("Freshness", "negative", 5, True, "过期产品还拿出来卖，严重差评"),
    ],
    220401: [
        ("Quality", "negative", 5, True, "倒出一些泡开水后还是有一股臭味"),
    ],
    220817: [
        ("Efficacy", "positive", 1, False, "保湿，不油腻，容易吸收"),
        ("Price", "positive", 1, False, "性价比很高"),
        ("Authenticity", "positive", 1, False, "国名品牌值得推荐"),
    ],
    220827: [
        ("Quality", "negative", 4, True, "也太稀了吧，垃圾，不值"),
    ],
    222290: [
        ("Logistics", "positive", 1, False, "物流也很快"),
        ("Packaging", "positive", 1, False, "产品包装很好"),
        ("Efficacy", "neutral", 2, False, "效果不知道怎么样"),
        ("Taste", "positive", 1, False, "吃着淡淡的甜口"),
    ],
    223018: [
        ("Packaging", "positive", 1, False, "包装的很好"),
        ("Authenticity", "positive", 1, False, "是正品"),
        ("Efficacy", "positive", 1, False, "喝了效果还可以"),
    ],
    223522: [
        ("Packaging", "negative", 4, True, "买了几次就这次的包装都有漏气的"),
    ],
    224258: [
        ("Freshness", "negative", 4, True, "沉货，不新鲜"),
        ("Quality", "negative", 4, True, "不好喝，果然便宜没好货"),
    ],
    225013: [
        ("Authenticity", "positive", 1, False, "看起来应该是正品"),
    ],
    229263: [
        ("Service", "negative", 4, True, "这样做生意没有回头客"),
    ],
    230315: [
        ("Quality", "negative", 4, True, "买的东西，上面是伤，一眼就看出来了，几次都有问题"),
    ],
    230797: [
        ("Authenticity", "negative", 4, True, "不知什么时候起京东也有假货"),
        ("Quality", "negative", 3, True, "小内盖也很差，没用过两次就折了"),
    ],
    234044: [
        ("Packaging", "positive", 1, False, "独立包装干净卫生，也方便携带"),
        ("Efficacy", "positive", 1, False, "喉咙不舒服的含一个润喉降噪，非常好"),
        ("Authenticity", "positive", 1, False, "大品牌也买的放心"),
    ],
    234050: [
        ("Efficacy", "negative", 4, True, "吃了一点效果都没有"),
        ("Authenticity", "negative", 4, True, "这个川贝粉还不知道是什么东西做的"),
    ],
}
