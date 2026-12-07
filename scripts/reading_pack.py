#!/usr/bin/env python3
"""生成节省 token 的阅读件（智能速读包 + 标题索引 + 清洗全文）与精准切片读取。

用法:
    python3 reading_pack.py --text-dir 03_工作底稿/text
    python3 reading_pack.py --text-dir 03_工作底稿/text --paper R09 --pages 12-15,28
    python3 reading_pack.py --text-dir 03_工作底稿/text --paper R09 --search "老亲|独子"
    python3 reading_pack.py --text-dir 03_工作底稿/text --paper R01 --locate "某句逐字引文"
"""
import argparse
import glob
import os
import re
import sys

from pipeline_common import (
    atomic_write_json,
    atomic_write_text,
    clean_controls,
    format_readable_text,
    load_json,
    location_label,
    merge_intervals,
    normalize_text,
)

# 收紧的章节标题规则：支持中/英文学术结构，严格排除小数百分比（如 32.5%）与参考文献条目
CN_CHAPTER = re.compile(r"^第\s*[一二三四五六七八九十百零\d]+\s*[章节编篇部]\s*\S*")
CN_MAJOR = re.compile(r"^[一二三四五六七八九十]+\s*[、．.]\s*\S+")
CN_PAREN = re.compile(r"^[（(]\s*[一二三四五六七八九十]+\s*[）)]\s*\S+")
CN_NUM_DOT = re.compile(r"^\d{1,2}[、．]\s*[^\d%％\s]\S*")
NUM_HIER = re.compile(r"^\d{1,2}(?:\.\d{1,2}){1,2}\.?\s+[^\d%％\s]\S*")
CN_NAMED = re.compile(
    r"^(?:内容提要|摘\s*要|引\s*言|导\s*论|绪\s*论|结\s*语|结\s*论|余\s*论|总\s*结|讨论与结论|小\s*结)$"
)
EN_HEADING = re.compile(
    r"^(?:[IVX]{1,4}\.\s+[A-Z]\S+|\d{1,2}\.?\s+[A-Z][A-Za-z][A-Za-z0-9\s,:;\-]{2,40}"
    r"|Abstract|Introduction|Background|Literature Review|Methodology|Methods"
    r"|Results|Discussion|Conclusion|Conclusions)$",
    re.I,
)
NOISE_RE = re.compile(
    r"(?:\[[JMDNCPRS]\]|出版社|年第\s*\d+\s*期|pp?\.\s*\d+|et\s+al\.|\.{4,}|…{2,}|%$|％$)"
)
TAIL_SKIP_RE = re.compile(
    r"(?:致\s*谢|后\s*记|参考文献|附\s*录|攻读.{0,12}成果|在学期间|个人简历|声明"
    r"|References|Bibliography|Acknowledgements?|Appendix)",
    re.I,
)
SKIM_VERSION = "skim-v3"  # 阅读件格式版本；升级后自动失效旧缓存
ABSTRACT_HINT_RE = re.compile(r"(?:摘\s*要|内容提要|Abstract)", re.I)
CONCLUSION_HINT_RE = re.compile(r"(?:结\s*语|结\s*论|余\s*论|总\s*结|Conclusion)", re.I)


def _is_heading(line):
    if not line or len(line) < 2 or len(line) > 45:
        return False
    if line[-1] in "。；！？!?，" or line.count("，") >= 2:
        return False
    if NOISE_RE.search(line):
        return False
    # 拒绝 "32.5%"、"1998年" 这类正文数字开头
    if re.match(r"^\d+\.\d+\s*[%％]", line) or re.match(r"^\d{4}\s*年", line):
        return False
    return bool(
        CN_CHAPTER.match(line)
        or CN_MAJOR.match(line)
        or CN_PAREN.match(line)
        or CN_NUM_DOT.match(line)
        or NUM_HIER.match(line)
        or CN_NAMED.match(line)
        or EN_HEADING.match(line)
    )


def headings_of(pages, max_items=60):
    out = []
    seen = set()
    for page in pages:
        for raw in (page.get("text") or "").splitlines():
            line = clean_controls(raw).strip()
            if not _is_heading(line):
                continue
            key = (page["pdf_page"], line)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "pdf_page": page["pdf_page"],
                "printed_page": page.get("printed_page"),
                "heading": line,
            })
            if len(out) >= max_items:
                return out
    return out


def _pick_front_excerpt(pages, limit=2200, source_format="pdf", pagination_type="pdf_page"):
    if not pages:
        return "", ""
    if len(pages) <= 3:
        text = format_readable_text(pages[0].get("text") or "").strip()
        return location_label(pages[0], source_format, pagination_type), text[:limit]

    scan_end = max(3, min(15, len(pages) // 4 + 2))
    chosen_idx = None
    for idx in range(min(scan_end, len(pages))):
        txt = clean_controls(pages[idx].get("text") or "").strip()
        if len(txt) >= 120 and ABSTRACT_HINT_RE.search(txt[:400]):
            chosen_idx = idx
            break
    if chosen_idx is None:
        # 退而求其次：找前几页中第一页字数较多的正文页（跳过纯封面）
        for idx in range(min(scan_end, len(pages))):
            txt = clean_controls(pages[idx].get("text") or "").strip()
            if len(txt) >= 300:
                chosen_idx = idx
                break
    if chosen_idx is None:
        chosen_idx = 0

    parts = []
    used_pages = []
    total = 0
    for idx in range(chosen_idx, min(chosen_idx + 2, len(pages))):
        txt = format_readable_text(pages[idx].get("text") or "").strip()
        if not txt:
            continue
        used_pages.append(location_label(pages[idx], source_format, pagination_type))
        remain = limit - total
        if remain <= 0:
            break
        parts.append(txt[:remain])
        total += len(txt[:remain])
    return "；".join(used_pages) if used_pages else "", "\n\n".join(parts)


def _is_tail_appendix(text):
    head = "\n".join(text.splitlines()[:6])
    return bool(TAIL_SKIP_RE.search(head))


def _pick_tail_excerpt(pages, limit=1800, source_format="pdf", pagination_type="pdf_page"):
    if not pages:
        return "", ""
    if len(pages) == 1:
        text = format_readable_text(pages[0].get("text") or "").strip()
        return location_label(pages[0], source_format, pagination_type), text[-limit:]

    start_idx = max(1, int(len(pages) * 0.55))
    fallback_idx = None
    for idx in range(len(pages) - 1, start_idx - 1, -1):
        txt = clean_controls(pages[idx].get("text") or "").strip()
        if len(txt) < 80:
            continue
        if _is_tail_appendix(txt):
            continue
        if fallback_idx is None:
            fallback_idx = idx
        if CONCLUSION_HINT_RE.search(txt):
            return location_label(pages[idx], source_format, pagination_type), format_readable_text(txt)[:limit]

    idx = fallback_idx if fallback_idx is not None else len(pages) - 1
    txt = format_readable_text(pages[idx].get("text") or "").strip()
    return location_label(pages[idx], source_format, pagination_type), txt[-limit:]


def _skim_is_fresh(skim_path, text_sha):
    if not text_sha or not os.path.isfile(skim_path):
        return False
    try:
        with open(skim_path, encoding="utf-8") as handle:
            first_line = handle.readline()
        return ("sha:" + text_sha[:12]) in first_line and SKIM_VERSION in first_line
    except OSError:
        return False


def build(text_dir, only=None, force=False):
    made = []
    skipped = []
    for path in sorted(glob.glob(os.path.join(text_dir, "*.pages.json"))):
        doc = load_json(path)
        pid = doc.get("paper_id") or os.path.basename(path).split(".")[0]
        if only and pid != only:
            continue
        text_sha = doc.get("text_sha256") or ""
        dump_path = os.path.join(text_dir, "dump_%s.txt" % pid)
        index_path = os.path.join(text_dir, "index_%s.json" % pid)
        skim_path = os.path.join(text_dir, "skim_%s.txt" % pid)
        if (not force and _skim_is_fresh(skim_path, text_sha)
                and os.path.isfile(dump_path) and os.path.isfile(index_path)):
            skipped.append(pid)
            continue

        pages = doc.get("pages", [])
        fmt, ptype = _doc_format(doc)
        dump_lines = []
        for page in pages:
            dump_lines.append("\n===== %s =====\n" % location_label(page, fmt, ptype))
            dump_lines.append(format_readable_text(page.get("text") or ""))
        atomic_write_text(dump_path, "".join(dump_lines))

        heads = headings_of(pages)
        atomic_write_json(index_path, heads)

        front_label, front_txt = _pick_front_excerpt(pages, source_format=fmt, pagination_type=ptype)
        tail_label, tail_txt = _pick_tail_excerpt(pages, source_format=fmt, pagination_type=ptype)
        unit = "虚拟段（%s 非原版分页）" % fmt.upper() if ptype == "virtual_section" else "页"
        index_name = "段号" if ptype == "virtual_section" else "pdf_page"
        index_prefix = "段" if ptype == "virtual_section" else "p."
        skim = [
            "# 速读包 %s（共 %d %s；sha:%s；%s；全文见 dump_%s.txt）\n"
            % (pid, len(pages), unit, text_sha[:12], SKIM_VERSION, pid),
            "\n## 摘要/前段（%s）\n" % (front_label or "无"),
            front_txt,
            "\n\n## 标题索引（共 %d 条；%s: 标题）\n" % (len(heads), index_name),
        ]
        skim += ["%s%s: %s\n" % (index_prefix, h["pdf_page"], h["heading"]) for h in heads]
        skim += [
            "\n## 结论/后段（%s）\n" % (tail_label or "无"),
            tail_txt,
            "\n",
        ]
        atomic_write_text(skim_path, "".join(skim))
        made.append(pid)
    print("阅读件更新 %d 篇%s；复用缓存 %d 篇" % (
        len(made), (": " + ", ".join(made)) if made else "", len(skipped)))
    return made


def parse_page_spec(spec):
    pages = []
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_s, end_s = part.split("-", 1)
            start, end = int(start_s), int(end_s)
            if end < start:
                raise ValueError("非法页码范围：%s" % part)
            pages.extend(range(start, end + 1))
        else:
            pages.append(int(part))
    return sorted(set(pages))


def _doc_format(doc):
    ptype = doc.get("pagination_type") or "pdf_page"
    fmt = doc.get("source_format") or "pdf"
    return fmt, ptype


def show_pages(text_dir, pid, page_spec):
    doc = load_json(os.path.join(text_dir, "%s.pages.json" % pid))
    fmt, ptype = _doc_format(doc)
    by_num = {int(p["pdf_page"]): p for p in doc.get("pages", [])}
    wanted = parse_page_spec(page_spec)
    missing = [n for n in wanted if n not in by_num]
    for num in wanted:
        if num not in by_num:
            continue
        page = by_num[num]
        print("===== %s | %s =====" % (pid, location_label(page, fmt, ptype)))
        print(format_readable_text(page.get("text") or "").strip())
        print()
    if missing:
        print("提示：定位编号不存在：%s（总%s数 %d）" %
              (",".join(str(n) for n in missing), "段" if ptype == "virtual_section" else "页", len(by_num)), file=sys.stderr)
        return 1
    return 0


def search_pages(text_dir, pid, pattern, window=240, max_hits=15):
    doc = load_json(os.path.join(text_dir, "%s.pages.json" % pid))
    fmt, ptype = _doc_format(doc)
    regex = re.compile(pattern, re.I)
    hits = 0
    for page in doc.get("pages", []):
        # 在折叠后的可读文本上检索：竖排单字换行的命中也能被匹配
        text = format_readable_text(page.get("text") or "")
        spans = [(max(0, m.start() - window), min(len(text), m.end() + window))
                 for m in regex.finditer(text)]
        if not spans:
            continue
        # 同页重叠窗口合并输出，避免重复命中浪费 token
        for start, end in merge_intervals(spans):
            snippet = re.sub(r"\s+", " ", text[start:end]).strip()
            print("[%s] ...%s..." % (location_label(page, fmt, ptype), snippet))
            hits += 1
            if hits >= max_hits:
                print("（已达上限 %d 段，可用 --max-hits 调整）" % max_hits)
                return 0
    if hits == 0:
        print("未检索到匹配项：%s" % pattern)
        return 1
    return 0


def locate(text_dir, pid, quote):
    doc = load_json(os.path.join(text_dir, "%s.pages.json" % pid))
    fmt, ptype = _doc_format(doc)
    target = normalize_text(quote)
    pages = sorted(doc.get("pages", []), key=lambda p: int(p["pdf_page"]))
    hits = [p for p in pages if target and target in normalize_text(p.get("text") or "")]
    if hits:
        for page in hits:
            print(location_label(page, fmt, ptype))
        return 0
    # 检查相邻两页跨页引文
    cross_hits = []
    for idx in range(len(pages) - 1):
        combined = (pages[idx].get("text") or "") + "\n" + (pages[idx + 1].get("text") or "")
        if target and target in normalize_text(combined):
            cross_hits.append((pages[idx]["pdf_page"], pages[idx + 1]["pdf_page"]))
    if cross_hits:
        by_number = {page["pdf_page"]: page for page in pages}
        cross_name = "跨段引文" if ptype == "virtual_section" else "跨页引文"
        for p1, p2 in cross_hits:
            page1 = by_number[p1]
            page2 = by_number[p2]
            print("%s → %s（%s；证据卡内部定位字段可写 pdf_page: %s, pdf_page_end: %s）"
                  % (location_label(page1, fmt, ptype), location_label(page2, fmt, ptype), cross_name, p1, p2))
        return 0
    print("未定位到引文（核对转录/清洗/繁简）")
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text-dir", required=True)
    parser.add_argument("--paper")
    parser.add_argument("--locate", help="逐字定位引文所在页码（支持跨页提示）")
    parser.add_argument("--pages", help="按页码范围切片读取，如 12-15,28")
    parser.add_argument("--search", help="按关键词/正则检索并返回页码与上下文窗口")
    parser.add_argument("--window", type=int, default=240, help="--search 上下文字符数（默认 240）")
    parser.add_argument("--max-hits", type=int, default=15, help="--search 最大返回条数（默认 15）")
    parser.add_argument("--force", action="store_true", help="强制重建阅读件")
    args = parser.parse_args(argv)

    if args.locate or args.pages or args.search:
        if not args.paper:
            print("--locate/--pages/--search 需配合 --paper", file=sys.stderr)
            return 2
        if args.locate:
            return locate(args.text_dir, args.paper, args.locate)
        if args.pages:
            return show_pages(args.text_dir, args.paper, args.pages)
        return search_pages(args.text_dir, args.paper, args.search,
                            window=args.window, max_hits=args.max_hits)
    build(args.text_dir, args.paper, force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
