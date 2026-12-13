"""AC3 — 差异明细 CSV 全量扫描：无完整手机号（11 位连号零命中）。

真实子进程跑 dirty fixture 全量核对，扫描输出的 reconcile_detail.csv 全文。
"""
from __future__ import annotations

import csv
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "reconcile_members.py"
PG = os.environ.get("RECONCILE_TEST_PG",
                   "host=127.0.0.1 port=5433 user=postgres")  # env override supported
DSN = f"{PG} dbname=precheck_2957_mask"

ELEVEN_DIGITS = re.compile(r"\d{11}")


@pytest.fixture(scope="module")
def dirty_run(tmp_path_factory: pytest.TempPathFactory) -> dict:
    import psycopg2

    admin = psycopg2.connect(f"{PG} dbname=postgres")
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute("DROP DATABASE IF EXISTS precheck_2957_mask")
        cur.execute("CREATE DATABASE precheck_2957_mask")
    admin.close()

    base = tmp_path_factory.mktemp("mask")
    fx = base / "fx"
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "make_fixture.py"),
         "--mode", "dirty", "--out", str(fx)],
        check=True, capture_output=True, text=True,
        env={**os.environ, "DATABASE_URL": DSN},
    )
    out = base / "out"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--source", str(fx / "source"),
         "--out-dir", str(out)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "DATABASE_URL": DSN},
    )
    return {"proc": proc, "detail": out / "reconcile_detail.csv",
            "summary": out / "reconcile_summary.md"}


def test_detail_csv_has_zero_eleven_digit_sequences(dirty_run: dict) -> None:
    assert dirty_run["proc"].returncode == 1
    text = dirty_run["detail"].read_text(encoding="utf-8")
    assert ELEVEN_DIGITS.search(text) is None, (
        f"raw 11-digit sequence leaked into detail CSV: {ELEVEN_DIGITS.search(text)!r}"
    )


def test_masked_form_present_in_phone_rows(dirty_run: dict) -> None:
    rows = list(csv.DictReader(open(dirty_run["detail"], encoding="utf-8")))
    phone_rows = [r for r in rows if r["field"] == "phone"
                  and (r["source_value"] or r["target_value"])]
    assert phone_rows, "fixture must include at least one phone field mismatch row"
    for r in phone_rows:
        for v in (r["source_value"], r["target_value"]):
            if v:
                assert re.fullmatch(r"\d{3}\*{4}\d{4}", v), f"unmasked phone form: {v}"


def test_summary_never_prints_raw_phone(dirty_run: dict) -> None:
    text = dirty_run["summary"].read_text(encoding="utf-8")
    assert ELEVEN_DIGITS.search(text) is None
