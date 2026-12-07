#!/usr/bin/env python3
"""文献证据管线的共享确定性函数。"""
import hashlib
import json
import os
import re
import unicodedata


def load_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def atomic_write_json(path, data):
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


def normalize_text(value):
    """保守规范化：兼容空白、全角字符和换行断词，不做语义改写。"""
    value = unicodedata.normalize("NFKC", value or "")
    value = value.replace("\u00ad", "")
    value = re.sub(r"(?<=[A-Za-z])[-‐‑–]\s*\n\s*(?=[a-z])", "", value)
    value = "".join(character for character in value
                    if unicodedata.category(character) not in ("Cc", "Cf"))
    value = "".join(character for character in value if not character.isspace())
    return value.casefold()


def clean_controls(value):
    """生成可读阅读文本：剔除控制字符（\\0、缺字占位\\x82、零宽符等），保留换行/制表符。

    仅用于派生阅读件（dump/skim），不改动 pages.json 原文与哈希；
    normalize_text 已同步剔除控制字符，故清洗后文本的引文仍可定位回原文。
    """
    return "".join(character for character in (value or "")
                   if character in "\n\t"
                   or unicodedata.category(character) not in ("Cc", "Cf"))


def normalize_doi(value):
    value = (value or "").strip()
    value = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value, flags=re.I)
    value = re.sub(r"^doi:\s*", "", value, flags=re.I)
    return value.rstrip(" .;，。").casefold()


def pages_text_sha256(pages):
    digest = hashlib.sha256()
    for page in sorted(pages, key=lambda item: int(item["pdf_page"])):
        digest.update(str(int(page["pdf_page"])).encode("ascii"))
        digest.update(b"\0")
        digest.update((page.get("text") or "").encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def claim_sha256(claim):
    material = {
        "claim_id": claim.get("claim_id"),
        "claim_type": claim.get("claim_type"),
        "claim": claim.get("claim"),
        "original_source": claim.get("original_source"),
        "evidence": claim.get("evidence"),
    }
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
