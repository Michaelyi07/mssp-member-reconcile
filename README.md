# Member Master Data Migration Reconciliation

Order S4-GO-029: reconciliation CLI comparing a pre-migration CSV export with PostgreSQL 16 across five data categories (enterprises, contacts, contact-enterprise links, tags, tag links): row counts, source_id→UUID mapping, normalized field-by-field comparison, business rules, masked CSV detail.

All data fictional; no real personal or enterprise information; no client name appears in this repository.

## What is inside

| Path | Content |
|---|---|
| `scripts/reconcile_members.py` | The reconciliation CLI (4 layers: counts / mapping / fields / business rules; exit 0 when zero discrepancies, 1 otherwise, 2 on input errors) |
| `scripts/normalize.py` | The three normalization rules + phone masking (each rule independently unit-tested) |
| `scripts/make_fixture.py` | Fictional fixture builder: `--mode dirty` (13 enterprises / 21 contacts / 4 tags seeded with all 6 known discrepancy types), `--mode clean` (zero discrepancies), `--mode bench` (1000 enterprises + 5000 contacts + 50 tags) |
| `docs/normalization_rules.md` | Documented normalization rules (trim / NFKC full-width→half-width / country-code strip) and masking spec |
| `tests/` | 19 pytest tests covering all 5 acceptance criteria (`pytest.ini` sets `pythonpath = .`) |
| `evidence/` | Raw run outputs: `pytest_run.txt`, `reconcile_dirty_run.txt`, `summary_sample.md`, `detail_sample.csv` (masked), `reconcile_bench.log` |
| `verify_gates.py` | Per-AC verification gates (pytest subsets) |

## How to run

Requires Python 3.11+, PostgreSQL 16 (tested 16.9), psycopg2-binary (tested 2.9.13).

```bash
# 0. build a fictional fixture and seed it into your PostgreSQL 16 instance
#    (the fixture builder reads DATABASE_URL from the environment, same as the CLI)
export DATABASE_URL="host=127.0.0.1 port=5432 dbname=your_test_db user=your_user"
python scripts/make_fixture.py --mode dirty --out fixtures/dirty

# 1. run the reconciliation (DSN comes from the environment only)
python scripts/reconcile_members.py --source fixtures/dirty/source --out-dir out
# exit code 0 = zero discrepancies, 1 = discrepancies found, 2 = input error

# 2. run the test suite (creates its own precheck_2957_* databases on the
#    PostgreSQL instance configured in the test constants, host 127.0.0.1 port 5433)
python -m pytest -q

# 3. per-AC gate summary
python verify_gates.py
```

Optional flags: `--site <site_id>` restricts the comparison to one site; `--sample N` compares only the first N source records per object (the row-count layer is skipped under sampling since a sample cannot be compared against the full database; the exit code reflects only the filtered scope).

The database DSN is read from the `DATABASE_URL` environment variable only — never passed on the command line and never written to any file.

## Acceptance criteria mapping

| AC | Where | Verified by |
|---|---|---|
| 1. All 6 discrepancy types detected (missing, duplicate, many-to-one, field mismatch, no associated enterprise, duplicate credit code) | `scripts/make_fixture.py --mode dirty` seeds all six; the 4-layer reconciliation detects each | `tests/test_reconcile_pg.py::test_all_six_discrepancy_types_detected` (each type count ≥ 1) + `evidence/reconcile_dirty_run.txt` |
| 2. Exit code 0 when 0 discrepancies, non-zero otherwise | `main()` aggregation | `test_exit_zero_on_clean_fixture`, `test_exit_nonzero_on_dirty_fixture`, plus bad-CSV → exit 2 and filtered-scope boundaries |
| 3. All phones masked in the detail CSV | `normalize.mask_phone` applied to every emitted phone cell | `test_detail_csv_has_zero_eleven_digit_sequences` (full-file 11-digit scan: zero matches) |
| 4. Dedicated unit test per normalization rule | `scripts/normalize.py` | `tests/test_normalization.py` (one test per rule + chain/NULL/mask boundaries) |
| 5. 1000 enterprises + 5000 contacts full run < 2 minutes | `fixtures --mode bench` | `test_benchmark_1000_ent_5000_contacts_under_2_minutes` + `evidence/reconcile_bench.log` (measured 9.41 s, script-internal timer) |

## 口径说明（implementation choices where the ticket leaves room）

- **主键映射范围**：映射核对覆盖三个主对象（enterprise / contact / tag）；两类关系表按「端点经映射后的存在性」核对（link 的端点缺失时该 link 跳过，避免连带误报），映射表不要求含关系行。
- **missing** = 无映射行，或映射目标记录在 DB 中不存在。**duplicate** = 同一 (object_type, source_id) 有多行映射（此时跳过该源的逐条 missing 检查）。**many_to_one** = 多个被核对源记录映射到同一目标（这些源同时退出字段级比对，避免连带噪音）。
- **软删除**：DB 侧 `deleted_at IS NOT NULL` 的行不计入有效数、不参与字段比对与业务规则（边界：软删企业同码不触发 duplicate_credit_code，由 `test_soft_deleted_enterprise_does_not_trigger_code_rule` 断言）；映射目标查找仍含软删行，因此软删不误报 missing。
- **业务规则范围**：duplicate_credit_code 与 no_enterprise 在「被核对的唯一映射目标（未删）」范围内检查，`--site/--sample` 收窄同时收窄规则范围，退出码只反映过滤范围。
- **--sample**：每类对象取排序后前 N 条源记录；计数层跳过（抽样无法与库内总量可比）。
- **missing 连带效应**：DB 行被删会产生行数 count_mismatch（额外检测器，summary 中标注为 extra detector，不属于订单 6 类）。
- **所属企业双向核对**：源侧有 link 而库侧无 → 层次 4 报 no_enterprise；源侧无 link 而库侧有 → 层次 3 报 field_mismatch(field=enterprise)；两侧 link 目标不一致 → field_mismatch(field=enterprise)。源侧 link 的端点企业本身 missing/duplicate 时跳过该比对（避免连带误报）。
- **软删 link 解释**：指向软删除企业的 link 仍计入联系人的"已关联企业"集合（软删企业记录在库内仍存在；no_enterprise 只在联系人在库内没有任何 link 行时触发）。若验收方要求排除软删企业的关联，属口径调整，可在 load_db 的关系查询上加 `enterprise deleted_at IS NULL` 过滤。
- **业务规则范围**的补充：库侧多余的同码企业（无源记录）不触发 duplicate_credit_code；库侧无源记录的无关联联系人不触发 no_enterprise——核对范围以源记录及其映射目标为准。
- **输出**：`reconcile_summary.md`（差异汇总表，type code 与验收标准术语逐字对照）+ `reconcile_detail.csv`（8 列明细，手机号一律掩码；标准化后值输出，原始值不落盘）。

## 集成点（S2-CRM stub 对接点）

本单依赖 S2-CRM（CRM 核心对象），按订单约定用 stub 先行：

| Dependency | Stub in this repo | Swap point |
|---|---|---|
| 新系统对象表（enterprises / contacts / tags 及关系表） | `scripts/make_fixture.py` 内置 DDL（统一约定列：id UUID、org_id、site_id、created_at、created_by、updated_at、deleted_at） | `reconcile_members.py load_db()` 的 SELECT 语句（字段名一致即可无缝替换真实 schema） |
| 迁移映射表（source_id → 新 UUID） | `source/migration_mapping.csv`（object_type, source_id, target_id） | 若 S2-CRM 提供库内映射表，将 `load_mapping()` 改为查询该表；核对逻辑不变 |
| 源侧导出 CSV | `make_fixture.py` 生成的五类 CSV | 文件名与列名见 `SOURCE_FILES` 常量；列缺失的文件按 SKIP 记录原因，不中断运行 |

## Test results (real run)

见 `evidence/`：`19 passed`（pytest 9.2.0, Python 3.13.14, PostgreSQL 16.9 @127.0.0.1:5433, Windows Server）；六类差异全检出 exit 1 / clean exit 0；明细 CSV 11 位连号零命中；基准 9.41 s < 120 s。全部原始输出与逐命令退出码在 evidence 文件头部注明环境与版本。
