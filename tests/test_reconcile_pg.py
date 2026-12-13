"""AC1/AC2/AC5 — 六类差异全检出、退出码语义、过滤范围、性能基准。

全部走真实 PostgreSQL 16（127.0.0.1:5433，虚构库 precheck_2957_{dirty,clean,bench}）。
DB 连接串只经环境变量 DATABASE_URL 传入，不写入任何文件。
"""
from __future__ import annotations

import csv
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "reconcile_members.py"
MAKE = ROOT / "scripts" / "make_fixture.py"
PG = os.environ.get("RECONCILE_TEST_PG",
                   "host=127.0.0.1 port=5433 user=postgres")  # env override supported

SITE_C = "c5555555-5555-4555-8555-5555555555c5"  # dirty fixture 中完全干净的站点

SIX_TYPES = ["missing", "duplicate", "many_to_one", "field_mismatch",
             "no_enterprise", "duplicate_credit_code"]


def run_reconcile(source: Path, out_dir: Path, dsn: str,
                  extra: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": dsn}
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--source", str(source),
         "--out-dir", str(out_dir), *extra],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, timeout=600,
    )


def detail_rows(out_dir: Path) -> list[dict]:
    detail = out_dir / "reconcile_detail.csv"
    with open(detail, encoding="utf-8") as f:
        return list(csv.DictReader(f))


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory: pytest.TempPathFactory) -> dict:
    import psycopg2

    base = tmp_path_factory.mktemp("fx")
    fx: dict[str, dict] = {}
    for mode in ("dirty", "clean", "bench"):
        dbname = f"precheck_2957_{mode}"
        admin = psycopg2.connect(f"{PG} dbname=postgres")
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {dbname}")
            cur.execute(f"CREATE DATABASE {dbname}")
        admin.close()

        out = base / mode
        subprocess.run(
            [sys.executable, str(MAKE), "--mode", mode, "--out", str(out)],
            check=True, capture_output=True, text=True,
            env={**os.environ, "DATABASE_URL": f"{PG} dbname={dbname}"},
        )
        fx[mode] = {"dir": out, "dsn": f"{PG} dbname={dbname}"}
    return fx


# ---------- AC1: all 6 discrepancy types detected ----------

def test_all_six_discrepancy_types_detected(fixtures: dict, tmp_path: Path) -> None:
    out = tmp_path / "out_dirty"
    proc = run_reconcile(fixtures["dirty"]["dir"] / "source", out,
                         fixtures["dirty"]["dsn"])
    assert proc.returncode == 1, f"dirty fixture must exit 1\n{proc.stdout}\n{proc.stderr}"
    rows = detail_rows(out)
    types = {r["discrepancy_type"] for r in rows}
    for t in SIX_TYPES:
        n = sum(1 for r in rows if r["discrepancy_type"] == t)
        assert n >= 1, f"discrepancy type {t!r} not detected (got {sorted(types)})"


def test_summary_maps_type_codes_to_ac_terms(fixtures: dict, tmp_path: Path) -> None:
    out = tmp_path / "out_sum"
    run_reconcile(fixtures["dirty"]["dir"] / "source", out, fixtures["dirty"]["dsn"])
    summary = (out / "reconcile_summary.md").read_text(encoding="utf-8")
    for term in ("missing", "duplicate", "many-to-one", "field mismatch",
                 "no associated enterprise", "duplicate credit code"):
        assert term in summary, f"AC term {term!r} missing from summary table"


def test_soft_deleted_enterprise_does_not_trigger_code_rule(
        fixtures: dict, tmp_path: Path) -> None:
    # 边界：E0013 软删除同码企业不触发 duplicate_credit_code
    out = tmp_path / "out_soft"
    run_reconcile(fixtures["dirty"]["dir"] / "source", out, fixtures["dirty"]["dsn"])
    rows = detail_rows(out)
    code_rows = [r for r in rows if r["discrepancy_type"] == "duplicate_credit_code"]
    assert len(code_rows) == 1, "only one shared credit_code group (live pairs) must trigger"
    assert "E0013" not in (code_rows[0]["target_id"] or "")


# ---------- AC2: exit codes ----------

def test_exit_zero_on_clean_fixture(fixtures: dict, tmp_path: Path) -> None:
    out = tmp_path / "out_clean"
    proc = run_reconcile(fixtures["clean"]["dir"] / "source", out,
                         fixtures["clean"]["dsn"])
    assert proc.returncode == 0, f"clean fixture must exit 0\n{proc.stdout}\n{proc.stderr}"
    assert "0 discrepancy" in proc.stdout


def test_exit_nonzero_on_dirty_fixture(fixtures: dict, tmp_path: Path) -> None:
    out = tmp_path / "out_dirty2"
    proc = run_reconcile(fixtures["dirty"]["dir"] / "source", out,
                         fixtures["dirty"]["dsn"])
    assert proc.returncode == 1


def test_exit_code_reflects_filtered_scope(fixtures: dict, tmp_path: Path) -> None:
    # 边界：干净站点 SITE_C 过滤后退出码为 0（差异种子全部在其它站点）
    out = tmp_path / "out_site"
    proc = run_reconcile(fixtures["dirty"]["dir"] / "source", out,
                         fixtures["dirty"]["dsn"], ("--site", SITE_C))
    assert proc.returncode == 0, (
        f"filtered clean site must exit 0\n{proc.stdout}\n{proc.stderr}"
    )


def test_sample_restricts_scope_and_exit_code(fixtures: dict, tmp_path: Path) -> None:
    # --sample 2 on clean fixture：抽样子集仍零差异
    out = tmp_path / "out_sample"
    proc = run_reconcile(fixtures["clean"]["dir"] / "source", out,
                         fixtures["clean"]["dsn"], ("--sample", "2"))
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"


def test_bad_csv_is_distinct_nonzero_not_false_zero(
        fixtures: dict, tmp_path: Path) -> None:
    # 边界：CSV 解析失败 → 独立非零退出码 2，绝不能误报干净（false 0）
    bad = tmp_path / "bad"
    bad.mkdir()
    bad_src = bad / "source"
    shutil.copytree(fixtures["clean"]["dir"] / "source", bad_src)
    (bad_src / "enterprises.csv").write_bytes(b"\xff\xfe\x00 broken\xff not utf8")
    out = tmp_path / "out_bad"
    proc = run_reconcile(bad_src, out, fixtures["clean"]["dsn"])
    assert proc.returncode == 2, f"bad CSV must exit 2, got {proc.returncode}"
    assert "cannot parse" in (proc.stderr or "")


def test_all_source_files_missing_is_fail_closed(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    out = tmp_path / "out_empty"
    proc = run_reconcile(empty, out, f"{PG} dbname=postgres")
    assert proc.returncode == 2, "empty source dir must fail closed with exit 2"


def test_source_link_removed_but_db_link_present_is_reported(
        tmp_path: Path) -> None:
    # 边界（MAJOR-1 回归）：源侧联系人无 link、库侧有 link → field_mismatch(field=enterprise)，
    # 绝不允许假 0 退出
    import psycopg2

    dbname = "precheck_2957_link"
    admin = psycopg2.connect(f"{PG} dbname=postgres")
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {dbname}")
        cur.execute(f"CREATE DATABASE {dbname}")
    admin.close()

    dsn = f"{PG} dbname={dbname}"
    fx = tmp_path / "linkfx"
    subprocess.run(
        [sys.executable, str(MAKE), "--mode", "clean", "--out", str(fx)],
        check=True, capture_output=True, text=True,
        env={**os.environ, "DATABASE_URL": dsn},
    )
    # 库侧给第一个联系人加一条源侧没有的 link
    extra_link_id = "aaaaaaaa-1111-4111-8111-1111111111a1"
    with psycopg2.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM contacts ORDER BY id LIMIT 1")
            contact_id = cur.fetchone()[0]
            cur.execute("SELECT id FROM enterprises ORDER BY id LIMIT 1")
            ent_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO contact_enterprise_links (id, contact_id, enterprise_id)"
                " VALUES (%s, %s, %s)",
                (extra_link_id, contact_id, ent_id))
    out = tmp_path / "out_link"
    proc = run_reconcile(fx / "source", out, dsn)
    assert proc.returncode == 1, (
        "DB-side extra link must produce a discrepancy, not a false clean exit\n"
        f"{proc.stdout}\n{proc.stderr}"
    )
    rows = detail_rows(out)
    ent_rows = [r for r in rows
                if r["field"] == "enterprise" and r["object_type"] == "contact"]
    assert ent_rows, "extra DB-side link must be reported as field_mismatch(field=enterprise)"


# ---------- AC5: benchmark ----------

def test_benchmark_1000_ent_5000_contacts_under_2_minutes(
        fixtures: dict, tmp_path: Path) -> None:
    import time

    out = tmp_path / "out_bench"
    started = time.perf_counter()
    proc = run_reconcile(fixtures["bench"]["dir"] / "source", out,
                         fixtures["bench"]["dsn"])
    elapsed = time.perf_counter() - started
    # 计时口径：从 CSV 读取到明细写出（fixture 生成时间不计入，由 module fixture 生成）
    assert proc.returncode == 0, f"bench fixture is fully consistent\n{proc.stdout}"
    m = re.search(r"([\d.]+)s", proc.stdout)
    assert m, f"reconcile must report elapsed seconds: {proc.stdout}"
    script_elapsed = float(m.group(1))
    assert script_elapsed < 120, (
        f"full reconciliation of 1000 enterprises + 5000 contacts took"
        f" {script_elapsed:.2f}s (script-internal timer), limit 120s"
    )
    print(f"benchmark: {script_elapsed:.2f}s (script timer), "
          f"{elapsed:.2f}s (wall incl. interpreter)")
