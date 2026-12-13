#!/usr/bin/env python3
"""make_fixture.py — 生成虚构核对测试集（源侧 CSV + 新系统 PostgreSQL seed）。

模式：
  --mode dirty  小型数据集（13 企业/21 联系人/4 标签）+ 6 类已知差异种子
  --mode clean  与 dirty 同规模，零差异（全一致）
  --mode bench  1000 企业 + 5000 联系人 + 50 标签 + 关系，零差异（性能基准）

输出：
  <out>/source/*.csv            源侧 CSV（迁移前导出口径）+ migration_mapping.csv
  <out>/seed_notes.json         种子说明（每类差异如何注入，供测试与 README 引用）

数据库（DATABASE_URL 环境变量给定时 seed；DSN 只从环境变量读取，不进命令行、不写入任何文件）：
  建表（业务表统一含 id(UUID)/org_id/site_id/created_at/created_by/updated_at/deleted_at）
  并 seed 新系统数据；差异种子在 dirty 模式按 seed_notes.json 注入。

所有数据均为虚构（号码段 138000xxxxx 为示例号段，非真实号码）。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import uuid
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# 站点/组织 UUID 有意避免出现 11 位以上连续数字（AC3 的 11 连号扫描是
# 全文件级断言，UUID 里的长连号会造成假阳性）；只使用合法 hex 字符
SITE_A = "a1111111-1111-4111-8111-1111111111a1"
SITE_B = "b2222222-2222-4222-8222-2222222222b2"
SITE_C = "c5555555-5555-4555-8555-5555555555c5"  # 完全干净站点（无差异种子）
ORG_ID = "33333333-3333-4333-8333-33333333d333"
CREATED_BY = "44444444-4444-4444-8444-4444444444e4"
TS = "2026-12-01T00:00:00+00:00"


def site_of(i: int) -> str:
    """站点分配：i%8==0 → SITE_C（干净站点），其余交替 A/B。"""
    if i % 8 == 0:
        return SITE_C
    return SITE_A if i % 2 else SITE_B

# 6 类差异种子（dirty）
SEED_MISSING = "E0003"        # mapping 有行，DB 无目标记录
SEED_DUPLICATE = "E0004"      # 同一 source_id 在映射表出现 2 行
SEED_M2O = ("C0005", "C0006")  # 两个 source_id 映射到同一 target
SEED_FIELD = {"E001": ["name"], "E002": ["industry", "tier"]}
SEED_NO_LINK = "C0010"        # DB 无 contact_enterprise_links 行
SEED_CODE = "91330100TESTCODE00X"


def fake_uuid(tag: str) -> str:
    """确定性 UUID（同 tag 同值，可复现）。"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"fixture://{tag}"))


def gen_base(n_ent: int, n_contact: int, n_tag: int, links_per_contact: int = 1):
    """生成一致的基准数据（源侧与目标侧结构相同）。"""
    enterprises, contacts, tags = [], [], []
    for i in range(1, n_ent + 1):
        sid = f"E{i:04d}"
        enterprises.append({
            "source_id": sid,
            "name": f"Member Enterprise {i:04d}",
            "credit_code": f"91330100MA{i:06d}",
            "industry": ["software", "manufacturing", "retail"][i % 3],
            "tier": ["basic", "silver", "gold"][i % 3],
            "status": "active",
            "site_id": site_of(i),
        })
    for i in range(1, n_contact + 1):
        sid = f"C{i:04d}"
        contacts.append({
            "source_id": sid,
            "name": f"Contact {i:04d}",
            "phone": f"138000{i:05d}",  # 138000 + 5 位 = 11 位标准手机号（示例号段）
            "title": ["manager", "engineer", "director"][i % 3],
            "site_id": site_of(i),
        })
    for i in range(1, n_tag + 1):
        sid = f"T{i:03d}"
        tags.append({
            "source_id": sid,
            "name": f"tag-{i:03d}",
            "site_id": site_of(i),
        })
    ce_links = [
        {"source_id": f"L{i:05d}", "contact_source_id": f"C{i:04d}",
         "enterprise_source_id": f"E{(i % n_ent) + 1:04d}"}
        for i in range(1, n_contact + 1)
    ]
    tag_links = [
        {"source_id": f"TL{i:05d}", "tag_source_id": f"T{(i % n_tag) + 1:03d}",
         "target_type": "enterprise", "target_source_id": f"E{(i % n_ent) + 1:04d}"}
        for i in range(1, n_ent + 1)
    ]
    # 联系人企业 link 密度：links_per_contact>1 时追加第二 link
    for c in range(1, n_contact + 1):
        for k in range(1, links_per_contact):
            ce_links.append({
                "source_id": f"L{c:04d}x{k}",
                "contact_source_id": f"C{c:04d}",
                "enterprise_source_id": f"E{((c + k) % n_ent) + 1:04d}",
            })
    return enterprises, contacts, tags, ce_links, tag_links


def build_mapping(ent, con, tag):
    rows = []
    for e in ent:
        rows.append({"object_type": "enterprise", "source_id": e["source_id"],
                     "target_id": fake_uuid("ent/" + e["source_id"])})
    for c in con:
        rows.append({"object_type": "contact", "source_id": c["source_id"],
                     "target_id": fake_uuid("con/" + c["source_id"])})
    for t in tag:
        rows.append({"object_type": "tag", "source_id": t["source_id"],
                     "target_id": fake_uuid("tag/" + t["source_id"])})
    return rows


def apply_dirty(ent, con, ce_links, mapping, notes):
    """注入 6 类已知差异种子，返回调整后的（源侧不变，seed/mapping 变化）。"""
    m_by_key = {(r["object_type"], r["source_id"]): r for r in mapping}

    # 1. missing：E003 mapping 有行，DB 不 seed 该行
    notes["missing"] = (
        f"{SEED_MISSING}: mapping row present, no target record seeded in DB"
    )

    # 2. duplicate：E004 映射表两行（第二行指向不存在于 DB 的 UUID）
    dup_row = m_by_key[("enterprise", SEED_DUPLICATE)]
    extra = {"object_type": "enterprise", "source_id": SEED_DUPLICATE,
             "target_id": fake_uuid("dup/" + SEED_DUPLICATE)}
    mapping = [r for r in mapping if r is not dup_row] + [dup_row, extra]
    notes["duplicate"] = (
        f"{SEED_DUPLICATE}: two mapping rows for the same source_id"
        " (second target not seeded in DB); detection reports duplicate and skips"
        " the per-record missing check for this source_id"
    )

    # 3. many_to_one：C006 映射到 C005 的目标；DB 不 seed C006
    c5 = m_by_key[("contact", SEED_M2O[0])]
    mapping = [r for r in mapping
               if r.get("source_id") != SEED_M2O[1]] + [
        {"object_type": "contact", "source_id": SEED_M2O[1], "target_id": c5["target_id"]}
    ]
    notes["many_to_one"] = (
        f"{SEED_M2O[0]} and {SEED_M2O[1]} map to the same target UUID;"
        f" no separate DB record for {SEED_M2O[1]}"
    )

    # 4. field_mismatch：DB 值与源值不同（标准化后仍不同）
    notes["field_mismatch"] = {
        "E0001": {"name": {"source": "Acme Holdings Co.", "db": "Acme Holdings Ltd"}},
        "E0002": {"industry": {"source": "software", "db": "IT"},
                 "tier": {"source": "silver", "db": "gold"}},
        "C0007": {"phone": {"source": "13800000007", "db": "13900000007"}},
    }

    # 5. no_enterprise：C010 在 DB 无 link 行
    notes["no_enterprise"] = f"{SEED_NO_LINK}: no contact_enterprise_links row in DB"

    # 6. duplicate_credit_code：E011/E012 同码（未删除）；E013 同码但软删除（边界：不触发）
    for i in (11, 12, 13):
        for e in ent:
            if e["source_id"] == f"E{i:04d}":
                e["credit_code"] = SEED_CODE
    notes["duplicate_credit_code"] = (
        "E011/E012 share one credit_code (both live); E013 shares it too but is"
        " soft-deleted in DB and must NOT trigger the rule"
    )
    return mapping


def write_source_csvs(out: Path, ent, con, tags, ce_links, tag_links, mapping):
    src = out / "source"
    src.mkdir(parents=True, exist_ok=True)
    _csv(src / "enterprises.csv", ent,
         ["source_id", "name", "credit_code", "industry", "tier", "status", "site_id"])
    _csv(src / "contacts.csv", con,
         ["source_id", "name", "phone", "title", "site_id"])
    _csv(src / "tags.csv", tags, ["source_id", "name", "site_id"])
    _csv(src / "contact_enterprise_links.csv", ce_links,
         ["source_id", "contact_source_id", "enterprise_source_id"])
    _csv(src / "tag_links.csv", tag_links,
         ["source_id", "tag_source_id", "target_type", "target_source_id"])
    _csv(src / "migration_mapping.csv", mapping,
         ["object_type", "source_id", "target_id"])
    return src


def _csv(path: Path, rows: list[dict], cols: list[str]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


DDL = """
CREATE TABLE IF NOT EXISTS enterprises (
    id UUID PRIMARY KEY, org_id UUID NOT NULL, site_id UUID NOT NULL,
    name TEXT NOT NULL, credit_code TEXT, industry TEXT, tier TEXT, status TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), created_by UUID,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), deleted_at TIMESTAMPTZ);
CREATE TABLE IF NOT EXISTS contacts (
    id UUID PRIMARY KEY, org_id UUID NOT NULL, site_id UUID NOT NULL,
    name TEXT NOT NULL, phone TEXT, title TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), created_by UUID,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), deleted_at TIMESTAMPTZ);
CREATE TABLE IF NOT EXISTS contact_enterprise_links (
    id UUID PRIMARY KEY, org_id UUID, site_id UUID,
    contact_id UUID NOT NULL, enterprise_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), created_by UUID,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), deleted_at TIMESTAMPTZ);
CREATE TABLE IF NOT EXISTS tags (
    id UUID PRIMARY KEY, org_id UUID NOT NULL, site_id UUID NOT NULL,
    name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), created_by UUID,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), deleted_at TIMESTAMPTZ);
CREATE TABLE IF NOT EXISTS tag_links (
    id UUID PRIMARY KEY, org_id UUID, site_id UUID,
    tag_id UUID NOT NULL, target_type TEXT NOT NULL, target_id UUID NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), created_by UUID,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), deleted_at TIMESTAMPTZ);
"""


def seed_db(dsn: str, ent, con, tags, ce_links, tag_links, mapping, dirty: bool,
            field_overrides: dict, soft_delete_ids: set[str],
            skip_db: set[str], skip_links: set[str]):
    import psycopg2

    conn = psycopg2.connect(dsn)
    cur = conn.cursor()
    cur.execute(DDL)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS migration_seed_control (
            fixture_mode TEXT PRIMARY KEY, seeded_at TIMESTAMPTZ DEFAULT now());
    """)
    cur.execute("TRUNCATE enterprises, contacts, contact_enterprise_links,"
                " tags, tag_links, migration_seed_control")

    from datetime import datetime, timezone

    for e in ent:
        if e["source_id"] in skip_db:
            continue  # missing 种子：DB 无目标记录
        name = e["name"]
        industry, tier = e["industry"], e["tier"]
        ov = field_overrides.get(e["source_id"], {}) if dirty else {}
        if "name" in ov:
            name = ov["name"]["db"]
        if "industry" in ov:
            industry = ov["industry"]["db"]
        if "tier" in ov:
            tier = ov["tier"]["db"]
        deleted_at = (datetime(2026, 12, 2, tzinfo=timezone.utc)
                      if e["source_id"] in soft_delete_ids else None)
        cur.execute(
            "INSERT INTO enterprises (id, org_id, site_id, name, credit_code,"
            " industry, tier, status, created_by, updated_at, deleted_at)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s, now(), %s)",
            (fake_uuid("ent/" + e["source_id"]), ORG_ID, e["site_id"], name,
             e["credit_code"], industry, tier, e["status"], CREATED_BY, deleted_at),
        )

    contact_skip = {SEED_M2O[1]} if dirty else set()
    for c in con:
        if c["source_id"] in contact_skip:
            continue
        phone = c["phone"]
        ov = field_overrides.get(c["source_id"], {}) if dirty else {}
        if "phone" in ov:
            phone = ov["phone"]["db"]
        cur.execute(
            "INSERT INTO contacts (id, org_id, site_id, name, phone, title,"
            " created_by, updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s, now())",
            (fake_uuid("con/" + c["source_id"]), ORG_ID, c["site_id"], c["name"],
             phone, c["title"], CREATED_BY),
        )

    for t in tags:
        cur.execute(
            "INSERT INTO tags (id, org_id, site_id, name, created_by, updated_at)"
            " VALUES (%s,%s,%s,%s,%s, now())",
            (fake_uuid("tag/" + t["source_id"]), ORG_ID, t["site_id"], t["name"],
             CREATED_BY),
        )

    for l in ce_links:
        if dirty and l["contact_source_id"] == SEED_NO_LINK:
            continue  # no_enterprise 种子
        cur.execute(
            "INSERT INTO contact_enterprise_links (id, org_id, contact_id,"
            " enterprise_id, created_by, updated_at) VALUES (%s,%s,%s,%s,%s, now())",
            (fake_uuid("cel/" + l["source_id"]), ORG_ID,
             fake_uuid("con/" + l["contact_source_id"]),
             fake_uuid("ent/" + l["enterprise_source_id"]), CREATED_BY),
        )

    for l in tag_links:
        cur.execute(
            "INSERT INTO tag_links (id, org_id, tag_id, target_type, target_id,"
            " created_by, updated_at) VALUES (%s,%s,%s,%s,%s,%s, now())",
            (fake_uuid("tl/" + l["source_id"]), ORG_ID,
             fake_uuid("tag/" + l["tag_source_id"]), l["target_type"],
             fake_uuid("ent/" + l["target_source_id"]), CREATED_BY),
        )

    cur.execute("INSERT INTO migration_seed_control (fixture_mode) VALUES (%s)",
                ("dirty" if dirty else "clean",))
    conn.commit()
    cur.close()
    conn.close()


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="build fictional reconciliation fixture")
    ap.add_argument("--mode", choices=["dirty", "clean", "bench"], required=True)
    ap.add_argument("--out", required=True, help="output directory for source CSVs")
    # DSN reads from the DATABASE_URL environment variable only (env-only convention)
    args = ap.parse_args(argv[1:])

    if args.mode == "bench":
        ent, con, tags, ce_links, tag_links = gen_base(1000, 5000, 50)
        notes = {"mode": "bench", "enterprises": 1000, "contacts": 5000,
                 "discrepancies": "none (fully consistent)"}
        mapping = build_mapping(ent, con, tags)
        dirty = False
        field_overrides, soft_delete_ids, skip_db = {}, set(), set()
    else:
        ent, con, tags, ce_links, tag_links = gen_base(13, 21, 4)
        mapping = build_mapping(ent, con, tags)
        notes = {"mode": args.mode}
        dirty = args.mode == "dirty"
        field_overrides, soft_delete_ids, skip_db = {}, set(), set()
        if dirty:
            notes["discrepancies"] = {}
            mapping = apply_dirty(ent, con, ce_links, mapping, notes["discrepancies"])
            field_overrides = notes["discrepancies"]["field_mismatch"]
            soft_delete_ids = {"E0013"}
            skip_db = {SEED_MISSING}
        else:
            notes["discrepancies"] = "none (fully consistent)"

    src = write_source_csvs(Path(args.out), ent, con, tags, ce_links, tag_links, mapping)
    notes["source_dir"] = str(src)
    notes["counts"] = {"enterprises": len(ent), "contacts": len(con), "tags": len(tags),
                       "ce_links": len(ce_links), "tag_links": len(tag_links)}
    Path(args.out, "seed_notes.json").write_text(
        json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"fixture '{args.mode}' written to {args.out}"
          f" ({notes['counts']})")

    dsn = os.environ.get("DATABASE_URL")
    if dsn:
        seed_db(dsn, ent, con, tags, ce_links, tag_links, mapping, dirty,
                field_overrides, soft_delete_ids, skip_db, set())
        print(f"DB seeded (mode={args.mode})")
    else:
        print("DATABASE_URL not set: source CSVs written, DB not seeded")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
