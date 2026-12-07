#!/usr/bin/env python3
"""从台账/审计/受验卡确定性生成面向用户的交付件（表格化、易读）。

交付目录（--out-dir，默认约定 01_交付成果）内生成：
- 文献排序清单.md：分组表格（✅身份已核验／🔗有免费全文未下载／⛔待获取）＋建议先读＋验收记录。
- 文献摘要.md：深读卡自动取自受验卡；速读/仅摘要卡保留旧文件人工段落（首行标题规范化）。
- 阅读指南.md：三文件夹结构、阅读顺序、编号与状态图标说明。

PDF 链接按相对 --out-dir 计算（约定 PDF 在 ../02_全文PDF），保证移动目录后链接仍有效。

用法:
    python3 build_deliverables.py --papers 03_工作底稿/papers.json \
      --audit 03_工作底稿/text/pdf_audit.json \
      --verified-dir 03_工作底稿/verified --out-dir 01_交付成果
"""
import argparse
import glob
import os
import re

from build_matrix import audit_map, paper_map
from pipeline_common import load_json

SECTION = re.compile(r"^### (R\d+)\b.*?(?=^### R\d+\b|^---\s*$|\Z)", re.M | re.S)


def load_verified(directory):
    cards = {}
    for path in sorted(glob.glob(os.path.join(directory, "*.analysis.json"))):
        card = load_json(path)
        cards[str(card.get("paper_id"))] = card
    return cards


def stars(paper):
    n = int(paper.get("relevance_stars") or 0)
    return "★" * n + "☆" * (5 - n)


def sort_key(paper):
    return (-int(paper.get("relevance_stars") or 0),
            str(paper.get("authority_level") or "Z"),
            -int(paper.get("year") or 0))


def fmt_authors(paper):
    return "、".join(paper.get("authors") or []) or "作者待核"


def venue_line(paper):
    return "%s%s" % (paper.get("venue") or "出处待核",
                     ("：" + paper["pages"]) if paper.get("pages") else "")


def pdf_rel(paper, audits, out_dir):
    audit = audits.get(paper["paper_id"], {})
    path = audit.get("pdf_path") or ""
    if path and os.path.isfile(path):
        return os.path.relpath(path, out_dir)
    return ""


def old_sections(path):
    if not os.path.isfile(path):
        return {}
    text = open(path, encoding="utf-8").read()
    return {m.group(1): m.group(0).rstrip() + "\n" for m in SECTION.finditer(text)}


def md_escape(value):
    return str(value or "").replace("|", "／").replace("\n", " ")


def build_list(papers, audits, verified, out_dir):
    good, link, pending = [], [], []
    for paper in papers.values():
        audit = audits.get(paper["paper_id"], {})
        if audit.get("identity_status") == "verified" and audit.get("file_status") == "valid":
            good.append(paper)
        elif paper.get("oa_url"):
            link.append(paper)
        else:
            pending.append(paper)
    suggest = sorted([papers[p] for p in verified if p in papers], key=sort_key)[:4]
    lines = ["# 文献排序清单", "",
             "> 阅读顺序建议：本清单 → 《文献摘要》 → 《文献综述矩阵》；原文见 `02_全文PDF/`。",
             "> 排序：相关度星级降序 → 可参考性级别 → 年份降序。`Rxx` 为稳定编号，调星不改编号。",
             "> 状态：✅ 已下载且身份核验 ｜ 🔗 有免费全文未下载 ｜ ⛔ 待获取或待核。星级为推断，须用户验收。", ""]
    if suggest:
        lines.append("**建议先精读**：%s（依据星级与已受验证据）。" %
                     " → ".join(p["paper_id"] for p in suggest))
        lines.append("")

    def table(title, rows, cols, row_fn):
        lines.append("## %s（%d 篇）" % (title, len(rows)))
        lines.append("")
        lines.append("| " + " | ".join(cols) + " |")
        lines.append("|" + "---|" * len(cols))
        for paper in sorted(rows, key=sort_key):
            lines.append("| " + " | ".join(md_escape(c) for c in row_fn(paper)) + " |")
        lines.append("")

    table("✅ 已下载且身份已核验", good,
          ["编号", "相关度", "级别", "标题", "作者（年份）", "出处", "层级", "全文", "参考点"],
          lambda p: [p["paper_id"], stars(p), p.get("authority_level") or "待核",
                     p.get("title"),
                     "%s（%s）" % (fmt_authors(p), p.get("year") or "?"),
                     venue_line(p),
                     "深读" if p["paper_id"] in verified else "速读/仅摘要",
                     "[PDF](%s)" % (pdf_rel(p, audits, out_dir) or "#"),
                     p.get("reference_use") or "见摘要"])
    table("🔗 未下载但有免费全文", link,
          ["编号", "相关度", "级别", "标题", "作者（年份）", "出处", "免费全文"],
          lambda p: [p["paper_id"], stars(p), p.get("authority_level") or "待核",
                     p.get("title"),
                     "%s（%s）" % (fmt_authors(p), p.get("year") or "?"),
                     venue_line(p), p.get("oa_url") or ""])
    table("⛔ 待获取或待核", pending,
          ["编号", "相关度", "级别", "标题", "作者（年份）", "出处", "原因与获取路径"],
          lambda p: [p["paper_id"], stars(p), p.get("authority_level") or "待核",
                     p.get("title"),
                     "%s（%s）" % (fmt_authors(p), p.get("year") or "?"),
                     venue_line(p), p.get("access_note") or "待获取"])
    lines += ["---", "", "## 附：检索、版本与验收记录（事实）", "",
              "- 台账 %d 条；身份 verified %d；待获取/待核 %d；受验证据卡 %d。" % (
                  len(papers), len(good), len(pending), len(verified)),
              "- 本清单由 build_deliverables.py 从台账/审计生成，非手写；检索式与排除理由见工作底稿 search_log.jsonl。", ""]
    path = os.path.join(out_dir, "文献排序清单.md")
    open(path, "w", encoding="utf-8").write("\n".join(lines))
    return path


def deep_card(paper, card, audits, out_dir):
    pid = paper["paper_id"]
    lines = ["### %s ｜ %s ｜ %s" % (pid, stars(paper), paper.get("title")),
             "- 作者/年份/出处：%s；%s；%s。" % (
                 fmt_authors(paper), paper.get("year") or "年份待核", venue_line(paper)),
             "- 阅读层级：targeted_fulltext（证据卡受验，%d/%d claims 通过）。" % (
                 card["verification"]["claims_passed"], card["verification"]["claims_total"]),
             "- 全文：[PDF](%s)。" % (pdf_rel(paper, audits, out_dir) or "#"), "",
             "**客观转述（绑定受验 claim）**", ""]
    for claim in card["claims"]:
        if claim.get("verification_status") != "passed":
            continue
        pages = "、".join(str(e["pdf_page"]) for e in claim.get("evidence", []))
        lines.append("- %s（PDF p.%s；%s；%s）" % (
            claim["claim"], pages, claim["claim_type"], claim["claim_id"]))
    lines += ["", "**对本选题的价值**", ""]
    for item in card.get("topic_relevance", []):
        if item.get("verification_status") == "passed":
            lines.append("- %s（%s；依据 %s）" % (
                item["content"], item.get("relation_type"),
                "、".join(item.get("based_on_claims", []))))
    lines += ["", "**局限与使用警告**", ""]
    for item in card.get("limitations", []):
        if item.get("verification_status") == "passed":
            lines.append("- %s（依据 %s）" % (
                item["content"], "、".join(item.get("based_on_claims", []))))
    lines.append("")
    return "\n".join(lines)


def placeholder(paper, audits, out_dir):
    pid = paper["paper_id"]
    rel = pdf_rel(paper, audits, out_dir)
    return "\n".join([
        "### %s ｜ %s ｜ %s" % (pid, stars(paper), paper.get("title")),
        "- 作者/年份/出处：%s；%s；%s。" % (
            fmt_authors(paper), paper.get("year") or "年份待核", venue_line(paper)),
        "- 阅读层级：structured_skim/abstract_only（未做证据卡受验；不得作关键直接依据）。",
        ("- 全文：[PDF](%s)。" % rel) if rel else "- 全文：待获取。", "",
        "**客观转述（待撰写）**", "", "- （待撰写：基于速读包/摘要，标明页码与未读部分。）", "",
        "**对本选题的价值**", "", "- （待撰写，标明推断。）", "",
        "**局限与使用警告**", "", "- 未全文受验；关键论断须回原文页码核对。", ""])


def build_summary(papers, audits, verified, out_dir):
    path = os.path.join(out_dir, "文献摘要.md")
    preserved = old_sections(path)
    pdf_dirs = {os.path.dirname(a["pdf_path"]) for a in audits.values() if a.get("pdf_path")}
    prefix = (os.path.relpath(sorted(pdf_dirs)[0], out_dir) if pdf_dirs else "../02_全文PDF")
    lines = ["# 文献摘要（逐篇信息卡）", "",
             "> 深读卡由受验证据卡自动生成；速读/仅摘要卡保留人工撰写段落。",
             "> 客观转述与推断分离；未读部分如实标明。页码为 PDF 页序号，印刷页码另注。", ""]
    for paper in sorted(papers.values(), key=sort_key):
        pid = paper["paper_id"]
        if pid in verified:
            lines.append(deep_card(paper, verified[pid], audits, out_dir))
        elif pid in preserved:
            parts = preserved[pid].split("\n", 1)
            header = "### %s ｜ %s ｜ %s" % (pid, stars(paper), paper.get("title"))
            body = parts[1] if len(parts) > 1 else ""
            # 迁移目录后旧相对链接（PDF/…）统一改写为当前 PDF 目录相对路径。
            body = re.sub(r"\]\((?:\.\./)*PDF/", "](%s/" % prefix, body)
            lines.append(header + ("\n" + body if body else ""))
        else:
            lines.append(placeholder(paper, audits, out_dir))
        lines.append("---")
        lines.append("")
    open(path, "w", encoding="utf-8").write("\n".join(lines))
    return path


def build_guide(papers, audits, verified, out_dir):
    good = sum(1 for p in papers.values()
               if audits.get(p["paper_id"], {}).get("identity_status") == "verified")
    path = os.path.join(out_dir, "阅读指南.md")
    open(path, "w", encoding="utf-8").write("\n".join([
        "# 阅读指南", "",
        "本任务文件夹只分三层，您只需关注前两个：", "",
        "| 文件夹 | 内容 | 是否需要阅读 |",
        "|---|---|---|",
        "| `01_交付成果/` | 排序清单、逐篇摘要、综述矩阵、本指南 | **是，从这里开始** |",
        "| `02_全文PDF/` | 全部已核验原文，文件名 `Rxx_作者年份_短标题.pdf` | 按需查原文 |",
        "| `03_工作底稿/` | 台账、检索日志、提取文本、证据卡、复核与审计 | 否（过程留痕，供复核） |", "",
        "## 建议阅读顺序", "",
        "1. 《文献排序清单》：看分组、星级、可参考性级别与阅读层级，确定先读哪几篇（✅ 为已核验全文，「深读」为已受验精读）。",
        "2. 《文献摘要》：逐篇看「论文说了什么／对选题的价值／局限」，深读卡每条结论带 claim 编号与 PDF 页码。",
        "3. 《文献综述矩阵》：横向比较＋共识/分歧/缺口（均标推断与依据）。",
        "4. 需要核对原文时，按编号到 `02_全文PDF/` 打开对应 PDF，跳到摘要所注页码。", "",
        "## 编号与状态", "",
        "- `Rxx` 是稳定编号，清单/摘要/矩阵/PDF 文件名一一对应；调星不改编号。",
        "- 星级＝相关度（★★★★★ 核心必用 … ★ 边缘），不是论文质量排名。",
        "- ✅ 身份已核验 ｜ 🔗 有免费全文未下载 ｜ ⛔ 待获取或待核；⛔ 篇只给题录与获取路径，不作全文结论。",
        "- 页码默认 PDF 页序号；期刊印刷页码在摘要/证据卡中另注，二者不混用。", "",
        "## 本次规模", "",
        "- 台账 %d 篇；身份已核验 %d 篇；受验证据卡 %d 篇。" % (len(papers), good, len(verified)),
        "- 所有全文结论可回溯到 `03_工作底稿/verified/` 的引文与页码；未核验内容一律标明。", ""]))
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--papers", required=True)
    parser.add_argument("--audit", required=True)
    parser.add_argument("--verified-dir", required=True)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args()
    _, papers = paper_map(load_json(args.papers))
    audits = audit_map(load_json(args.audit))
    verified = load_verified(args.verified_dir)
    os.makedirs(args.out_dir, exist_ok=True)
    list_path = build_list(papers, audits, verified, args.out_dir)
    sum_path = build_summary(papers, audits, verified, args.out_dir)
    guide_path = build_guide(papers, audits, verified, args.out_dir)
    print("清单: %s\n摘要: %s\n指南: %s" % (list_path, sum_path, guide_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())