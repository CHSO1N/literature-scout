#!/usr/bin/env python3
"""从台账/审计/受验卡同源确定性生成面向用户的交付件（原子写、与矩阵 100% 口径一致）。

交付目录（--out-dir，约定 01_交付成果）内生成：
- 文献排序清单.md：分组表格（✅身份已核验／📄CAJ备读／🔗有免费全文未下载／⛔待获取）＋建议先读＋验收记录。
- 文献摘要.md：深读卡严格取自通过 build_matrix.build 重验的受验卡；其余卡保留人工段落，
  无人工段落时由题录字段（abstract/relevance_reason/reference_use/access_note/unverified_fields）自动生成。
- 阅读指南.md：三文件夹结构、阅读顺序、编号与状态图标说明。

用法:
    python3 build_deliverables.py --papers 03_工作底稿/papers.json \
      --audit 03_工作底稿/text/pdf_audit.json \
      --verified-dir 03_工作底稿/verified --out-dir 01_交付成果
"""
import argparse
import hashlib
import os
import re

from build_matrix import build as build_verified_rows
from build_matrix import page_label
from pipeline_common import (
    atomic_write_text,
    audit_file_freshness,
    audit_map,
    compute_priority,
    is_non_preferred_version,
    load_json,
    paper_map,
    paper_sort_key,
    relevance_of,
    task_paths,
)

SECTION = re.compile(r"^### (R\d+)\b.*?(?=^### R\d+\b|^---\s*$|\Z)", re.M | re.S)


FORMAT_LABELS = {"pdf": "PDF", "html": "HTML可读版", "md": "MD可读版",
                 "txt": "TXT可读版", "docx": "DOCX可读版", "caj": "CAJ备读"}
LINK_RE = re.compile(r"\[(?:PDF|[A-Z]+可读版|CAJ备读)\]\([^)]*\)")


def is_verified_pdf(audit):
    """身份已核验的可自动阅读全文（PDF 或 HTML/MD/TXT/DOCX 可读版）。"""
    return (bool(audit)
            and audit.get("identity_status") == "verified"
            and audit.get("file_status") == "valid")


def is_manual_only(audit):
    return bool(audit) and audit.get("identity_status") == "manual_only_format"


def docs_dirname(out_dir):
    """交付目录同级的全文目录名（新任务 02_全文文献/，旧任务自动兼容 02_全文PDF/）。"""
    return os.path.basename(task_paths(os.path.dirname(os.path.abspath(out_dir)))["docs"])


def doc_link(paper, audits, out_dir):
    """按真实来源格式生成链接文字，CAJ 与可读版均不冒充 PDF。"""
    audit = audits.get(paper["paper_id"], {})
    rel = pdf_rel(paper, audits, out_dir)
    if not rel:
        return ""
    fmt = "caj" if is_manual_only(audit) else (audit.get("source_format") or "pdf")
    return "[%s](%s)" % (FORMAT_LABELS.get(fmt, fmt.upper() + "可读版"), rel)


def stars(paper):
    _, n = compute_priority(paper)
    n = max(0, min(5, int(n or 0)))
    return "★" * n + "☆" * (5 - n)


def score_badge(paper):
    score, _ = compute_priority(paper)
    rel = relevance_of(paper)
    lvl = paper.get("authority_level") or "待核"
    return "%.2f (R%d/%s)" % (score, rel, lvl)


def fmt_authors(paper):
    return "、".join(paper.get("authors") or []) or "作者待核"


def venue_line(paper):
    return "%s%s" % (paper.get("venue") or "出处待核",
                     ("：" + str(paper["pages"])) if paper.get("pages") else "")


def pdf_rel(paper, audits, out_dir):
    audit = audits.get(paper["paper_id"], {})
    path = audit.get("pdf_path") or ""
    if path and os.path.isfile(path):
        return os.path.relpath(path, out_dir)
    return ""


def old_sections(path):
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    return {m.group(1): m.group(0).rstrip() + "\n" for m in SECTION.finditer(text)}


def md_escape(value):
    return str(value or "").replace("|", "／").replace("\n", " ")


def _partition_papers(papers, audits):
    good, caj, link, pending, inactive = [], [], [], [], []
    for paper in papers.values():
        if paper.get("metadata_status") == "rejected" or is_non_preferred_version(paper):
            inactive.append(paper)
            continue
        audit = audits.get(paper["paper_id"], {})
        if is_verified_pdf(audit):
            good.append(paper)
        elif is_manual_only(audit):
            caj.append(paper)
        elif paper.get("oa_url"):
            link.append(paper)
        else:
            pending.append(paper)
    return good, caj, link, pending, inactive


def _delivery_audits_with_freshness(audits, verified_rows):
    """清单/摘要沿用矩阵已验文件；其余文件在此补做当前哈希检查。"""
    checked = {}
    for pid, audit in audits.items():
        current = dict(audit)
        if pid not in verified_rows and (is_verified_pdf(current) or is_manual_only(current)):
            fresh, reason = audit_file_freshness(current)
            if not fresh:
                current["identity_status"] = "stale"
                current["file_status"] = "stale"
                current["delivery_stale_reason"] = reason
        checked[pid] = current
    return checked


def build_list(topic, papers, audits, verified_rows, excluded_cards, out_dir):
    good, caj, link, pending, inactive = _partition_papers(papers, audits)
    active_count = len(good) + len(caj) + len(link) + len(pending)
    docs_dir = docs_dirname(out_dir)
    suggest = [row["paper"] for row in sorted(verified_rows.values(),
                                              key=lambda r: paper_sort_key(r["paper"]))][:4]
    lines = [
        "# 文献排序清单" + ("：" + topic if topic else ""),
        "",
        "> 阅读顺序建议：本清单 → 《文献摘要》 → 《文献综述矩阵》；原文见 `%s/`。" % docs_dir,
        "> 排序与综合星级：综合相关度 $R$ 与权威度 $A$ 几何加权（$S = R^{0.62} A^{0.38}$，$R\\le 1$ 离题不计入）降序 → 年份降序。`Rxx` 为稳定编号，调分不改编号。",
        "> 状态：✅ 已下载且身份核验（PDF 或可读版）｜ 📄 CAJ 备读（需 CAJViewer 人工阅读，未自动核验）"
        "｜ 🔗 有免费全文未下载 ｜ ⛔ 待获取或待核。评分含推断，须用户验收。",
        "",
    ]
    if suggest:
        lines.append("**建议先精读**：%s（依据星级与已受验证据）。" %
                     " → ".join(p["paper_id"] for p in suggest))
        lines.append("")

    def table(title, rows, cols, row_fn):
        lines.append("## %s（%d 篇）" % (title, len(rows)))
        lines.append("")
        lines.append("| " + " | ".join(cols) + " |")
        lines.append("|" + "---|" * len(cols))
        for paper in sorted(rows, key=paper_sort_key):
            lines.append("| " + " | ".join(md_escape(c) for c in row_fn(paper)) + " |")
        lines.append("")

    table("✅ 已下载且身份已核验", good,
          ["编号", "综合星级", "综合分(相关/权威)", "标题", "作者（年份）", "出处", "层级", "全文", "参考点"],
          lambda p: [
              p["paper_id"], stars(p), score_badge(p),
              p.get("title"),
              "%s（%s）" % (fmt_authors(p), p.get("year") or "?"),
              venue_line(p),
              "深读" if p["paper_id"] in verified_rows else "速读/仅摘要",
              doc_link(p, audits, out_dir) or "—",
              p.get("reference_use") or "见摘要",
          ])
    if caj:
        table("📄 CAJ 备读（人工阅读，未进入自动核验）", caj,
              ["编号", "综合星级", "综合分(相关/权威)", "标题", "作者（年份）", "出处", "文件", "参考点"],
              lambda p: [
                  p["paper_id"], stars(p), score_badge(p),
                  p.get("title"),
                  "%s（%s）" % (fmt_authors(p), p.get("year") or "?"),
                  venue_line(p),
                  doc_link(p, audits, out_dir) or "—",
                  p.get("reference_use") or "见摘要",
              ])
    table("🔗 未下载但有免费全文", link,
          ["编号", "综合星级", "综合分(相关/权威)", "标题", "作者（年份）", "出处", "免费全文"],
          lambda p: [
              p["paper_id"], stars(p), score_badge(p),
              p.get("title"),
              "%s（%s）" % (fmt_authors(p), p.get("year") or "?"),
              venue_line(p), p.get("oa_url") or "",
          ])
    table("⛔ 待获取或待核", pending,
          ["编号", "综合星级", "综合分(相关/权威)", "标题", "作者（年份）", "出处", "原因与获取路径"],
          lambda p: [
              p["paper_id"], stars(p), score_badge(p),
              p.get("title"),
              "%s（%s）" % (fmt_authors(p), p.get("year") or "?"),
              venue_line(p), p.get("access_note") or "待获取",
          ])
    spec_path = task_paths(os.path.dirname(os.path.abspath(out_dir)))["task_spec"]
    spec = load_json(spec_path) if os.path.isfile(spec_path) else {}
    shortfall_note = ((spec.get("search_plan") or {}).get("shortfall_note")
                      or spec.get("shortfall_note") or "").strip()
    lines += [
        "---", "",
        "## 附：检索、版本与验收记录（事实）", "",
        "- 台账有效 %d 篇（另排除/非首选版本 %d 篇）：✅ 身份已核验 %d ｜ 📄 CAJ 备读 %d ｜ 🔗 有免费全文未下载 %d ｜ ⛔ 待获取/待核 %d。"
        % (active_count, len(inactive), len(good), len(caj), len(link), len(pending)),
        "- 通过矩阵级复验的深读证据卡 %d 篇（排除未达标证据卡 %d 份，详见 `03_工作底稿/matrix_audit.json`）。"
        % (len(verified_rows), len(excluded_cards)),
        "- 本清单由 build_deliverables.py 同源生成，非手写；常规目标 20–25 篇（离题 R<=1 绝不凑数），检索式与原始响应见 `03_工作底稿/search_log.jsonl`。",
    ]
    if active_count < 20:
        lines.append("- **篇数不足 20 篇说明**：%s" % (
            shortfall_note or "当前有效强相关文献少于 20 篇（严格排除离题文献不凑数；请在 task_spec.json 补充检索边界说明）。"))
    lines.append("")
    path = os.path.join(out_dir, "文献排序清单.md")
    atomic_write_text(path, "\n".join(lines))
    return path


def deep_card(paper, row, audits, out_dir):
    pid = paper["paper_id"]
    card = row["analysis"]
    passed_total = len(row["claims"])
    all_total = card.get("verification", {}).get("claims_total", passed_total)
    lines = [
        "### %s ｜ %s ｜ %s" % (pid, stars(paper), paper.get("title")),
        "- 作者/年份/出处：%s；%s；%s。" % (
            fmt_authors(paper), paper.get("year") or "年份待核", venue_line(paper)),
        "- 阅读层级：targeted_fulltext（矩阵级受验，%d/%d claims 通过）。" % (passed_total, all_total),
        "- 全文：%s。" % (doc_link(paper, audits, out_dir) or "路径缺失"),
        "",
        "**客观转述（绑定受验 claim）**",
        "",
    ]
    src_fmt, ptype = row.get("source") or ("pdf", "pdf_page")
    if ptype == "virtual_section":
        lines.insert(4, "- 来源格式：%s 可读版（非原版分页；正式引用页码须另核原刊）。" % src_fmt.upper())
    for claim in row["claims"]:
        locs = "；".join(page_label(e, src_fmt, ptype) for e in claim.get("evidence", []))
        lines.append("- %s（%s；%s；%s）" % (
            claim["claim"], locs, claim["claim_type"], claim["claim_id"]))
    lines += ["", "**对本选题的价值（AI 推断）**", ""]
    for item in row["relevance"]:
        lines.append("- %s（%s；依据 %s）" % (
            item["content"], item.get("relation_type"),
            "、".join(item.get("based_on_claims", []))))
    if not row["relevance"]:
        lines.append("- （暂无已绑定受验 claim 的价值推断。）")
    lines += ["", "**局限与使用警告**", ""]
    for item in row["limitations"]:
        lines.append("- %s（依据 %s）" % (
            item["content"], "、".join(item.get("based_on_claims", []))))
    if not row["limitations"]:
        lines.append("- （未记录额外局限。）")
    lines.append("")
    return "\n".join(lines)


def _archive_manual_section(out_dir, paper_id, content):
    """将失效的人工段按内容哈希归档，绝不因刷新交付件而丢失人工劳动。"""
    root = os.path.dirname(os.path.abspath(out_dir))
    archive_dir = os.path.join(root, "03_工作底稿", "manual_summaries", "archive")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
    path = os.path.join(archive_dir, "%s_%s.md" % (paper_id, digest))
    if not os.path.isfile(path):
        atomic_write_text(path, content)
    return path


def placeholder(paper, audits, out_dir, extra_warning=None):
    """未做证据卡的论文：由题录字段自动生成信息卡，绝不输出空洞的“待撰写”。"""
    pid = paper["paper_id"]
    audit = audits.get(pid, {})
    link = doc_link(paper, audits, out_dir)
    if is_verified_pdf(audit):
        coverage = "structured_skim 候选（全文已核验，尚未做证据卡受验；不得作关键直接依据）"
        access = "- 全文：%s。" % link
    elif is_manual_only(audit):
        coverage = "abstract_only（仅 CAJ 备读文件，需 CAJViewer 人工阅读；未自动核验）"
        access = "- 全文：%s（CAJ 格式，请用 CAJViewer 打开）。" % link
    else:
        coverage = "abstract_only（仅题录/摘要，未读全文）"
        route = paper.get("access_note") or ("免费全文：" + paper["oa_url"] if paper.get("oa_url") else "待获取")
        access = "- 全文：未下载；获取路径：%s。" % route
    lines = [
        "### %s ｜ %s ｜ %s" % (pid, stars(paper), paper.get("title")),
        "- 作者/年份/出处：%s；%s；%s。" % (
            fmt_authors(paper), paper.get("year") or "年份待核", venue_line(paper)),
        "- 阅读层级：%s。" % coverage,
        access,
        "",
        "**客观转述（仅依据题录/摘要）**",
        "",
    ]
    abstract = (paper.get("abstract") or "").strip()
    if abstract:
        lines.append("- 摘要（来自数据库题录，非全文核验）：%s" % abstract)
    else:
        lines.append("- 题录未附摘要；获取全文后再补充转述。")
    lines += ["", "**对本选题的价值（AI 推断）**", ""]
    lines.append("- 相关性：%s" % (paper.get("relevance_reason") or "未记录"))
    if paper.get("reference_use"):
        lines.append("- 建议用途：%s" % paper["reference_use"])
    lines += ["", "**局限与使用警告**", ""]
    lines.append("- 未做全文证据卡受验；关键论断须回原文核对后再引用。")
    if extra_warning:
        lines.append("- %s" % extra_warning)
    if paper.get("unverified_fields"):
        lines.append("- 题录待核字段：%s。" % "、".join(str(f) for f in paper["unverified_fields"]))
    lines.append("")
    return "\n".join(lines)


def build_summary(papers, audits, verified_rows, out_dir):
    path = os.path.join(out_dir, "文献摘要.md")
    preserved = old_sections(path)
    lines = [
        "# 文献摘要（逐篇信息卡）",
        "",
        "> 深读卡由通过矩阵级重验的受验证据卡自动生成；速读/仅摘要卡保留人工撰写段落。",
        "> 客观转述与推断分离；未读部分如实标明。页码为 PDF 页序号，印刷页码另注；"
        "非 PDF 可读版标「非原版分页-段N」。",
        "",
    ]
    active_papers = [
        p for p in papers.values()
        if p.get("metadata_status") != "rejected" and not is_non_preferred_version(p)
    ]
    for paper in sorted(active_papers, key=paper_sort_key):
        pid = paper["paper_id"]
        audit = audits.get(pid, {})
        if pid in verified_rows:
            lines.append(deep_card(paper, verified_rows[pid], audits, out_dir))
        elif (pid in preserved and "待撰写" not in preserved[pid]
              and (is_verified_pdf(audit) or is_manual_only(audit))):
            # 仅当身份与当前文件仍有效时保留人工速读段，并同步标题和全文链接。
            parts = preserved[pid].split("\n", 1)
            header = "### %s ｜ %s ｜ %s" % (pid, stars(paper), paper.get("title"))
            body = parts[1] if len(parts) > 1 else ""
            link = doc_link(paper, audits, out_dir)
            if link:
                body = LINK_RE.sub(lambda _m: link, body)
            lines.append(header + ("\n" + body if body else ""))
        else:
            warning = None
            if pid in preserved and "待撰写" not in preserved[pid]:
                archived = _archive_manual_section(out_dir, pid, preserved[pid])
                warning = "原人工速读段因身份/文件失效已移出交付件并归档至 %s" % os.path.relpath(
                    archived, os.path.dirname(os.path.abspath(out_dir)))
            lines.append(placeholder(paper, audits, out_dir, extra_warning=warning))
        lines.append("---")
        lines.append("")
    atomic_write_text(path, "\n".join(lines))
    return path


def build_guide(papers, audits, verified_rows, out_dir):
    good, caj, link, pending, inactive = _partition_papers(papers, audits)
    active_count = len(good) + len(caj) + len(link) + len(pending)
    docs_dir = docs_dirname(out_dir)
    path = os.path.join(out_dir, "阅读指南.md")
    atomic_write_text(path, "\n".join([
        "# 阅读指南", "",
        "本任务文件夹只分三层，您只需关注前两个：", "",
        "| 文件夹 | 内容 | 是否需要阅读 |",
        "|---|---|---|",
        "| `01_交付成果/` | 排序清单、逐篇摘要、综述矩阵、本指南 | **是，从这里开始** |",
        "| `%s/` | 已核验原文（PDF 优先，缺 PDF 时为 HTML/MD/TXT/DOCX 可读版或 CAJ 备读），文件名 `Rxx_作者年份_短标题.扩展名` | 按需查原文 |" % docs_dir,
        "| `03_工作底稿/` | 台账、检索日志、提取文本、证据卡、复核与审计 | 否（过程留痕，供复核） |", "",
        "## 建议阅读顺序", "",
        "1. 《文献排序清单》：看分组、星级、可参考性级别与阅读层级，确定先读哪几篇（✅ 为已核验全文，「深读」为已受验精读）。",
        "2. 《文献摘要》：逐篇看「论文说了什么／对选题的价值／局限」，深读卡每条结论带 claim 编号与定位信息（PDF 页码或非原版段号）。",
        "3. 《文献综述矩阵》：横向比较＋共识/分歧/缺口（均标推断与依据）。",
        "4. 需要核对原文时，按编号到 `%s/` 打开对应文件，跳到摘要所注页码；CAJ 文件请用 CAJViewer 打开。" % docs_dir, "",
        "## 编号与状态", "",
        "- `Rxx` 是稳定编号，清单/摘要/矩阵/PDF 文件名一一对应；调星不改编号。",
        "- 星级＝综合推荐星级（相关度 $R$ 与权威度 $A$ 几何加权 $S = R^{0.62} A^{0.38}$；离题 $R\\le 1$ 淘汰不计入），清单一并展示综合分与 $R/A$ 明细。",
        "- ✅ 身份已核验 ｜ 📄 CAJ 备读（人工阅读，未自动核验）｜ 🔗 有免费全文未下载 ｜ ⛔ 待获取或待核；⛔ 篇只给题录与获取路径，不作全文结论。",
        "- 页码默认 PDF 页序号；期刊印刷页码在摘要/证据卡中另注，二者不混用。",
        "- 来自 HTML/MD/TXT/DOCX 可读版的引文标「非原版分页-段N」，正式引用前须核对原刊页码。", "",
        "## 本次规模", "",
        "- 有效台账 %d 篇（另排除/非首选版本 %d 篇）；✅ 身份已核验 %d 篇；📄 CAJ 备读 %d 篇；🔗 免费全文未下载 %d 篇；⛔ 待获取/待核 %d 篇；受验深读证据卡 %d 篇。"
        % (active_count, len(inactive), len(good), len(caj), len(link), len(pending), len(verified_rows)),
        "- 所有全文结论可回溯到 `03_工作底稿/verified/` 的引文与页码；未核验内容一律标明。",
        "",
    ]))
    return path


def run_build_deliverables(papers_path, audit_path, verified_dir, out_dir,
                           precomputed=None):
    papers_data = load_json(papers_path)
    audit_data = load_json(audit_path)
    topic, papers = paper_map(papers_data)
    audits = audit_map(audit_data)
    if precomputed is not None:
        included, excluded = precomputed
    else:
        _, included, excluded = build_verified_rows(papers_data, verified_dir, audit_data)
    verified_rows = {row["paper"]["paper_id"]: row for row in included}
    audits = _delivery_audits_with_freshness(audits, verified_rows)
    os.makedirs(out_dir, exist_ok=True)
    list_path = build_list(topic, papers, audits, verified_rows, excluded, out_dir)
    sum_path = build_summary(papers, audits, verified_rows, out_dir)
    guide_path = build_guide(papers, audits, verified_rows, out_dir)
    print("清单: %s\n摘要: %s\n指南: %s" % (list_path, sum_path, guide_path))
    return list_path, sum_path, guide_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--papers", required=True)
    parser.add_argument("--audit", required=True)
    parser.add_argument("--verified-dir", required=True)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)
    run_build_deliverables(args.papers, args.audit, args.verified_dir, args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
