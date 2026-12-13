# -*- coding: utf-8 -*-
"""verify_gates.py — per-AC verification gates (pytest-subset mode).

每条 AC 跑一个聚焦 pytest 子集，报告真实 pytest summary 行；exit 0 仅当全过。
GATES 表按本单验收标准填（AC 描述 -> 测试节点名列表）。
"""
from __future__ import annotations

import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

PY = sys.executable
GATES = [
    ("AC1: all 6 discrepancy types detected on the dirty fixture (real PostgreSQL 16)",
     "tests/test_reconcile_pg.py",
     ["test_all_six_discrepancy_types_detected",
      "test_summary_maps_type_codes_to_ac_terms",
      "test_soft_deleted_enterprise_does_not_trigger_code_rule"]),
    ("AC2: exit code 0 on clean, non-zero on discrepancies (real subprocess)",
     "tests/test_reconcile_pg.py",
     ["test_exit_zero_on_clean_fixture",
      "test_exit_nonzero_on_dirty_fixture",
      "test_exit_code_reflects_filtered_scope",
      "test_sample_restricts_scope_and_exit_code",
      "test_bad_csv_is_distinct_nonzero_not_false_zero",
      "test_all_source_files_missing_is_fail_closed"]),
    ("AC3: no complete phone number in the detail CSV",
     "tests/test_phone_mask.py",
     ["test_detail_csv_has_zero_eleven_digit_sequences",
      "test_masked_form_present_in_phone_rows",
      "test_summary_never_prints_raw_phone"]),
    ("AC4: dedicated unit test per normalization rule",
     "tests/test_normalization.py",
     ["test_trim_whitespace",
      "test_fullwidth_to_halfwidth",
      "test_strip_country_code",
      "test_normalization_chain_and_null_boundaries",
      "test_mask_phone_boundaries"]),
    ("AC5: full run on 1000 enterprises + 5000 contacts under 2 minutes",
     "tests/test_reconcile_pg.py",
     ["test_benchmark_1000_ent_5000_contacts_under_2_minutes"]),
]


def main() -> None:
    ok_all = True
    for name, test_file, tests in GATES:
        nodeids = [f"{test_file}::{t}" for t in tests]
        r = subprocess.run([PY, "-m", "pytest", "-q", "--tb=short", *nodeids],
                           capture_output=True, text=True)
        lines = (r.stdout or "").strip().splitlines()
        summary = lines[-1] if lines else "(no output)"
        ok = r.returncode == 0
        ok_all = ok_all and ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name}\n       {summary}")
    print("=" * 60)
    print("ALL GATES:", "PASS" if ok_all else "FAIL")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
