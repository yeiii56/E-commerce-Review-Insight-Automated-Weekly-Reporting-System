"""Scraper / source adapters.

Everything upstream of the pipeline (the Hugging Face parquet export, a live
scraper dumping JSONL, a legacy ``.xls`` crawl) is adapted to the same
:class:`~chm.models.ReviewRecord`, so cleaning, storage and aggregation never
need to know where a review came from.

Adding a new source = subclass :class:`BaseAdapter` and implement
``iter_records()``.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Iterable, Iterator

import pandas as pd

from .models import ReviewRecord

log = logging.getLogger(__name__)

FIELD_ALIASES = {
    "product_id": (
        "product_id", "productid", "productId", "sku", "sku_id", "item_id",
        "goods_id", "goodsId", "商品id", "商品ID", "商品编号", "商品编码",
        "产品id", "产品ID",
    ),
    "user_key": (
        "username", "user_name", "user_id", "userid", "userId", "user", "nick",
        "nickname", "用户名", "用户id", "用户ID", "用户昵称", "昵称", "会员名",
    ),
    "review_text": (
        "review_text", "review", "content", "comment", "text", "body",
        "评论内容", "评论", "内容", "评价内容", "评价", "买家评价", "文本",
    ),
    "rating": (
        "rating", "score", "star", "stars", "rating_score", "评分", "星级",
        "分数", "得分", "总体评分",
    ),
    "sentiment_label": (
        "sentiment_label", "sentiment", "label", "polarity", "情感标签", "情感",
        "评价类型", "评论类型", "类型", "好评差评", "标签",
    ),
    "review_time": (
        "review_time", "time", "created_at", "create_time", "date",
        "publish_time", "timestamp", "评论时间", "评价时间", "时间", "日期",
        "下单时间",
    ),
    "source_file": (
        "source_file", "source", "file", "来源文件", "文件名",
    ),
}

BUCKET_TO_SENTIMENT = {"好评": "positive", "中评": "neutral", "差评": "negative"}
_XLS_NAME_RE = re.compile(r"(?P<product>\d+)[-_](?P<bucket>好评|中评|差评)")


def _canonical_map(columns: Iterable[str]) -> dict:
    """Build {raw_column: canonical_field} for one header row."""
    lookup = {alias.lower(): field for field, aliases in FIELD_ALIASES.items()
              for alias in aliases}
    mapping = {}
    for column in columns:
        field = lookup.get(str(column).strip().lower())
        if field:
            mapping[column] = field
    return mapping


def record_from_mapping(raw: dict, mapping: dict, source: str, source_ref: str = ""):
    """Turn an arbitrary raw dict into a canonical ReviewRecord."""
    data = {field: raw.get(column) for column, field in mapping.items()}
    data.setdefault("source_ref", source_ref)
    return ReviewRecord(
        product_id=data.get("product_id"),
        user_key=data.get("user_key"),
        review_text=data.get("review_text"),
        rating=data.get("rating"),
        sentiment_label=data.get("sentiment_label"),
        review_time=data.get("review_time"),
        source=source,
        source_ref=data.get("source_ref") or source_ref,
        raw=raw,
    )


class BaseAdapter:
    """Interface every source adapter implements."""

    source = "scraper"

    def __init__(self, path: "str | Path"):
        self.path = Path(path)

    def iter_records(self) -> Iterator[ReviewRecord]:
        raise NotImplementedError


class ParquetDatasetAdapter(BaseAdapter):
    """Hugging Face export: ``data/train-*.parquet`` + ``validation-*.parquet``."""

    source = "dataset"

    def __init__(self, path: "str | Path", splits: Iterable[str] = ("train", "validation")):
        super().__init__(path)
        self.splits = tuple(splits)

    def _files(self) -> "list[Path]":
        files: list[Path] = []
        if self.path.is_file():
            files.append(self.path)
            return files
        for split in self.splits:
            files.extend(sorted(self.path.glob(f"{split}-*.parquet")))
        if not files:
            files.extend(sorted(self.path.glob("*.parquet")))
        return files

    def iter_records(self) -> Iterator[ReviewRecord]:
        for file in self._files():
            log.info("reading %s", file.name)
            frame = pd.read_parquet(file)
            mapping = _canonical_map(frame.columns)
            missing = {"product_id", "review_text"} - set(mapping.values())
            if missing:
                raise ValueError(f"{file}: missing columns {sorted(missing)}")
            source_col = next(
                (c for c, f in mapping.items() if f == "source_ref"), None
            )
            for row in frame.itertuples(index=False):
                raw = row._asdict()
                yield record_from_mapping(
                    raw,
                    mapping,
                    self.source,
                    str(raw.get(source_col, "")) if source_col else file.name,
                )


class TabularScraperAdapter(BaseAdapter):
    """CSV / TSV exports produced by a scraper."""

    source = "scraper"

    def iter_records(self) -> Iterator[ReviewRecord]:
        for file in self._files():
            log.info("reading %s", file.name)
            sep = "\t" if file.suffix.lower() == ".tsv" else ","
            frame = pd.read_csv(
                file, sep=sep, dtype=str, keep_default_na=False
            )
            mapping = _canonical_map(frame.columns)
            source_col = next(
                (c for c, f in mapping.items() if f == "source_ref"), None
            )
            for row in frame.itertuples(index=False):
                raw = row._asdict()
                yield record_from_mapping(
                    raw,
                    mapping,
                    self.source,
                    str(raw.get(source_col, "")) if source_col else file.name,
                )

    def _files(self) -> "list[Path]":
        files: list[Path] = []
        if self.path.is_file():
            files.append(self.path)
            return files
        for pattern in ("*.csv", "*.tsv"):
            files.extend(sorted(self.path.glob(pattern)))
        return files


class JsonScraperAdapter(BaseAdapter):
    """JSON array / ``{"data": [...]}`` / JSON Lines dumps."""

    source = "scraper"

    def iter_records(self) -> Iterator[ReviewRecord]:
        for file in self._files():
            log.info("reading %s", file.name)
            rows = self._load(file)
            if not rows:
                continue
            if isinstance(rows, dict):
                rows = [rows]
            mapping = _canonical_map(rows[0].keys())
            source_col = next(
                (c for c, f in mapping.items() if f == "source_ref"), None
            )
            for raw in rows:
                yield record_from_mapping(
                    raw,
                    mapping,
                    self.source,
                    str(raw.get(source_col, "")) if source_col else file.name,
                )

    @staticmethod
    def _load(file: Path) -> Iterable[dict]:
        if file.suffix.lower() == ".jsonl":
            with open(file, "r", encoding="utf-8") as fh:
                return [json.loads(line) for line in fh if line.strip()]
        with open(file, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        if isinstance(payload, dict):
            payload = payload.get("data") or payload.get("reviews") or []
        return payload

    def _files(self) -> "list[Path]":
        files: list[Path] = []
        if self.path.is_file():
            files.append(self.path)
            return files
        for pattern in ("*.json", "*.jsonl"):
            files.extend(sorted(self.path.glob(pattern)))
        return files


class XlsScraperAdapter(BaseAdapter):
    """Legacy ``<product_id>-<好评|中评|差评>.xls`` crawl files.

    The filename carries the product id and the sentiment bucket, which is
    used when the sheet itself has no rating column.
    """

    source = "scraper"

    def iter_records(self) -> Iterator[ReviewRecord]:
        try:
            import xlrd  # noqa: F401
        except ImportError:
            log.warning(
                "xlrd is not installed - .xls files may fail to open; "
                "convert them to .xlsx or CSV first"
            )
        for file in self._files():
            log.info("reading %s", file.name)
            match = _XLS_NAME_RE.search(file.name)
            file_product = match.group("product") if match else None
            file_bucket = match.group("bucket") if match else None
            try:
                frame = pd.read_excel(file, dtype=str, keep_default_na=False)
            except Exception as exc:
                log.error("cannot read %s: %s", file.name, exc)
                continue
            mapping = _canonical_map(frame.columns)
            source_col = next(
                (c for c, f in mapping.items() if f == "source_ref"), None
            )
            for row in frame.itertuples(index=False):
                raw = row._asdict()
                record = record_from_mapping(
                    raw,
                    mapping,
                    self.source,
                    str(raw.get(source_col, "")) if source_col else file.name,
                )
                record.product_id = record.product_id or file_product or ""
                if record.rating in (None, ""):
                    record.rating = None
                if record.sentiment_label in (None, ""):
                    record.sentiment_label = BUCKET_TO_SENTIMENT.get(file_bucket)
                yield record

    def _files(self) -> "list[Path]":
        files: list[Path] = []
        if self.path.is_file():
            files.append(self.path)
            return files
        for pattern in ("*.xls", "*.xlsx"):
            files.extend(sorted(self.path.glob(pattern)))
        return files


def build_adapter(
    kind: str, path: "str | Path", splits: Iterable[str] = ("train", "validation")
) -> BaseAdapter:
    """Factory used by the CLI: ``dataset | json | csv | xls``."""
    kind = (kind or "").lower()
    if kind in ("dataset", "parquet", "hf"):
        return ParquetDatasetAdapter(path, splits=splits)
    if kind in ("json", "jsonl"):
        return JsonScraperAdapter(path)
    if kind in ("csv", "tsv"):
        return TabularScraperAdapter(path)
    if kind in ("xls", "xlsx", "excel"):
        return XlsScraperAdapter(path)
    raise ValueError(f"unknown source kind: {kind} (expected dataset|json|csv|xls)")
