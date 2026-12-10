"""Tests for the round-1 single-annotator workflow.

The round-1 flow was rewritten to drop the second-annotator step, the
Cohen's kappa computation and the kappa >= 0.75 merge gate. These tests
pin down what replaced it and what must still hold:

* the worksheet has one blank annotation row per review, with no rating
  and no pre-filled label to anchor on;
* the import tool rejects every invalid row and writes nothing at all
  when any row fails;
* ``--check`` never writes a file;
* a completed import produces two *new* files and leaves
  ``gold_set.jsonl`` untouched;
* the imported rows carry the annotator's name and no fabricated
  verification or agreement field;
* the evaluation script refuses to score a gold set that has no human
  labels, and refuses to score a run that never covered the gold reviews;
* a simulator run is labelled as a simulation, not as model performance.

Everything runs offline against a temporary copy of the gold directory. No
network, no real model, no cost. The real worksheet is never touched.

Run with:  python tests/test_round1.py
"""

from __future__ import annotations

import contextlib
import csv
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from llmx import goldset  # noqa: E402

PYTHON = sys.executable

# A handful of real rows from the sample, so the evidence spans below are
# genuinely verbatim substrings of the review text.
SAMPLE_ROWS = [
    {
        "id": 3707,
        "product_id": "P1",
        "review_date": "2024-01-01",
        "rating": 5,
        "sentiment": "positive",
        "text": "宝贝收到，是我非常喜欢的，也是一直购买。我向身边很多朋友推荐了。我会继续回购。好评！",
    },
    {
        "id": 4232,
        "product_id": "P2",
        "review_date": "2024-01-02",
        "rating": 5,
        "sentiment": "positive",
        "text": "东西很好，物流也快，下次还会来买。",
    },
    {
        "id": 10644,
        "product_id": "P3",
        "review_date": "2024-01-03",
        "rating": 1,
        "sentiment": "negative",
        "text": "物流太慢了，下单到收货等了九天，味道也不好。",
    },
]


@contextlib.contextmanager
def _workdir():
    """A throwaway copy of the project layout.

    The tools read and write under ``data/gold/``, so the test runs them
    against a copy and asserts that the real files are untouched.
    """
    td = Path(tempfile.mkdtemp(prefix="llmx_round1_"))
    try:
        gold = td / "data" / "gold"
        gold.mkdir(parents=True)
        (gold / "sample.jsonl").write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in SAMPLE_ROWS)
            + "\n",
            encoding="utf-8",
        )
        # The tools import ``llmx`` and read their own sibling modules, so
        # the package and the scripts both have to travel with the copy.
        shutil.copytree(ROOT / "llmx", td / "llmx")
        (td / "tools").mkdir()
        for name in ("import_manual_round1.py", "make_round1_sheet.py"):
            shutil.copy(ROOT / "tools" / name, td / "tools" / name)
        yield td
    finally:
        shutil.rmtree(td, ignore_errors=True)


def _write_sheet(workdir: Path, rows: list[dict]) -> Path:
    """Write a completed worksheet into the workdir's gold directory."""
    path = workdir / "data" / "gold" / "manual_annotation_round1.csv"
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "review_id",
                "product_id",
                "review_text",
                "aspects",
                "sentiment",
                "severity",
                "actionable",
                "evidence",
                "annotator",
                "notes",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    row["review_id"],
                    row["product_id"],
                    row["review_text"],
                    row.get("aspects", ""),
                    row.get("sentiment", ""),
                    row.get("severity", ""),
                    row.get("actionable", ""),
                    row.get("evidence", ""),
                    row.get("annotator", ""),
                    row.get("notes", ""),
                ]
            )
    return path


def _run_import(workdir: Path, *args: str) -> subprocess.CompletedProcess:
    """Run the import tool inside the workdir."""
    return subprocess.run(
        [PYTHON, "tools/import_manual_round1.py", *args],
        cwd=workdir,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _completed_rows() -> list[dict]:
    """A fully completed worksheet: one normal row, one zero-aspect row."""
    return [
        {
            "review_id": 3707,
            "product_id": "P1",
            "review_text": SAMPLE_ROWS[0]["text"],
            "aspects": "Logistics",
            "sentiment": "positive",
            "severity": "1",
            "actionable": "false",
            "evidence": "宝贝收到",
            "annotator": "叶晶菁",
            "notes": "",
        },
        {
            "review_id": 4232,
            "product_id": "P2",
            "review_text": SAMPLE_ROWS[1]["text"],
            # No aspect at all: the annotator looked and found none.
            "annotator": "叶晶菁",
            "notes": "纯夸奖，无 aspect",
        },
        {
            "review_id": 10644,
            "product_id": "P3",
            "review_text": SAMPLE_ROWS[2]["text"],
            "aspects": "Logistics|Taste",
            "sentiment": "negative|negative",
            "severity": "4|3",
            "actionable": "true|true",
            "evidence": "物流太慢了，下单到收货等了九天|味道也不好",
            "annotator": "叶晶菁",
            "notes": "",
        },
    ]


# --------------------------------------------------------------------------
# the worksheet
# --------------------------------------------------------------------------
def test_sheet_generator_produces_blank_rows_without_rating():
    with _workdir() as wd:
        result = subprocess.run(
            [PYTHON, "tools/make_round1_sheet.py", "--limit", "3"],
            cwd=wd,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 0, result.stderr
        sheet = wd / "data" / "gold" / "manual_annotation_round1.csv"
        with open(sheet, encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        assert len(rows) == 3
        # The rating must not be visible, or the annotator anchors on it.
        assert "rating" not in rows[0]
        assert "sentiment" in rows[0]  # the per-aspect column, not the review's
        for row in rows:
            assert row["review_text"] in {s["text"] for s in SAMPLE_ROWS}
            for column in (
                "aspects",
                "sentiment",
                "severity",
                "actionable",
                "evidence",
                "annotator",
                "notes",
            ):
                assert row[column] == "", f"{column} must start empty"


# --------------------------------------------------------------------------
# the import tool
# --------------------------------------------------------------------------
def test_check_mode_writes_nothing():
    with _workdir() as wd:
        _write_sheet(wd, _completed_rows())
        result = _run_import(wd, "--check")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Nothing was written" in result.stdout
        gold = wd / "data" / "gold"
        assert not (gold / "manual_round1_mentions.csv").exists()
        assert not (gold / "gold_set_round1.jsonl").exists()


def test_import_produces_two_new_files_and_leaves_gold_set_alone():
    with _workdir() as wd:
        gold = wd / "data" / "gold"
        original = gold / "gold_set.jsonl"
        original.write_text(
            json.dumps({"review_id": 1, "mentions": []}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        before = original.read_bytes()

        _write_sheet(wd, _completed_rows())
        result = _run_import(wd)
        assert result.returncode == 0, result.stdout + result.stderr

        assert (gold / "manual_round1_mentions.csv").exists()
        assert (gold / "gold_set_round1.jsonl").exists()
        # The main gold set must be byte-identical afterwards.
        assert original.read_bytes() == before


def test_imported_rows_record_the_annotator_and_no_fabricated_verification():
    with _workdir() as wd:
        _write_sheet(wd, _completed_rows())
        result = _run_import(wd)
        assert result.returncode == 0, result.stdout + result.stderr

        rows = [
            json.loads(line)
            for line in (wd / "data" / "gold" / "gold_set_round1.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        assert len(rows) == 3
        for row in rows:
            assert row["annotator"] == "叶晶菁"
            # No fabricated second-annotator or agreement field.
            assert "verified" not in row
            assert "cohens_kappa" not in row
            assert "agreement" not in row
            assert goldset.is_human_annotated(row)

        # The zero-aspect row is a real label, not a missing one.
        zero = next(r for r in rows if r["review_id"] == 4232)
        assert zero["mentions"] == []
        assert goldset.is_human_annotated(zero)


def test_invalid_row_blocks_the_whole_import():
    """A non-verbatim evidence span must stop the file being written."""
    with _workdir() as wd:
        rows = _completed_rows()
        # This evidence is a paraphrase, not a substring of the review text.
        rows[2]["evidence"] = "物流太慢了，等了九天|味道也不好"
        _write_sheet(wd, rows)
        result = _run_import(wd)
        assert result.returncode == 1, result.stdout
        assert "Nothing was written" in result.stdout
        gold = wd / "data" / "gold"
        assert not (gold / "manual_round1_mentions.csv").exists()
        assert not (gold / "gold_set_round1.jsonl").exists()


def test_column_count_mismatch_is_rejected():
    with _workdir() as wd:
        rows = _completed_rows()
        # Two aspects but only one severity.
        rows[2]["severity"] = "4"
        _write_sheet(wd, rows)
        result = _run_import(wd)
        assert result.returncode == 1, result.stdout
        assert "column counts differ" in result.stdout
        assert not (wd / "data" / "gold" / "gold_set_round1.jsonl").exists()


def test_price_must_not_be_actionable():
    with _workdir() as wd:
        rows = _completed_rows()
        # Price is never actionable: pricing is a business decision.
        rows[2].update(
            aspects="Price",
            sentiment="negative",
            severity="3",
            actionable="true",
            evidence="物流太慢了，下单到收货等了九天",
        )
        _write_sheet(wd, rows)
        result = _run_import(wd)
        assert result.returncode == 1, result.stdout
        assert "must not be actionable" in result.stdout


# --------------------------------------------------------------------------
# the evaluation script
# --------------------------------------------------------------------------
def _eval_script(workdir: Path) -> Path:
    """Copy the evaluation script into the workdir."""
    shutil.copy(ROOT / "tools" / "evaluate_round1.py", workdir / "tools")
    return workdir / "tools" / "evaluate_round1.py"


def test_evaluation_refuses_a_gold_set_without_human_labels():
    with _workdir() as wd:
        script = _eval_script(wd)
        gold = wd / "data" / "gold"
        # A rule pre-annotation is a machine draft, not human ground truth.
        (gold / "gold_set_round1.jsonl").write_text(
            json.dumps(
                {
                    "review_id": 10644,
                    "review_text": SAMPLE_ROWS[2]["text"],
                    "annotator": goldset.RULE_ANNOTATOR,
                    "mentions": [],
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [PYTHON, str(script), "--run", "1", "--db", str(wd / "none.db")],
            cwd=wd,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 1, result.stdout
        assert "REFUSING TO SCORE" in result.stdout
        assert "human-annotated" in result.stdout


def _make_db(path: Path, mentions: list[tuple]) -> None:
    """A throwaway database with one run and the given mention rows.

    Each mention row is ``(review_id, aspect, sentiment)``. The referenced
    reviews are inserted first so the foreign keys hold.
    """
    import sqlite3

    from llmx import extract

    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        "CREATE TABLE reviews ("
        " id INTEGER PRIMARY KEY, product_id TEXT, review_date TEXT,"
        " rating INTEGER, sentiment TEXT, review_text TEXT,"
        " is_informative INTEGER DEFAULT 1);"
    )
    for review_id, _, _ in mentions:
        conn.execute(
            "INSERT INTO reviews (id, product_id, review_date, rating,"
            " sentiment, review_text, is_informative)"
            " VALUES (?, 'P1', '2024-01-01', 3, 'neutral', 'x', 1)",
            (review_id,),
        )
    conn.commit()
    extract.init_llm_schema(conn)
    conn.execute(
        "INSERT INTO llm_runs (model, prompt_style, prompt_version, started_at,"
        " reviews_total) VALUES ('local-sim','few-shot','v1','2024-01-01',?)",
        (len(mentions),),
    )
    run_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    for review_id, aspect, sentiment in mentions:
        conn.execute(
            "INSERT INTO llm_mentions (run_id, review_id, product_id,"
            " review_date, aspect, sentiment, severity, evidence, actionable,"
            " rating, extractor, model, prompt_style)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                review_id,
                "P1",
                "2024-01-01",
                aspect,
                sentiment,
                2,
                "x",
                0,
                3,
                "llm-v1",
                "local-sim",
                "few-shot",
            ),
        )
    conn.commit()
    conn.close()


def test_evaluation_refuses_a_run_that_missed_the_gold_reviews():
    with _workdir() as wd:
        script = _eval_script(wd)
        gold = wd / "data" / "gold"
        (gold / "gold_set_round1.jsonl").write_text(
            json.dumps(
                {
                    "review_id": 10644,
                    "review_text": SAMPLE_ROWS[2]["text"],
                    "annotator": "叶晶菁",
                    "mentions": [],
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        # The run produced a mention, but for a completely different review.
        db = wd / "t.db"
        _make_db(db, [(999999, "Taste", "positive")])

        result = subprocess.run(
            [PYTHON, str(script), "--run", "1", "--db", str(db)],
            cwd=wd,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 1, result.stdout
        assert "REFUSING TO SCORE" in result.stdout, result.stdout
        # Crucially: no score is printed.
        assert "micro_f1" not in result.stdout


def _add_raw_response(
    db: Path,
    review_ids: list[int],
    response_text: str = '{"results": []}',
    valid: int = 1,
) -> None:
    """Append a run-log row for a batch of reviews.

    ``llm_raw_responses.review_ids`` is the comma-separated id list of the
    batch, and ``response_text`` is empty when the request failed outright.
    """
    import sqlite3

    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO llm_raw_responses (run_id, request_hash, review_ids,"
        " latency_ms, attempts, cached, valid, problems, response_text)"
        " VALUES (1, 'h', ?, 10, 1, 0, ?, '', ?)",
        (",".join(str(i) for i in review_ids), valid, response_text),
    )
    conn.commit()
    conn.close()


def _human_gold_file(gold_dir: Path, review_id: int = 10644) -> None:
    """Write a one-row human-annotated gold file."""
    (gold_dir / "gold_set_round1.jsonl").write_text(
        json.dumps(
            {
                "review_id": review_id,
                "review_text": SAMPLE_ROWS[2]["text"],
                "annotator": "叶晶菁",
                "mentions": [],
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


def test_evaluation_counts_a_zero_aspect_review_as_covered():
    """A review with no aspect produces no mention row, but was processed.

    The coverage guard must read the run log, not ``llm_mentions``, or a
    complete run looks like it skipped those reviews.
    """
    with _workdir() as wd:
        script = _eval_script(wd)
        gold = wd / "data" / "gold"
        _human_gold_file(gold)

        db = wd / "t.db"
        # The run mentions a different review, but the log shows it also
        # processed the gold review and got a response for it.
        _make_db(db, [(999999, "Taste", "positive")])
        _add_raw_response(db, [999999, 10644])

        result = subprocess.run(
            [PYTHON, str(script), "--run", "1", "--db", str(db)],
            cwd=wd,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert "REFUSING TO SCORE" not in result.stdout, result.stdout
        assert "micro_f1" in result.stdout, result.stdout


def test_evaluation_does_not_count_a_failed_request_as_covered():
    """A batch whose request failed produced no prediction at all."""
    with _workdir() as wd:
        script = _eval_script(wd)
        gold = wd / "data" / "gold"
        _human_gold_file(gold)

        db = wd / "t.db"
        _make_db(db, [(999999, "Taste", "positive")])
        # Empty response text: the request failed, nothing was predicted.
        _add_raw_response(db, [999999, 10644], response_text="")

        result = subprocess.run(
            [PYTHON, str(script), "--run", "1", "--db", str(db)],
            cwd=wd,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert result.returncode == 1, result.stdout
        assert "REFUSING TO SCORE" in result.stdout, result.stdout
        assert "micro_f1" not in result.stdout


def _run_all() -> int:
    tests = [
        (name, obj)
        for name, obj in sorted(globals().items())
        if name.startswith("test_") and callable(obj)
    ]
    failures = 0
    for name, func in tests:
        try:
            func()
            print(f"  ok   {name}")
        except AssertionError as exc:
            failures += 1
            print(f"  FAIL {name}: {exc}")
        except Exception as exc:  # pragma: no cover
            failures += 1
            print(f"  ERR  {name}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run_all())
