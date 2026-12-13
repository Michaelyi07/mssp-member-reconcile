#!/usr/bin/env python3
"""reconcile_members.py — 会员主数据迁移核对脚本（S4-GO-029）。

比较源数据（迁移前导出的 CSV 目录）与新系统 PostgreSQL 中的 5 类数据：
企业、联系人、联系人与企业关系、标签、标签关系。

核对层次：
  1. 行数      按对象、按 site_id、按状态分组对比（软删除记录不计入有效数）
  2. 主键映射  每条源记录经迁移映射表（source_id → 新 UUID）找唯一目标；
               列出 missing（无映射行或目标记录不存在）、duplicate（同源多映射行）、
               many_to_one（多源同目标）
  3. 字段级    企业名称、统一社会信用代码、行业、会员等级、入驻状态、联系人姓名、
               手机号、职位、所属企业逐条比对；比较前双侧做标准化
               （去首尾空格、全角转半角、手机号去国家码）；差异按字段汇总
  4. 业务规则  同一统一社会信用代码不得对应多个未删除企业；
               联系人必须关联至少 1 家企业；软删除记录不计入有效数

输出：差异汇总表（Markdown，stdout + reconcile_summary.md）与
差异明细（reconcile_detail.csv，手机号一律掩码）。

退出码：0 = 零差异；1 = 存在差异；2 = 输入错误（DSN 缺失 / 源目录无效 /
CSV 解析失败 / 全部源文件缺失，fail-closed，绝不空跑误报干净）。

命令行：--source <源文件目录> [--site <site_id>] [--sample N] [--out-dir DIR]
数据库连接串只从环境变量 DATABASE_URL 读取（不进命令行、不落文件）。

口径说明（详见 docs/normalization_rules.md 与 README）：
- 主键映射核对覆盖三个主对象（enterprise/contact/tag）；两类关系表
  （contact_enterprise_links / tag_links）按「端点经映射后的存在性」核对，
  不要求映射表含关系行。
- 字段级与业务规则只对「映射唯一、目标存在且未软删除」的被核对记录执行；
  软删除目标记录不计有效数、不参与业务规则（边界：软删企业同码不触发
  duplicate_credit_code）。
- --site / --sample 收窄核对范围，退出码只反映该过滤范围内的差异。
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from normalize import mask_phone, normalize_field, normalize_phone  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

EXIT_OK = 0
EXIT_DISCREPANCIES = 1
EXIT_INPUT_ERROR = 2

AC_TERMS = {
    "missing": "missing",
    "duplicate": "duplicate",
    "many_to_one": "many-to-one",
    "field_mismatch": "field mismatch",
    "no_enterprise": "no associated enterprise",
    "duplicate_credit_code": "duplicate credit code",
    "count_mismatch": "row-count mismatch (extra detector)",
}

SOURCE_FILES = {
    "enterprise": "enterprises.csv",
    "contact": "contacts.csv",
    "tag": "tags.csv",
    "contact_enterprise_link": "contact_enterprise_links.csv",
    "tag_link": "tag_links.csv",
}
MAPPING_FILE = "migration_mapping.csv"

ENTERPRISE_FIELDS = ["name", "credit_code", "industry", "tier", "status"]
CONTACT_FIELDS = ["name", "phone", "title"]
TAG_FIELDS = ["name"]


class Report:
    """差异收集器：明细行 + 按类型计数。"""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, dtype: str, object_type: str, source_id: str = "",
            target_id: str = "", field: str = "", source_value: str = "",
            target_value: str = "", note: str = "") -> None:
        self.rows.append({
            "discrepancy_type": dtype,
            "object_type": object_type,
            "source_id": source_id,
            "target_id": target_id,
            "field": field,
            "source_value": source_value,
            "target_value": target_value,
            "note": note,
        })

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.rows:
            out[r["discrepancy_type"]] = out.get(r["discrepancy_type"], 0) + 1
        return out

    def total(self) -> int:
        return len(self.rows)


def read_csv_safe(path: Path) -> tuple[list[dict] | None, str | None]:
    """读 CSV；文件不存在返回 (None, reason)（调用方 SKIP）；解析失败抛 ValueError。"""
    if not path.exists():
        return None, f"file not found: {path.name}"
    try:
        with open(path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames is None:
                raise ValueError(f"empty header: {path.name}")
            rows = list(reader)
    except (OSError, UnicodeDecodeError, csv.Error, ValueError) as exc:
        raise ValueError(f"cannot parse {path.name}: {exc}") from exc
    return rows, None


def load_sources(src_dir: Path) -> dict[str, list[dict] | None]:
    """装载源侧 CSV；解析失败抛 ValueError（调用方转 exit 2）。"""
    sources: dict[str, list[dict] | None] = {}
    for obj, fname in SOURCE_FILES.items():
        rows, _ = read_csv_safe(src_dir / fname)
        sources[obj] = rows
    return sources


def load_mapping(src_dir: Path) -> list[dict] | None:
    rows, _ = read_csv_safe(src_dir / MAPPING_FILE)
    return rows


def load_db(dsn: str) -> dict:
    import psycopg2

    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            data: dict = {}
            cur.execute("SELECT id, site_id, name, credit_code, industry, tier,"
                        " status, deleted_at FROM enterprises")
            data["enterprise"] = {
                str(r[0]): {"site_id": str(r[1]), "name": r[2], "credit_code": r[3],
                            "industry": r[4], "tier": r[5], "status": r[6],
                            "deleted": r[7] is not None}
                for r in cur.fetchall()
            }
            cur.execute("SELECT id, site_id, name, phone, title, deleted_at FROM contacts")
            data["contact"] = {
                str(r[0]): {"site_id": str(r[1]), "name": r[2], "phone": r[3],
                            "title": r[4], "deleted": r[5] is not None}
                for r in cur.fetchall()
            }
            cur.execute("SELECT id, site_id, name, deleted_at FROM tags")
            data["tag"] = {
                str(r[0]): {"site_id": str(r[1]), "name": r[2], "deleted": r[3] is not None}
                for r in cur.fetchall()
            }
            cur.execute("SELECT contact_id, enterprise_id FROM contact_enterprise_links"
                        " WHERE deleted_at IS NULL")
            data["contact_enterprise_link"] = {(str(a), str(b)) for a, b in cur.fetchall()}
            cur.execute("SELECT tag_id, target_type, target_id FROM tag_links"
                        " WHERE deleted_at IS NULL")
            data["tag_link"] = {(str(a), str(b), str(c)) for a, b, c in cur.fetchall()}
            return data
    finally:
        conn.close()


def pick_sample(rows: list[dict], sample: int | None) -> list[dict]:
    """--sample N：每类对象取排序后前 N 条源记录参与核对。"""
    if sample is None:
        return rows
    return sorted(rows, key=lambda r: r.get("source_id", ""))[:sample]


def compare_counts(sources: dict, db: dict, report: Report,
                   site: str | None, sampled: dict,
                   sample: int | None = None) -> None:
    """层次 1：按对象、site_id、状态（企业）分组对比；软删行不计有效数。

    --sample 抽样时跳过计数层：抽样不改变库内总量，行数对比在抽样口径下
    不成立（抽样的核对价值在逐条映射与字段级，计数层只在全量/--site 口径有效）。
    """
    if sample is not None:
        return
    groups = {
        "enterprise": (sampled["enterprise"], db["enterprise"], "status"),
        "contact": (sampled["contact"], db["contact"], None),
        "tag": (sampled["tag"], db["tag"], None),
    }
    for obj, (src_rows, db_rows, status_dim) in groups.items():
        src_live = [r for r in src_rows if r.get("source_id")]
        if site:
            src_live = [r for r in src_live if r.get("site_id") == site]
        db_live = {k: v for k, v in db_rows.items()
                   if not v["deleted"] and (site is None or v["site_id"] == site)}
        if len(src_live) != len(db_live):
            report.add("count_mismatch", obj, field="object_total",
                       source_value=str(len(src_live)),
                       target_value=str(len(db_live)),
                       note="live row count differs (soft-deleted rows excluded)")
        # per site_id
        src_sites: dict[str, int] = {}
        for r in src_live:
            src_sites[r.get("site_id", "")] = src_sites.get(r.get("site_id", ""), 0) + 1
        db_sites: dict[str, int] = {}
        for v in db_live.values():
            db_sites[v["site_id"]] = db_sites.get(v["site_id"], 0) + 1
        for key in sorted(set(src_sites) | set(db_sites)):
            if src_sites.get(key, 0) != db_sites.get(key, 0):
                report.add("count_mismatch", obj, field=f"site_id={key}",
                           source_value=str(src_sites.get(key, 0)),
                           target_value=str(db_sites.get(key, 0)))
        # per status（仅企业）
        if status_dim:
            src_status: dict[str, int] = {}
            for r in src_live:
                src_status[r.get(status_dim, "")] = src_status.get(r.get(status_dim, ""), 0) + 1
            db_status: dict[str, int] = {}
            for v in db_live.values():
                db_status[v[status_dim]] = db_status.get(v[status_dim], 0) + 1
            for key in sorted(set(src_status) | set(db_status)):
                if src_status.get(key, 0) != db_status.get(key, 0):
                    report.add("count_mismatch", obj, field=f"status={key}",
                               source_value=str(src_status.get(key, 0)),
                               target_value=str(db_status.get(key, 0)))
    # 两类关系表的行数（DB 侧按端点有效集过滤，与源侧 site 过滤对齐）
    live_contacts = {k for k, v in db["contact"].items()
                     if not v["deleted"] and (site is None or v["site_id"] == site)}
    live_tags = {k for k, v in db["tag"].items()
                 if not v["deleted"] and (site is None or v["site_id"] == site)}
    live_ents = {k for k, v in db["enterprise"].items()
                 if not v["deleted"] and (site is None or v["site_id"] == site)}
    db_cel = {pair for pair in db["contact_enterprise_link"] if pair[0] in live_contacts}
    db_tl = {t for t in db["tag_link"] if t[0] in live_tags and t[2] in live_ents}
    for obj, src_key, db_set in (
        ("contact_enterprise_link", "contact_enterprise_link", db_cel),
        ("tag_link", "tag_link", db_tl),
    ):
        src_rows = sampled[src_key] or []
        if len(src_rows) != len(db_set):
            report.add("count_mismatch", obj, field="object_total",
                       source_value=str(len(src_rows)),
                       target_value=str(len(db_set)))


def check_mapping(sources: dict, mapping: list[dict] | None, db: dict,
                  report: Report, sampled: dict) -> dict:
    """层次 2：映射唯一性 + 目标存在性。返回可做字段比对的 (obj, source_id)→target。"""
    eligible: dict[tuple[str, str], str] = {}
    if mapping is None:
        for obj in ("enterprise", "contact", "tag"):
            for r in sampled[obj]:
                report.add("missing", obj, source_id=r["source_id"],
                           note="mapping table (migration_mapping.csv) not found")
        return eligible

    by_source: dict[tuple[str, str], list[str]] = {}
    for m in mapping:
        key = (m.get("object_type", ""), m.get("source_id", ""))
        by_source.setdefault(key, []).append(m.get("target_id", ""))

    skipped_dup: set[tuple[str, str]] = set()
    targets_hit: dict[tuple[str, str], list[str]] = {}
    for obj in ("enterprise", "contact", "tag"):
        db_rows = db[obj]
        for r in sampled[obj]:
            sid = r.get("source_id", "")
            targets = by_source.get((obj, sid), [])
            if not targets:
                report.add("missing", obj, source_id=sid,
                           note="no mapping row for this source_id")
                continue
            if len(targets) > 1:
                skipped_dup.add((obj, sid))
                report.add("duplicate", obj, source_id=sid,
                           source_value=",".join(sorted(targets)),
                           note="multiple mapping rows for one source_id")
                continue
            target = targets[0]
            if target not in db_rows:
                report.add("missing", obj, source_id=sid, target_id=target,
                           note="mapped target record not found in DB")
                continue
            eligible[(obj, sid)] = target
            targets_hit.setdefault((obj, target), []).append(sid)

    # many_to_one：多个被核对源记录映射到同一目标 → 各源记录退出字段级比对
    for (obj, target), sids in sorted(targets_hit.items()):
        if len(sids) > 1:
            report.add("many_to_one", obj, target_id=target,
                       source_value=",".join(sorted(sids)),
                       note="multiple source_ids map to one target record")
            for sid in sids:
                eligible.pop((obj, sid), None)
    return eligible


def _masked_pair(obj: str, field: str, src_v: str, db_v: str) -> tuple[str, str]:
    if obj == "contact" and field == "phone":
        return mask_phone(src_v), mask_phone(db_v)
    return src_v, db_v


def compare_fields(sources: dict, db: dict, report: Report,
                   eligible: dict, site: str | None) -> set[str]:
    """层次 3：字段级逐条比对（双侧标准化）。返回被核对的联系人目标集。"""
    ent_src = {r["source_id"]: r for r in (sources["enterprise"] or [])}
    con_src = {r["source_id"]: r for r in (sources["contact"] or [])}
    tag_src = {r["source_id"]: r for r in (sources["tag"] or [])}
    ce_by_contact: dict[str, list[str]] = {}
    for l in sources["contact_enterprise_link"] or []:
        ce_by_contact.setdefault(l["contact_source_id"], []).append(l["enterprise_source_id"])

    checked_contacts: set[str] = set()
    for (obj, sid), target in sorted(eligible.items()):
        db_row = db[obj][target]
        if db_row["deleted"]:
            continue  # 软删除目标不计有效数，不参与字段比对与业务规则
        if site and db_row["site_id"] != site:
            continue
        if obj == "enterprise":
            src = ent_src[sid]
            for f in ENTERPRISE_FIELDS:
                sv, dv = normalize_field(src.get(f)), normalize_field(db_row.get(f))
                if sv != dv:
                    report.add("field_mismatch", obj, source_id=sid, target_id=target,
                               field=f, source_value=sv, target_value=dv)
        elif obj == "contact":
            checked_contacts.add(target)
            src = con_src[sid]
            for f in CONTACT_FIELDS:
                if f == "phone":
                    sv, dv = normalize_phone(src.get(f)), normalize_phone(db_row.get(f))
                else:
                    sv, dv = normalize_field(src.get(f)), normalize_field(db_row.get(f))
                if sv != dv:
                    out_s, out_d = _masked_pair(obj, f, sv, dv)
                    report.add("field_mismatch", obj, source_id=sid, target_id=target,
                               field=f, source_value=out_s, target_value=out_d)
            # 所属企业：源侧 link 经映射后的目标集合 vs DB link 集合
            src_link_ent_ids = ce_by_contact.get(sid, [])
            src_ents = sorted({eligible[("enterprise", e)]
                               for e in src_link_ent_ids
                               if ("enterprise", e) in eligible})
            db_ents = sorted({e for (c, e) in db["contact_enterprise_link"] if c == target})
            if not db_ents:
                # 联系人无任何企业关联由层次 4 业务规则统一报告（no_enterprise），此处跳过
                pass
            elif not src_link_ent_ids and db_ents:
                # 源侧无 link 而库侧有：所属企业不一致（防单向盲区假 0 退出）
                report.add("field_mismatch", "contact", source_id=sid, target_id=target,
                           field="enterprise",
                           source_value="",
                           target_value=",".join(db_ents))
            elif src_link_ent_ids and not src_ents:
                # 源侧 link 的端点企业本身不可核对（missing/duplicate）→ 跳过，避免连带误报
                pass
            elif src_ents != db_ents:
                report.add("field_mismatch", "contact", source_id=sid, target_id=target,
                           field="enterprise",
                           source_value=",".join(src_ents),
                           target_value=",".join(db_ents))
        elif obj == "tag":
            src = tag_src[sid]
            sv, dv = normalize_field(src.get("name")), normalize_field(db_row.get("name"))
            if sv != dv:
                report.add("field_mismatch", obj, source_id=sid, target_id=target,
                           field="name", source_value=sv, target_value=dv)
    return checked_contacts


def _src_site(sampled: dict, id_field: str, sid: str) -> str | None:
    """查端点源记录的 site_id（找不到返回 None，视为不在过滤范围）。"""
    table = "contact" if id_field == "contact_source_id" else (
        "enterprise" if id_field == "enterprise_source_id" else "tag")
    for r in sampled[table]:
        if r.get("source_id") == sid:
            return r.get("site_id")
    return None


def check_link_existence(sources: dict, db: dict, report: Report,
                         eligible: dict, site: str | None, sampled: dict) -> None:
    """层次 3（关系）：源侧关系经端点映射后必须在 DB 中存在。"""
    ce_src = sampled["contact_enterprise_link"] or []
    for l in ce_src:
        if site and not _link_in_site(l, site, sampled, "contact"):
            continue
        c_t = eligible.get(("contact", l["contact_source_id"]))
        e_t = eligible.get(("enterprise", l["enterprise_source_id"]))
        if not c_t or not e_t:
            continue  # 端点本身已有 missing/duplicate 记录
        if (c_t, e_t) not in db["contact_enterprise_link"]:
            report.add("missing", "contact_enterprise_link", source_id=l["source_id"],
                       note="link absent in DB after endpoint mapping")
    tl_src = sampled["tag_link"] or []
    for l in tl_src:
        t_t = eligible.get(("tag", l["tag_source_id"]))
        tgt_t = eligible.get(("enterprise", l["target_source_id"]))
        if not t_t or not tgt_t:
            continue
        if (t_t, l.get("target_type", ""), tgt_t) not in db["tag_link"]:
            report.add("missing", "tag_link", source_id=l["source_id"],
                       note="tag link absent in DB after endpoint mapping")


def _link_in_site(link: dict, site: str, sampled: dict, endpoint: str) -> bool:
    table = {"contact": "contact", "enterprise": "enterprise"}[endpoint]
    src = {r["source_id"]: r for r in (sampled[table] or [])}
    row = src.get(link[f"{endpoint}_source_id"])
    return bool(row) and row.get("site_id") == site


def check_business_rules(db: dict, report: Report,
                         eligible: dict, checked_contacts: set[str]) -> None:
    """层次 4：业务规则（在被核对目标范围内；软删除行不参与）。"""
    code_groups: dict[str, list[str]] = {}
    contact_targets: set[str] = set()
    for (obj, sid), target in eligible.items():
        if obj == "enterprise":
            row = db["enterprise"].get(target)
            if not row or row["deleted"]:
                continue
            code = normalize_field(row.get("credit_code"))
            if code:
                code_groups.setdefault(code, []).append(target)
        elif obj == "contact":
            contact_targets.add(target)
    for code, targets in sorted(code_groups.items()):
        if len(targets) > 1:
            report.add("duplicate_credit_code", "enterprise",
                       target_id=",".join(sorted(targets)), field="credit_code",
                       target_value=code,
                       note="one live credit_code on multiple enterprises")
    for target in sorted(contact_targets):
        if not any(c == target for (c, _e) in db["contact_enterprise_link"]):
            report.add("no_enterprise", "contact", target_id=target,
                       note="live contact has no associated enterprise")


def write_outputs(out_dir: Path, report: Report, args, skipped: list[str]) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = report.counts()
    lines = [
        "# Reconciliation Summary",
        "",
        f"Run (UTC): {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())}",
        f"Source dir: {args.source}",
        f"Site filter: {args.site or '(all)'} | Sample limit: {args.sample or '(none)'}",
        f"Total discrepancies: {report.total()}",
        "",
        "Type codes below map to the acceptance-criteria terms:",
        "",
        "| Discrepancy type | Acceptance-criteria term | Count |",
        "|---|---|---|",
    ]
    for dtype in ["missing", "duplicate", "many_to_one", "field_mismatch",
                  "no_enterprise", "duplicate_credit_code", "count_mismatch"]:
        lines.append(f"| {dtype} | {AC_TERMS[dtype]} | {counts.get(dtype, 0)} |")
    # 字段级按字段汇总
    by_field: dict[str, int] = {}
    for r in report.rows:
        if r["discrepancy_type"] == "field_mismatch":
            by_field[r["field"]] = by_field.get(r["field"], 0) + 1
    if by_field:
        lines += ["", "field_mismatch by field:", ""]
        lines += [f"- {f}: {n}" for f, n in sorted(by_field.items())]
    if skipped:
        lines += ["", "Skipped source files:", ""] + [f"- {s}" for s in skipped]
    summary = out_dir / "reconcile_summary.md"
    summary.write_text("\n".join(lines) + "\n", encoding="utf-8")

    detail = out_dir / "reconcile_detail.csv"
    with open(detail, "w", newline="", encoding="utf-8") as f:
        cols = ["discrepancy_type", "object_type", "source_id", "target_id",
                "field", "source_value", "target_value", "note"]
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(report.rows)
    return summary, detail


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="member master data migration reconciliation")
    ap.add_argument("--source", required=True, help="directory of pre-migration CSV export")
    ap.add_argument("--site", default=None, help="restrict comparison to one site_id")
    ap.add_argument("--sample", type=int, default=None,
                    help="only compare the first N source records per object")
    ap.add_argument("--out-dir", default=".", help="output directory for summary/CSV")
    args = ap.parse_args(argv[1:])

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("error: DATABASE_URL is not set (config and secrets come from env only)",
              file=sys.stderr)
        return EXIT_INPUT_ERROR
    src_dir = Path(args.source)
    if not src_dir.is_dir():
        print(f"error: source dir not found: {src_dir}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    started = time.perf_counter()
    report = Report()
    skipped: list[str] = []
    try:
        sources = load_sources(src_dir)
        mapping = load_mapping(src_dir)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    present = [k for k, v in sources.items() if v is not None]
    if not present and mapping is None:
        print("error: no source CSV files found in directory (fail-closed)",
              file=sys.stderr)
        return EXIT_INPUT_ERROR
    for obj, fname in SOURCE_FILES.items():
        if sources[obj] is None:
            skipped.append(f"{fname} ({obj}): not found — SKIP with reason, not counted as data error")

    sampled = {
        obj: pick_sample(sources[obj], args.sample) if sources[obj] is not None else []
        for obj in sources
    }
    if args.site:
        # --site 收窄核对范围：主对象按源 site_id 过滤；关系行按端点 site 过滤
        for obj in ("enterprise", "contact", "tag"):
            sampled[obj] = [r for r in sampled[obj]
                            if r.get("site_id") == args.site]
        site_ids = {args.site}
        for lkey, end_key in (("contact_enterprise_link", "contact_source_id"),):
            sampled[lkey] = [l for l in sampled[lkey]
                             if _src_site(sampled, end_key,
                                          l.get(end_key, "")) == args.site]
        sampled["tag_link"] = [l for l in sampled["tag_link"]
                               if _src_site(sampled, "tag_source_id",
                                            l.get("tag_source_id", "")) == args.site]

    try:
        db = load_db(dsn)
    except Exception as exc:
        print(f"error: cannot connect to PostgreSQL: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    compare_counts(sources, db, report, args.site, sampled, args.sample)
    eligible = check_mapping(sources, mapping, db, report, sampled)
    checked_contacts = compare_fields(sources, db, report, eligible, args.site)
    check_link_existence(sources, db, report, eligible, args.site, sampled)
    check_business_rules(db, report, eligible, checked_contacts)

    summary, detail = write_outputs(Path(args.out_dir), report, args, skipped)
    elapsed = time.perf_counter() - started

    print(f"reconcile: {report.total()} discrepancy(ies) in {elapsed:.2f}s")
    counts = report.counts()
    for dtype in ["missing", "duplicate", "many_to_one", "field_mismatch",
                  "no_enterprise", "duplicate_credit_code", "count_mismatch"]:
        print(f"  {dtype}: {counts.get(dtype, 0)}")
    print(f"summary: {summary}")
    print(f"detail : {detail}")
    return EXIT_OK if report.total() == 0 else EXIT_DISCREPANCIES


if __name__ == "__main__":
    sys.exit(main(sys.argv))
