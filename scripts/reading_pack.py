#!/usr/bin/env python3
"""生成节省 token 的阅读件：全文 dump + 速读包 + 标题索引 + 引文定位。

实战教训：直接 Read 全量 dump 既费 token 又易猜错页码；控制字符（\\0 等）还会
让 Read/Grep 判为 binary。本脚本在派生阅读件时清洗控制字符（不改 pages.json 哈希），
并提供“首页＋标题索引＋末页结论”的速读包，使 structured_skim 只需读一个小文件。

用法:
    python3 reading_pack.py --text-dir text                 # 生成 dump_/skim_/index_
    python3 reading_pack.py --text-dir text --paper R01 --locate "某句引文"
"""
import argparse
import glob
import os
import re
import sys

from pipeline_common import clean_controls, load_json, normalize_text

HEADING = re.compile(
    r"^\s*(?:[一二三四五六七八九十]+[、．.]|\d{1,2}[、．.]|（[一二三四五六七八九十]+）"
    r"|第[一二三四五六七八九十百]+[章节部分]|[IVX]{1,4}[、．.])\s*\S")


def headings_of(pages):
    out = []
    for page in pages:
        for line in (page.get("text") or "").splitlines():
            line = line.strip()
            if line and len(line) <= 40 and HEADING.match(line):
                out.append({"pdf_page": page["pdf_page"],
                            "printed_page": page.get("printed_page"),
                            "heading": line})
    return out


def build(text_dir, only=None):
    made = []
    for path in sorted(glob.glob(os.path.join(text_dir, "*.pages.json"))):
        doc = load_json(path)
        pid = doc.get("paper_id") or os.path.basename(path).split(".")[0]
        if only and pid != only:
            continue
        pages = doc.get("pages", [])
        dump_lines = []
        for page in pages:
            dump_lines.append("\n===== pdf_page %s | printed %s =====\n"
                              % (page["pdf_page"], page.get("printed_page")))
            dump_lines.append(clean_controls(page.get("text") or ""))
        dump_path = os.path.join(text_dir, "dump_%s.txt" % pid)
        with open(dump_path, "w", encoding="utf-8") as handle:
            handle.write("".join(dump_lines))
        heads = headings_of(pages)
        index_path = os.path.join(text_dir, "index_%s.json" % pid)
        with open(index_path, "w", encoding="utf-8") as handle:
            import json
            json.dump(heads, handle, ensure_ascii=False, indent=2)
        first = clean_controls(pages[0].get("text") or "") if pages else ""
        last = clean_controls(pages[-1].get("text") or "") if pages else ""
        skim = ["# 速读包 %s（首页＋标题索引＋末页；全文见 dump_%s.txt）\n" % (pid, pid),
                "\n## 首页（摘要/引言）\n", first[:3000],
                "\n\n## 标题索引（pdf_page: 标题）\n"]
        skim += ["p.%s: %s\n" % (h["pdf_page"], h["heading"]) for h in heads]
        skim += ["\n## 末页（结论/余论）\n", last[-2500:]]
        skim_path = os.path.join(text_dir, "skim_%s.txt" % pid)
        with open(skim_path, "w", encoding="utf-8") as handle:
            handle.write("".join(skim))
        made.append(pid)
    print("阅读件: %s" % ", ".join(made))
    return made


def locate(text_dir, pid, quote):
    doc = load_json(os.path.join(text_dir, "%s.pages.json" % pid))
    target = normalize_text(quote)
    hits = [p for p in doc.get("pages", [])
            if target and target in normalize_text(p.get("text") or "")]
    if not hits:
        print("未定位到引文（核对转录/清洗/繁简）")
        return 1
    for page in hits:
        print("pdf_page %s | printed %s" % (page["pdf_page"], page.get("printed_page")))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text-dir", required=True)
    parser.add_argument("--paper")
    parser.add_argument("--locate")
    args = parser.parse_args()
    if args.locate:
        if not args.paper:
            print("--locate 需配合 --paper", file=sys.stderr)
            return 2
        return locate(args.text_dir, args.paper, args.locate)
    build(args.text_dir, args.paper)
    return 0


if __name__ == "__main__":
    sys.exit(main())