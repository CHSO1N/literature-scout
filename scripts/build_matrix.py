#!/usr/bin/env python3
"""只从已核验证据卡生成文献综述矩阵，并输出排除原因。

用法：
    python3 build_matrix.py papers.json verified text/pdf_audit.json \
      文献综述矩阵.md --audit matrix_audit.json

本脚本不自动生成“学界共识/研究空白”，避免把样本观察夸大为领域结论。
"""
import argparse
import glob
import os
import re
import sys

from pipeline_common import (atomic_write_json, claim_sha256, load_json,
                             normalize_text, pages_text_sha256)

SYNTH_HEADER = "## 综合观察（推断）"
SYNTH_PLACEHOLDER = ("本脚本不自动生成“学界共识”“少数说”或“研究空白”。此类判断须按 "
                     "references/evidence.md 另行比较至少两条已核验 claim，并保留命题可比性、法域、时间和检索边界。")


def markdown(value):
    return str(value or "").replace("|", "\\|").replace("\r", " ").replace("\n", "<br>")


def paper_map(data):
    papers = data.get("papers", []) if isinstance(data, dict) else data
    result = {}
    for paper in papers:
        paper_id = str(paper["paper_id"])
        if paper_id in result:
            raise ValueError("papers.json 中 paper_id 重复：%s" % paper_id)
        result[paper_id] = paper
    return data.get("topic", "") if isinstance(data, dict) else "", result


def audit_map(data):
    results = data.get("results", []) if isinstance(data, dict) else data
    result = {}
    for item in results:
        paper_id = str(item.get("paper_id"))
        if paper_id in result:
            raise ValueError("pdf_audit.json 中 paper_id 重复：%s" % paper_id)
        result[paper_id] = item
    return result


def page_label(evidence):
    printed = evidence.get("printed_page")
    label = "PDF p.%s" % evidence.get("pdf_page")
    if printed not in (None, ""):
        label += "／印刷 p.%s" % printed
    return label


def verify_again(analysis, audit):
    """矩阵生成前重算关键条件，不能只信任 passed 字样。

    文件/覆盖问题是 fatal；个别 claim 失败只隔离该 claim。
    """
    fatal = []
    paper_id = analysis.get("paper_id")
    if not audit:
        return ["没有 PDF 身份审计记录"], None
    if audit.get("identity_status") != "verified":
        fatal.append("PDF 身份未 verified")
    if analysis.get("pdf_sha256") != audit.get("pdf_sha256"):
        fatal.append("PDF SHA-256 与身份审计不一致")
    if analysis.get("text_sha256") != audit.get("text_sha256"):
        fatal.append("文本 SHA-256 与身份审计不一致")
    if analysis.get("coverage") != "targeted_fulltext" or not analysis.get("core_matrix_eligible"):
        fatal.append("阅读覆盖不是 targeted_fulltext")
    if analysis.get("verification", {}).get("review_mode") != "isolated":
        fatal.append("缺少 isolated 独立复核标记")
    text_path = audit.get("text_path")
    if not text_path or not os.path.isfile(text_path):
        fatal.append("带页码文本不存在")
        return fatal, None
    text_document = load_json(text_path)
    if text_document.get("paper_id") != paper_id:
        fatal.append("文本 paper_id 不一致")
    if pages_text_sha256(text_document.get("pages", [])) != analysis.get("text_sha256"):
        fatal.append("当前文本内容哈希不匹配")
    if fatal:
        return fatal, None
    pages = {page["pdf_page"]: page for page in text_document.get("pages", [])}
    included_claims = []
    claim_warnings = []
    for claim in analysis.get("claims", []):
        if claim.get("verification_status") != "passed":
            continue
        claim_reasons = []
        claim_id = str(claim.get("claim_id") or "")
        if not claim_id.startswith(str(paper_id) + "-"):
            claim_reasons.append("claim_id 与 paper_id 不一致")
        if claim.get("claim_sha256") != claim_sha256(claim):
            claim_reasons.append("claim 哈希不匹配")
        if claim.get("review_result") != "supported":
            claim_reasons.append("没有 supported 独立复核")
        evidence = claim.get("evidence") or []
        if not evidence:
            claim_reasons.append("没有原文证据")
        for item in evidence:
            page = pages.get(item.get("pdf_page"))
            if not page or normalize_text(item.get("quote", "")) not in normalize_text(page.get("text", "")):
                claim_reasons.append("引文无法在 PDF p.%s 重定位" % item.get("pdf_page"))
        if claim_reasons:
            claim_warnings.append("%s：%s" % (claim.get("claim_id"), "；".join(claim_reasons)))
        else:
            included_claims.append(claim)
    return [], {"claims": included_claims, "text": text_document,
                "claim_warnings": claim_warnings}


def build(papers_data, verified_dir, audit_data):
    topic, papers = paper_map(papers_data)
    audits = audit_map(audit_data)
    included = []
    excluded = []
    paths = sorted(glob.glob(os.path.join(verified_dir, "*.analysis.json")))
    for path in paths:
        analysis = load_json(path)
        paper_id = str(analysis.get("paper_id"))
        paper = papers.get(paper_id)
        if not paper:
            excluded.append({"paper_id": paper_id, "reasons": ["papers.json 无此编号"]})
            continue
        if paper.get("metadata_status") != "metadata_verified":
            excluded.append({"paper_id": paper_id, "reasons": ["题录未核验"]})
            continue
        if paper.get("duplicate_of") or paper.get("is_preferred_version") is False:
            excluded.append({"paper_id": paper_id, "reasons": ["非首选版本，避免重复计数"]})
            continue
        reasons, checked = verify_again(analysis, audits.get(paper_id))
        if reasons:
            excluded.append({"paper_id": paper_id, "reasons": reasons})
            continue
        if not checked or not checked["claims"]:
            excluded.append({"paper_id": paper_id, "reasons": ["没有可进入矩阵的已核验 claim"]})
            continue
        factual_claims = [claim for claim in checked["claims"]
                          if claim.get("claim_type") in ("author_claim", "others_view")]
        if not factual_claims:
            excluded.append({"paper_id": paper_id, "reasons": ["只有推断，没有文献事实"]})
            continue
        passed_ids = {claim["claim_id"] for claim in factual_claims}
        relevance = []
        for item in analysis.get("topic_relevance", []):
            linked = set(item.get("based_on_claims") or [])
            if item.get("verification_status") == "passed" and linked and linked <= passed_ids:
                relevance.append(item)
        limitations = []
        for item in analysis.get("limitations", []):
            linked = set(item.get("based_on_claims") or [])
            if item.get("verification_status") == "passed" and linked and linked <= passed_ids:
                limitations.append(item)
        included.append({
            "paper": paper,
            "claims": factual_claims,
            "relevance": relevance,
            "limitations": limitations,
            "warnings": checked["claim_warnings"],
            "coverage": analysis.get("coverage"),
        })
    included.sort(key=lambda row: (
        -int(row["paper"].get("relevance_stars") or 0),
        str(row["paper"].get("authority_level") or "Z"),
        -int(row["paper"].get("year") or 0),
        row["paper"]["paper_id"],
    ))
    return topic, included, excluded


def render(topic, included, excluded):
    lines = [
        "# 文献综述矩阵" + ("：" + topic if topic else ""),
        "",
        "> 本矩阵由程序仅从身份已核验、引文可定位且独立语义复核通过的 claim 生成。",
        "> “对选题的价值”是 AI 推断，不是论文原意。Rxx 为稳定编号。",
        "",
        "## 单篇证据矩阵",
        "",
        "| 编号 | 文献事实（已核验） | 对选题的价值（AI 推断） | 覆盖与限制 |",
        "|---|---|---|---|",
    ]
    if not included:
        lines.append("| — | 尚无通过全部验收的文献事实 | — | 不得用未核验内容填充 |")
    for row in included:
        paper = row["paper"]
        facts = []
        for claim in row["claims"]:
            label = "作者观点" if claim["claim_type"] == "author_claim" else "他人观点/被评观点"
            locations = "；".join(page_label(item) for item in claim["evidence"])
            facts.append("[%s] **%s**：%s（%s）" %
                         (claim["claim_id"], label, claim["claim"], locations))
        relevance = ["[%s] %s" % (item["relation_type"], item["content"])
                     for item in row["relevance"]] or ["未形成已核验的选题价值判断"]
        limits = [item["content"] for item in row["limitations"]]
        coverage = row["coverage"] + ("；" + "；".join(limits) if limits else "")
        if row["warnings"]:
            coverage += "；警告：" + "；".join(row["warnings"])
        lines.append("| %s %s | %s | %s | %s |" % (
            markdown(paper["paper_id"]), markdown(paper.get("title")),
            markdown("<br><br>".join(facts)), markdown("<br><br>".join(relevance)),
            markdown(coverage)))
    lines.extend(["", "## 原文证据索引", ""])
    for row in included:
        for claim in row["claims"]:
            lines.append("### %s｜%s" % (claim["claim_id"], row["paper"].get("title", "")))
            lines.append("")
            lines.append("**核验结论**：%s" % claim["claim"])
            lines.append("")
            for item in claim["evidence"]:
                lines.append("- %s：%s" % (page_label(item), item.get("quote", "")))
            lines.append("")
    lines.extend([
        SYNTH_HEADER,
        "",
        SYNTH_PLACEHOLDER,
        "",
        "## 未进入矩阵的记录",
        "",
    ])
    if not excluded:
        lines.append("无。")
    else:
        for item in excluded:
            lines.append("- %s：%s" % (item["paper_id"], "；".join(item["reasons"])))
    lines.append("")
    return "\n".join(lines)


def _section_body(content, header):
    idx = content.find(header)
    if idx < 0:
        return None
    start = idx + len(header)
    nxt = content.find("\n## ", start)
    end = nxt if nxt >= 0 else len(content)
    return content[start:end]


def preserve_synthesis(old_content, new_content):
    """重跑矩阵时保留人工撰写的“综合观察”段，不被模板占位符覆盖。"""
    old_body = _section_body(old_content, SYNTH_HEADER)
    new_body = _section_body(new_content, SYNTH_HEADER)
    if old_body is None or new_body is None:
        return new_content
    if old_body.strip() and old_body.strip() != SYNTH_PLACEHOLDER.strip():
        return new_content.replace(SYNTH_HEADER + new_body,
                                   SYNTH_HEADER + old_body, 1)
    return new_content


def validate_synthesis(content, included, papers):
    """硬校验人工“综合观察”段的引用，防止推断段漂移或幻觉编号。

    规则：非占位的综合观察必须绑定至少一个已核验 claim；出现的每个
    claim ID 必须属于本次矩阵收录集合；每个裸 Rxx 必须存在于台账。
    违例抛 ValueError，调用方拒写输出与审计。
    """
    body = _section_body(content, SYNTH_HEADER)
    if body is None or not body.strip() or body.strip() == SYNTH_PLACEHOLDER.strip():
        return
    claim_tokens = set(re.findall(r"\bR\d+-C\d+\b", body))
    if not claim_tokens:
        raise ValueError("综合观察（推断）未绑定任何已核验 claim ID，违反证据绑定铁律")
    valid_claims = {claim["claim_id"] for row in included for claim in row["claims"]}
    unknown_claims = sorted(claim_tokens - valid_claims)
    if unknown_claims:
        raise ValueError("综合观察引用了未进入本次矩阵的 claim：%s" % "、".join(unknown_claims))
    paper_tokens = set(re.findall(r"\bR\d+\b", body))
    unknown_papers = sorted(paper_tokens - set(papers))
    if unknown_papers:
        raise ValueError("综合观察引用了台账不存在的编号：%s" % "、".join(unknown_papers))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("papers")
    parser.add_argument("verified_dir")
    parser.add_argument("pdf_audit")
    parser.add_argument("output")
    parser.add_argument("--audit", required=True)
    args = parser.parse_args()
    papers_data = load_json(args.papers)
    topic, included, excluded = build(papers_data, args.verified_dir,
                                      load_json(args.pdf_audit))
    _, papers = paper_map(papers_data)
    content = render(topic, included, excluded)
    if os.path.isfile(args.output):
        with open(args.output, encoding="utf-8") as handle:
            content = preserve_synthesis(handle.read(), content)
    try:
        validate_synthesis(content, included, papers)
    except ValueError as exc:
        print("矩阵拒写：%s" % exc, file=sys.stderr)
        return 2
    temporary = args.output + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(content)
    os.replace(temporary, args.output)
    audit = {
        "included_count": len(included),
        "excluded_count": len(excluded),
        "included": [{
            "paper_id": row["paper"]["paper_id"],
            "claim_ids": [claim["claim_id"] for claim in row["claims"]],
            "warnings": row["warnings"],
        } for row in included],
        "excluded": excluded,
    }
    atomic_write_json(args.audit, audit)
    print("矩阵收录 %d 篇，排除 %d 份证据卡；%s" %
          (len(included), len(excluded), args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
