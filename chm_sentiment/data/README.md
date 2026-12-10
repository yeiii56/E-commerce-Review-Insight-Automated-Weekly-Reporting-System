# 数据目录说明 / Data directory

- `chm.db` — **整理后的数据库**（cleaned / processed warehouse）。由初始数据集经清洗、去重、方面抽取和每日聚合生成的 SQLite 数据库，约 255 MB，使用 Git LFS 存储。表结构与处理规则见 [`../README.md`](../README.md) 和 [`../chm/schema.sql`](../chm/schema.sql)。

- `Chinese-Herbal-Medicine-Sentiment/` — **初始数据集**（raw dataset）。Hugging Face 导出的原始 parquet 文件，未做任何清洗。流水线默认从 `Chinese-Herbal-Medicine-Sentiment/data/` 读取数据（配置见 [`../chm/config.py`](../chm/config.py)）。
