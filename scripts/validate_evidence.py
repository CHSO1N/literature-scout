#!/usr/bin/env python3
"""校验单篇证据卡、原文页码和独立语义复核。

先生成复核请求（含 claim_sha256）：
    python3 validate_evidence.py analysis/R01.analysis.json text/R01.pages.json

一键生成隔离复核模板（复核者只填 result/note，哈希已预填）：
    python3 validate_evidence.py analysis/R01.analysis.json text/R01.pages.json \
      --skeleton reviews/R01.review.json

独立复核后生成受验证据卡：
    python3 validate_evidence.py analysis/R01.analysis.json text/R01.pages.json \
      --reviews reviews/R01.review.json --output verified/R01.analysis.json

引文错页自动定位：引文不在声明页时，脚本会全篇搜索并提示实际页码，
避免阅读者靠行偏移猜页码反复返工。
"""
import argparse
import copy
import json
import os
import sys

from pipeline_common import (atomic_write_json, claim_sha256, load_json,
                             normalize_text, pages_text_sha256)

CLAIM_TYPES = {"author_claim", "others_view", "reviewer_inference"}
RELATION_TYPES = {"support", "challenge", "method", "material", "background", "gap", "none"}
REVIEW_RESULTS = {"supported", "contradicted", "insufficient", "unclear"}
COVERAGE = {"abstract_only", "structured_skim", "targeted_fulltext"}


def check_analysis(analysis, text_document):
    errors = []
    paper_id = analysis.get("paper_id")
    if paper_id != text_document.get("paper_id"):
        errors.append("analysis 与文本的 paper_id 不一致")
    if analysis.get("pdf_sha256") != text_document.get("pdf_sha256"):
        errors.append("pdf_sha256 与提取文本不一致")
    actual_text_hash = pages_text_sha256(text_document.get("pages", []))
    if actual_text_hash != text_document.get("text_sha256"):
        errors.append("文本文件自身的 text_sha256 校验失败")
    if analysis.get("text_sha256") != actual_text_hash:
        errors.append("analysis 的 text_sha256 与当前文本不一致")
    if analysis.get("coverage") not in COVERAGE:
        errors.append("coverage 缺失或非法")
    if not isinstance(analysis.get("claims"), list) or not analysis["claims"]:
        errors.append("至少需要一个 claim")
    return errors


def locate_quote(quote, pages_by_number):
    """全篇搜索引文，返回命中页码列表（用于错页提示）。"""
    target = normalize_text(quote)
    if not target:
        return []
    return [number for number, page in pages_by_number.items()
            if target in normalize_text(page.get("text") or "")]


def validate_claim(claim, paper_id, pages_by_number):
    errors = []
    claim_id = claim.get("claim_id", "")
    if not claim_id or not claim_id.startswith(paper_id + "-"):
        errors.append("claim_id 必须以论文编号开头")
    if claim.get("claim_type") not in CLAIM_TYPES:
        errors.append("claim_type 非法")
    if not (claim.get("claim") or "").strip():
        errors.append("claim 文字为空")
    evidence = claim.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        errors.append("claim 至少绑定一条原文证据")
        return errors
    for item in evidence:
        page_number = item.get("pdf_page")
        quote = item.get("quote") or ""
        if page_number not in pages_by_number:
            errors.append("PDF 页码不存在：%r" % page_number)
            continue
        if not quote.strip():
            errors.append("PDF p.%s 的引文为空" % page_number)
            continue
        page_text = pages_by_number[page_number].get("text") or ""
        if normalize_text(quote) not in normalize_text(page_text):
            hits = locate_quote(quote, pages_by_number)
            if hits:
                errors.append("引文未在 PDF p.%s 逐字定位；实际见于 p.%s（请改页码）"
                              % (page_number, "、p.".join(str(h) for h in hits)))
            else:
                errors.append("引文未在 PDF p.%s 逐字定位（全篇亦无匹配，核对转录/清洗）"
                              % page_number)
    return errors


def review_map(reviews, paper_id):
    if not reviews:
        return {}, ["未提供独立语义复核"]
    if reviews.get("paper_id") != paper_id:
        return {}, ["复核文件 paper_id 不一致"]
    if reviews.get("review_mode") != "isolated":
        return {}, ["review_mode 必须为 isolated"]
    mapping = {}
    errors = []
    for review in reviews.get("reviews", []):
        claim_id = review.get("claim_id")
        if claim_id in mapping:
            errors.append("复核中 claim_id 重复：%s" % claim_id)
            continue
        if review.get("result") not in REVIEW_RESULTS:
            errors.append("复核结果非法或未填：%s" % claim_id)
            continue
        mapping[claim_id] = review
    return mapping, errors


def validate_linked_sections(analysis, passed_claim_ids, all_claim_ids):
    sections = {"topic_relevance": [], "limitations": []}
    for section_name in sections:
        for item in analysis.get(section_name, []) or []:
            linked = item.get("based_on_claims") or []
            reasons = []
            if not linked:
                reasons.append("必须引用 based_on_claims")
            if any(claim_id not in all_claim_ids for claim_id in linked):
                reasons.append("包含不存在的 claim_id")
            if any(claim_id not in passed_claim_ids for claim_id in linked):
                reasons.append("引用的 claim 尚未全部通过复核")
            if section_name == "topic_relevance" and item.get("relation_type") not in RELATION_TYPES:
                reasons.append("relation_type 非法")
            if not (item.get("content") or "").strip():
                reasons.append("content 为空")
            output = copy.deepcopy(item)
            output["verification_status"] = "passed" if not reasons else "failed"
            output["verification_reasons"] = reasons
            sections[section_name].append(output)
    return sections


def run_validation(analysis, text_document, reviews=None):
    file_errors = check_analysis(analysis, text_document)
    if file_errors:
        return None, file_errors, []
    paper_id = analysis["paper_id"]
    pages = {page["pdf_page"]: page for page in text_document["pages"]}
    reviews_by_id, review_errors = review_map(reviews, paper_id)
    seen_ids = set()
    claims = []
    requests = []
    for original in analysis["claims"]:
        claim = copy.deepcopy(original)
        claim_id = claim.get("claim_id", "")
        errors = []
        if claim_id in seen_ids:
            errors.append("claim_id 重复")
        seen_ids.add(claim_id)
        errors.extend(validate_claim(claim, paper_id, pages))
        digest = claim_sha256(claim)
        claim["claim_sha256"] = digest
        review = reviews_by_id.get(claim_id)
        if not reviews:
            errors.append("待独立语义复核")
        elif not review:
            errors.append("缺少独立复核记录")
        else:
            if review.get("claim_sha256") != digest:
                errors.append("复核后的 claim/证据已变化，claim_sha256 不匹配")
            if review.get("result") != "supported":
                errors.append("语义复核未支持：%s" % review.get("result"))
        claim["verification_status"] = "passed" if not errors else "failed"
        claim["verification_reasons"] = errors
        if review:
            claim["review_result"] = review.get("result")
            claim["review_note"] = review.get("note", "")
        claims.append(claim)
        requests.append({
            "paper_id": paper_id,
            "claim_id": claim_id,
            "claim_sha256": digest,
            "claim_type": claim.get("claim_type"),
            "claim": claim.get("claim"),
            "evidence": claim.get("evidence"),
        })
    passed = {claim["claim_id"] for claim in claims if claim["verification_status"] == "passed"}
    all_ids = {claim["claim_id"] for claim in claims}
    linked = validate_linked_sections(analysis, passed, all_ids)
    output = {
        "paper_id": paper_id,
        "pdf_sha256": analysis["pdf_sha256"],
        "text_sha256": analysis["text_sha256"],
        "coverage": analysis["coverage"],
        "core_matrix_eligible": analysis["coverage"] == "targeted_fulltext",
        "claims": claims,
        "topic_relevance": linked["topic_relevance"],
        "limitations": linked["limitations"],
        "verification": {
            "claims_total": len(claims),
            "claims_passed": len(passed),
            "claims_failed": len(claims) - len(passed),
            "review_mode": reviews.get("review_mode") if reviews else None,
        },
    }
    return output, review_errors, requests


def write_skeleton(path, paper_id, requests):
    """隔离复核模板：只含题录编号、claim、引文与预填哈希；result 留空待复核者填写。"""
    skeleton = {
        "paper_id": paper_id,
        "review_mode": "isolated",
        "reviews": [{
            "claim_id": r["claim_id"],
            "claim_sha256": r["claim_sha256"],
            "result": None,
            "note": "",
            "claim": r["claim"],
            "evidence": r["evidence"],
        } for r in requests],
    }
    atomic_write_json(path, skeleton)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis")
    parser.add_argument("text")
    parser.add_argument("--reviews")
    parser.add_argument("--output")
    parser.add_argument("--skeleton", help="生成隔离复核模板（result 待填）")
    args = parser.parse_args()
    analysis = load_json(args.analysis)
    text_document = load_json(args.text)
    reviews = load_json(args.reviews) if args.reviews else None
    output, errors, requests = run_validation(analysis, text_document, reviews)
    if output is None:
        for error in errors:
            print("ERROR:", error, file=sys.stderr)
        return 2
    if args.skeleton:
        write_skeleton(args.skeleton, analysis["paper_id"], requests)
        print("复核模板: %s（复核者仅填 result/note）" % os.path.abspath(args.skeleton))
    if not args.reviews:
        print(json.dumps({"review_requests": requests, "warnings": errors},
                         ensure_ascii=False, indent=2))
        return 0 if args.skeleton else 1
    for error in errors:
        print("ERROR:", error, file=sys.stderr)
    if args.output:
        atomic_write_json(args.output, output)
    failed = output["verification"]["claims_failed"]
    print("%s: %d/%d claims 通过；%d 个未通过%s" %
          (output["paper_id"], output["verification"]["claims_passed"],
           output["verification"]["claims_total"], failed,
           "；已写 " + os.path.abspath(args.output) if args.output else ""))
    return 1 if failed or errors else 0


if __name__ == "__main__":
    sys.exit(main())