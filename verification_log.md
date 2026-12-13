# Verification Log — Member Master Data Migration Reconciliation

所有记录为真实运行的命令与原始控制台输出（复制粘贴），环境与版本见各文件头部。

## 1. pytest 套件（全部 AC）

- 文件：`evidence/pytest_run.txt`
- 命令：`python -m pytest -v`（仓库根目录）
- 结果摘要：`19 passed`
- 环境：Python 3.13.14（独立 venv）/ pytest 9.2.0 / psycopg2-binary 2.9.13 / PostgreSQL 16.9 @127.0.0.1:5433 / Windows Server
- 逐条 AC 门禁：`python verify_gates.py` → ALL GATES: PASS（AC1-AC5 子集摘要行见输出）

## 2. 六类差异检出（AC1）+ 退出码（AC2）

- 文件：`evidence/reconcile_dirty_run.txt`（原始输出）、`evidence/summary_sample.md`（差异汇总样例）、`evidence/detail_sample.csv`（掩码明细样例）
- 流程：`make_fixture.py --mode dirty`（seed 6 类差异到真实 PostgreSQL 16 虚构库）→ `reconcile_members.py --source fixtures/dirty/source`
- 结果：6 类 issue code 各 ≥1，`exit=1`；clean fixture 同流程 `0 discrepancy(ies)`、`exit=0`（由 tests/test_reconcile_pg.py 真实子进程断言）

## 3. 手机号掩码（AC3）

- `tests/test_phone_mask.py` 对 dirty 全量核对输出的 reconcile_detail.csv 做全文 11 位连号正则扫描：零命中；`field=phone` 行全部形如 `138****8000`；汇总表无任何手机号值

## 4. 性能基准（AC5）

- 文件：`evidence/reconcile_bench.log`
- 口径：计时自 CSV 读取起、至明细 CSV 写出止（fixture 生成时间不计入；test_benchmark 由模块级 fixture 预生成 1000 企业 + 5000 联系人 + 50 标签 + 关系后单独计时）
- 结果：`reconcile: 0 discrepancy(ies) in 9.41s`（脚本内计时器），远低于 120s 闸
