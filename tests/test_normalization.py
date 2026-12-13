"""AC4 — 三条标准化规则各有专属单测（实现 scripts/normalize.py）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from normalize import (  # noqa: E402
    mask_phone,
    normalize_field,
    normalize_phone,
    strip_country_code,
    normalize_fullwidth,
    trim_whitespace,
)


def test_trim_whitespace() -> None:
    # AC4 规则 1：去首尾空格
    assert trim_whitespace("  Acme  ") == "Acme"
    assert trim_whitespace("\tAcme\n") == "Acme"
    assert trim_whitespace("Acme\u3000") == "Acme"  # 全角空格也算首尾空白
    assert trim_whitespace("Acme Holdings") == "Acme Holdings"  # 中间空格保留


def test_fullwidth_to_halfwidth() -> None:
    # AC4 规则 2：全角转半角（NFKC）
    assert normalize_fullwidth("Ａｃｍｅ") == "Acme"
    assert normalize_fullwidth("１２３４５") == "12345"
    assert normalize_fullwidth("Ａｃｍｅ：Ｇｏｌｄ") == "Acme:Gold"
    assert normalize_fullwidth("Acme") == "Acme"  # 半角不变


def test_strip_country_code() -> None:
    # AC4 规则 3：手机号去国家码
    assert strip_country_code("+86 13800138000") == "13800138000"
    assert strip_country_code("+8613800138000") == "13800138000"
    assert strip_country_code("0086-13800138000") == "13800138000"
    assert strip_country_code("13800138000") == "13800138000"  # 无国家码原样
    # 边界：非国家码前缀不剥（避免误伤号码首位）
    assert strip_country_code("8613800138000") == "8613800138000"


def test_normalization_chain_and_null_boundaries() -> None:
    # 组合链与 NULL 边界
    assert normalize_field("  Ａｃｍｅ  ") == "Acme"
    assert normalize_phone("  +86 13800138000 ") == "13800138000"
    assert normalize_field(None) == ""
    assert normalize_phone(None) == ""
    # 标准化后已一致的值保持不变
    assert normalize_field("Acme") == "Acme"


def test_mask_phone_boundaries() -> None:
    # AC3 掩码单元级边界
    assert mask_phone("13800138000") == "138****8000"  # 前 3 后 4
    assert mask_phone("123") == "***"  # 短号整体掩码，不保留数字
    assert mask_phone("138-0013-8000") == "*************"  # 含非数字整体掩码
    assert mask_phone(None) == ""  # NULL 保持空
    assert mask_phone("") == ""
