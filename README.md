# E-commerce-Review-Insight-Automated-Weekly-Reporting-System

## 数据说明 / Data layout

`data-engineering` 分支包含中药电商评论数据工程流水线的**初始数据集**与**整理后的数据库**，两者是相互独立的顶层目录。

| 路径 | 说明 |
|---|---|
| `Chinese-Herbal-Medicine-Sentiment/` | **初始数据集**（raw dataset，Hugging Face parquet 导出，未经清洗，与 `chm_sentiment/` 无包含关系） |
| `Chinese-Herbal-Medicine-Sentiment/data/*.parquet` | 原始训练集与验证集，共 234,879 行 |
| `chm_sentiment/` | **整理后的数据库 + 处理代码**（processed / cleaned） |
| `chm_sentiment/data/chm.db` | 清洗、去重、方面抽取与每日聚合后的 SQLite 数据仓库（约 255 MB，通过 Git LFS 存储） |
| `chm_sentiment/chm/` | 导入、清洗、抽取、聚合与 CLI 代码 |

处理关系：

```
Chinese-Herbal-Medicine-Sentiment/ (初始数据集 / raw，独立顶层目录)
        │  chm_sentiment/chm/ 清洗 → 去重 → 方面抽取 → 聚合
        ▼
chm_sentiment/data/chm.db (整理后的数据库 / cleaned warehouse)
```

流水线默认从仓库根目录的 `Chinese-Herbal-Medicine-Sentiment/data/` 读取初始数据集，无需设置环境变量。详细说明见 [`chm_sentiment/README.md`](chm_sentiment/README.md)。
