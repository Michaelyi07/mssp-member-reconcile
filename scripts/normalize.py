#!/usr/bin/env python3
"""normalize.py — 字段标准化规则与手机号掩码（reconcile_members 的共享工具）。

三条标准化规则（迁移核对前应用于源值与库值两侧）：

1. trim_whitespace      去首尾空白（含全角空格）
2. normalize_fullwidth  全角转半角（Unicode NFKC）
3. strip_country_code   去手机号国家码（+86 / 0086，中国业务语境；其它形式原样保留）

口径说明：
- 标准化仅用于比对与输出；原始值不进入差异明细 CSV。
- 掩码规则：标准化后为 11 位纯数字的手机号保留前 3 位与后 4 位（138****1234）；
  短于 11 位或含非数字字符的值整体掩码（每个字符替换为 *，不保留任何数字）；
  空值保持为空。掩码后的值不含 11 位连续数字。
"""
from __future__ import annotations

import re
import unicodedata

_PHONE_ALL_DIGITS_RE = re.compile(r"\d+")
CN_COUNTRY_CODE_RE = re.compile(r"^(?:\+|00)86[\s\-]?")
FULLWIDTH_SPACE = "\u3000"


def trim_whitespace(value: str | None) -> str:
    """规则 1：去首尾空白（半角空格、制表符、换行与全角空格）。"""
    if value is None:
        return ""
    return value.strip().strip(FULLWIDTH_SPACE).strip()


def normalize_fullwidth(value: str | None) -> str:
    """规则 2：全角转半角（NFKC 归一化，覆盖全角字母/数字/符号）。"""
    if value is None:
        return ""
    return unicodedata.normalize("NFKC", value)


def strip_country_code(value: str | None) -> str:
    """规则 3：去掉 +86 / 0086 国家码前缀（可跟一个空格或连字符）。

    其它前缀形式原样保留（避免误剥号码首位），调用方不应假设输入一定是手机号。
    """
    if value is None:
        return ""
    v = trim_whitespace(value)
    v = CN_COUNTRY_CODE_RE.sub("", v, count=1)
    return trim_whitespace(v)


def normalize_field(value: str | None) -> str:
    """完整字段标准化链：trim → NFKC →（手机号字段再走 strip_country_code）。"""
    return normalize_fullwidth(trim_whitespace(value))


def normalize_phone(value: str | None) -> str:
    """手机号字段标准化链：trim → 去国家码 → NFKC。"""
    return normalize_fullwidth(strip_country_code(value))


def mask_phone(value: str | None) -> str:
    """差异明细中手机号掩码：11 位数字保留前 3 后 4，其余整体掩码，空值保持空。"""
    if value is None:
        return ""
    v = trim_whitespace(value)
    if not v:
        return ""
    if len(v) == 11 and _PHONE_ALL_DIGITS_RE.fullmatch(v):
        return v[:3] + "****" + v[7:]
    return "*" * len(v)
