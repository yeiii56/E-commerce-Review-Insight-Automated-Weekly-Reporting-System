# 数据目录说明 / Data directory

- `chm.db` — **整理后的数据库**（cleaned / processed warehouse）。由初始数据集经清洗、去重、方面抽取和每日聚合生成的 SQLite 数据库，约 255 MB，使用 Git LFS 存储。表结构与处理规则见 [`../README.md`](../README.md) 和 [`../chm/schema.sql`](../chm/schema.sql)。

- 初始数据集（raw dataset）不在此目录，而是位于仓库根目录下独立的 [`Chinese-Herbal-Medicine-Sentiment/`](../../Chinese-Herbal-Medicine-Sentiment/)。流水线默认从其中的 `data/` 读取 parquet 文件（配置见 [`../chm/config.py`](../chm/config.py)）。
