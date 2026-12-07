#!/usr/bin/env python3
"""只从已核验证据卡生成文献综述矩阵，并输出排除原因与综合观察硬校验。

用法：
    python3 build_matrix.py 03_工作底稿/papers.json 03_工作底稿/verified \
      03_工作底稿/text/pdf_audit.json 01_交付成果/文献综述矩阵.md \
      --audit 03_工作底稿/matrix_audit.json

本脚本不自动生成“学界共识/研究空白”，避免把样本观察夸大为领域结论。
"""
import argparse
import glob
import os
import re
import sys

from pipeline_common import (
    atomic_write_json,
    atomic_write_text,
    audit_file_freshness,
    audit_map,
    claim_sha256,
    is_non_preferred_version,
    json_sha256,
    load_json,
    normalize_text,
    pages_text_sha256,
    paper_map,
    paper_sort_key,
    printed_page_error,
    validate_paper_contract,
)

SYNTH_HEADER = "## 综合观察（推断）"
SYNTH_PLACEHOLDER = ("本脚本不自动生成“学界共识”“少数说”或“研究空白”。此类判断须按 "
                     "references/evidence.md 另行比较至少两条已核验 claim，并保留命题可比性、法域、时间和检索边界。")
SYNTHESIS_TYPES = {"consensus", "disagreement", "gap", "comparison", "other"}

# 使用 ASCII 边界断言（而非 \b），避免 Python 3 Unicode 模式下紧邻中文字符漏检！
CLAIM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_-])R\d+-C\d+(?![A-Za-z0-9_-])")
PAPER_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_-])R\d+(?![A-Za-z0-9_-])")


def markdown(value):
    return str(value or "").replace("|", "\\|").replace("\r", " ").replace("\n", "<br>")


def page_label(evidence, source_format="pdf", pagination_type="pdf_page"):
    p1 = evidence.get("pdf_page")
    p2 = evidence.get("pdf_page_end")
    if pagination_type == "virtual_section":
        # 非 PDF 可读版本：显式标注来源格式与虚拟段，绝不冒充原版页码
        fmt = str(source_format or "alt").upper()
        return ("%s 非原版分页-段%s–%s" % (fmt, p1, p2)) if p2 is not None else ("%s 非原版分页-段%s" % (fmt, p1))
    printed = evidence.get("printed_page")
    label = ("PDF p.%s–%s" % (p1, p2)) if p2 is not None else ("PDF p.%s" % p1)
    if printed not in (None, ""):
        label += "／印刷 p.%s" % printed
    return label


def _source_of(text_document):
    text_document = text_document or {}
    return (text_document.get("source_format") or "pdf",
            text_document.get("pagination_type") or "pdf_page")


def _evidence_text(item, pages):
    p1 = item.get("pdf_page")
    p2 = item.get("pdf_page_end")
    page1 = pages.get(p1)
    if not page1:
        return None
    if p2 is not None:
        page2 = pages.get(p2)
        if not page2 or int(p2) != int(p1) + 1:
            return None
        return (page1.get("text") or "") + "\n" + (page2.get("text") or "")
    return page1.get("text") or ""


def verify_again(analysis, audit):
    """矩阵与交付件生成前重算全部关键条件，不能只信任 passed 字样。"""
    fatal = []
    paper_id = analysis.get("paper_id")
    if not audit:
        return ["没有 PDF 身份审计记录"], None
    if audit.get("identity_status") == "manual_only_format":
        return ["CAJ 等仅供人工备读的格式，不进入自动核验矩阵"], None
    if audit.get("identity_status") != "verified" or audit.get("file_status") != "valid":
        fatal.append("全文身份未 verified 或文件无效")
    fresh, freshness_reason = audit_file_freshness(audit)
    if not fresh:
        fatal.append(freshness_reason)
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
    if (audit.get("extraction_quality") in ("garbled", "no_text")
            and text_document.get("text_source") != "visual_manual"):
        fatal.append("文本层不可用（garbled/no_text）且尚未完成 visual_manual 转录")
    if pages_text_sha256(text_document.get("pages", [])) != analysis.get("text_sha256"):
        fatal.append("当前文本内容哈希不匹配")
    if fatal:
        return fatal, None

    pages = {int(page["pdf_page"]): page for page in text_document.get("pages", [])}
    src_fmt, ptype = _source_of(text_document)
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
            txt = _evidence_text(item, pages)
            quote = item.get("quote", "")
            printed_err = printed_page_error(item, pages)
            if printed_err:
                claim_reasons.append(printed_err)
            if txt is None or not normalize_text(quote) or normalize_text(quote) not in normalize_text(txt):
                claim_reasons.append("引文无法在 %s 重定位" % page_label(item, src_fmt, ptype))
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
    paths = sorted(glob.glob(os.path.join(verified_dir, "*.analysis.json"))) if os.path.isdir(verified_dir) else []
    analysis_dir = os.path.join(os.path.dirname(os.path.abspath(verified_dir)), "analysis")
    for path in paths:
        analysis = load_json(path)
        paper_id = str(analysis.get("paper_id"))
        paper = papers.get(paper_id)
        if not paper:
            excluded.append({"paper_id": paper_id, "reasons": ["papers.json 无此编号"]})
            continue
        contract_errors = validate_paper_contract(paper)
        if contract_errors:
            excluded.append({"paper_id": paper_id,
                             "reasons": ["题录契约未通过：" + issue for issue in contract_errors]})
            continue
        if paper.get("metadata_status") != "metadata_verified":
            excluded.append({"paper_id": paper_id, "reasons": ["题录未核验"]})
            continue
        if is_non_preferred_version(paper):
            excluded.append({"paper_id": paper_id, "reasons": ["非首选版本（version_of/duplicate_of），避免重复计数"]})
            continue
        source_path = os.path.join(analysis_dir, os.path.basename(path))
        if not os.path.isfile(source_path):
            excluded.append({"paper_id": paper_id, "reasons": ["源证据卡不存在，旧 verified 卡已失效"]})
            continue
        source_analysis = load_json(source_path)
        if not analysis.get("analysis_sha256"):
            excluded.append({"paper_id": paper_id, "reasons": ["受验卡缺少源卡哈希，请重跑 validate"]})
            continue
        if analysis.get("analysis_sha256") != json_sha256(source_analysis):
            excluded.append({"paper_id": paper_id, "reasons": ["源证据卡已变化，旧 verified 卡已失效，请重跑 validate"]})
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
            "analysis": analysis,
            "claims": factual_claims,
            "relevance": relevance,
            "limitations": limitations,
            "warnings": checked["claim_warnings"],
            "coverage": analysis.get("coverage"),
            "source": _source_of(checked.get("text")),
        })
    included.sort(key=lambda row: paper_sort_key(row["paper"]))
    return topic, included, excluded


def render(topic, included, excluded, synthesis=None):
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
        src_fmt, ptype = row.get("source") or ("pdf", "pdf_page")
        facts = []
        for claim in row["claims"]:
            label = "作者观点" if claim["claim_type"] == "author_claim" else "他人观点/被评观点"
            locations = "；".join(page_label(item, src_fmt, ptype) for item in claim["evidence"])
            facts.append("[%s] **%s**：%s（%s）" %
                         (claim["claim_id"], label, claim["claim"], locations))
        relevance = ["[%s] %s" % (item["relation_type"], item["content"])
                     for item in row["relevance"]] or ["未形成已核验的选题价值判断"]
        limits = [item["content"] for item in row["limitations"]]
        coverage = row["coverage"] + ("；" + "；".join(limits) if limits else "")
        if ptype == "virtual_section":
            coverage += "；来源为 %s 可读版（非原版分页，引用页码须另核原刊）" % src_fmt.upper()
        if row["warnings"]:
            coverage += "；警告：" + "；".join(row["warnings"])
        lines.append("| %s %s | %s | %s | %s |" % (
            markdown(paper["paper_id"]), markdown(paper.get("title")),
            markdown("<br><br>".join(facts)), markdown("<br><br>".join(relevance)),
            markdown(coverage)))
    lines.extend(["", "## 原文证据索引", ""])
    for row in included:
        src_fmt, ptype = row.get("source") or ("pdf", "pdf_page")
        for claim in row["claims"]:
            lines.append("### %s｜%s" % (claim["claim_id"], row["paper"].get("title", "")))
            lines.append("")
            lines.append("**核验结论**：%s" % claim["claim"])
            lines.append("")
            for item in claim["evidence"]:
                lines.append("- %s：%s" % (page_label(item, src_fmt, ptype), item.get("quote", "")))
            lines.append("")
    lines.extend([SYNTH_HEADER, ""])
    if synthesis:
        for observation in synthesis:
            scope = ("；范围：" + observation["scope"]) if observation.get("scope") else ""
            lines.append("- [%s] %s（依据：%s%s）" % (
                observation["observation_type"], observation["content"],
                "、".join(observation["based_on_claims"]), scope))
            lines.append("")
    else:
        lines.extend([SYNTH_PLACEHOLDER, ""])
    lines.extend([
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


def _synthesis_units(body):
    """把旧版自由文本拆成逐条观察；中文句末无需空格也能识别未绑定句子。"""
    units = []
    for block in re.split(r"\n\s*\n", body.strip()):
        for line in block.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            for sentence in re.split(r"(?<=[。！？!?])|(?<=[.!?])\s+(?=[A-Z])", line):
                if sentence.strip():
                    units.append(sentence.strip())
    return units


def validate_synthesis_data(data, included):
    """结构化综合观察：每条观察单独绑定 claim，并校验共识/缺口的最低条件。"""
    observations = data.get("observations") if isinstance(data, dict) else None
    if not isinstance(observations, list):
        raise ValueError("synthesis.json 必须包含 observations 数组")
    claim_to_paper = {claim["claim_id"]: row["paper"]["paper_id"]
                      for row in included for claim in row["claims"]}
    normalized = []
    for index, item in enumerate(observations, 1):
        if not isinstance(item, dict):
            raise ValueError("综合观察第 %d 条不是 JSON 对象" % index)
        content = str(item.get("content") or "").strip()
        linked = item.get("based_on_claims")
        if not content:
            raise ValueError("综合观察第 %d 条 content 为空" % index)
        if not isinstance(linked, list) or not linked:
            raise ValueError("综合观察第 %d 条必须填写 based_on_claims" % index)
        if any(not isinstance(claim_id, str) or not claim_id.strip() for claim_id in linked):
            raise ValueError("综合观察第 %d 条 based_on_claims 必须全部为非空字符串" % index)
        unknown = sorted(set(linked) - set(claim_to_paper))
        if unknown:
            raise ValueError("综合观察第 %d 条引用未进入矩阵的 claim：%s" % (index, "、".join(unknown)))
        observation_type = item.get("observation_type") or "other"
        if observation_type not in SYNTHESIS_TYPES:
            raise ValueError("综合观察第 %d 条 observation_type 非法：%r" % (index, observation_type))
        if observation_type == "consensus" and len({claim_to_paper[cid] for cid in linked}) < 2:
            raise ValueError("综合观察第 %d 条标记为 consensus，但至少须绑定两篇文献" % index)
        scope = str(item.get("scope") or "").strip()
        if observation_type == "gap" and not scope:
            raise ValueError("综合观察第 %d 条标记为 gap，必须填写检索范围 scope" % index)
        normalized.append({"content": content, "based_on_claims": linked,
                           "observation_type": observation_type, "scope": scope})
    return normalized


def validate_synthesis(content, included, papers):
    """硬校验人工“综合观察”段的引用，防止推断段漂移或幻觉编号（兼容中文紧邻文本）。"""
    body = _section_body(content, SYNTH_HEADER)
    if body is None or not body.strip() or body.strip() == SYNTH_PLACEHOLDER.strip():
        return
    claim_tokens = set(CLAIM_TOKEN_RE.findall(body))
    if not claim_tokens:
        raise ValueError("综合观察（推断）未绑定任何已核验 claim ID，违反证据绑定铁律")
    valid_claims = {claim["claim_id"] for row in included for claim in row["claims"]}
    unknown_claims = sorted(claim_tokens - valid_claims)
    if unknown_claims:
        raise ValueError("综合观察引用了未进入本次矩阵的 claim：%s" % "、".join(unknown_claims))
    for index, unit in enumerate(_synthesis_units(body), 1):
        if not CLAIM_TOKEN_RE.search(unit):
            raise ValueError("综合观察第 %d 个句子/条目未绑定 claim：%s" % (index, unit[:80]))
    paper_tokens = set(PAPER_TOKEN_RE.findall(body))
    unknown_papers = sorted(paper_tokens - set(papers))
    if unknown_papers:
        raise ValueError("综合观察引用了台账不存在的编号：%s" % "、".join(unknown_papers))


def run_build_matrix(papers_path, verified_dir, pdf_audit_path, output_path, audit_out_path):
    papers_data = load_json(papers_path)
    audit_data = load_json(pdf_audit_path)
    topic, included, excluded = build(papers_data, verified_dir, audit_data)
    _, papers = paper_map(papers_data)
    synthesis_path = os.path.join(os.path.dirname(os.path.abspath(audit_out_path)), "synthesis.json")
    synthesis_exists = os.path.isfile(synthesis_path)
    structured = []
    try:
        if synthesis_exists:
            structured = validate_synthesis_data(load_json(synthesis_path), included)
        content = render(topic, included, excluded, synthesis=structured if synthesis_exists else None)
        if not synthesis_exists and os.path.isfile(output_path):
            with open(output_path, encoding="utf-8") as handle:
                content = preserve_synthesis(handle.read(), content)
        if not synthesis_exists:
            validate_synthesis(content, included, papers)
    except (OSError, ValueError) as exc:
        print("矩阵拒写：%s" % exc, file=sys.stderr)
        return 2, included, excluded
    atomic_write_text(output_path, content)
    audit = {
        "included_count": len(included),
        "excluded_count": len(excluded),
        "synthesis_mode": "structured" if synthesis_exists else "legacy_markdown",
        "synthesis_observations": len(structured),
        "included": [{
            "paper_id": row["paper"]["paper_id"],
            "claim_ids": [claim["claim_id"] for claim in row["claims"]],
            "warnings": row["warnings"],
        } for row in included],
        "excluded": excluded,
    }
    atomic_write_json(audit_out_path, audit)
    print("矩阵收录 %d 篇，排除 %d 份证据卡；%s" %
          (len(included), len(excluded), output_path))
    return 0, included, excluded


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("papers")
    parser.add_argument("verified_dir")
    parser.add_argument("pdf_audit")
    parser.add_argument("output")
    parser.add_argument("--audit", required=True)
    args = parser.parse_args(argv)
    code, _, _ = run_build_matrix(args.papers, args.verified_dir, args.pdf_audit,
                                  args.output, args.audit)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
