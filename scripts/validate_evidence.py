#!/usr/bin/env python3
"""校验单篇或批量证据卡、原文页码（支持相邻跨页）和独立语义复核。

单卡预检＋一键生成隔离复核模板及上下文包（错页/定位失败直接拒绝生成）：
    python3 validate_evidence.py 03_工作底稿/analysis/R01.analysis.json \
      03_工作底稿/text/R01.pages.json --skeleton 03_工作底稿/reviews/R01.review.json

单卡独立复核后生成受验证据卡：
    python3 validate_evidence.py 03_工作底稿/analysis/R01.analysis.json \
      03_工作底稿/text/R01.pages.json --reviews 03_工作底稿/reviews/R01.review.json \
      --output 03_工作底稿/verified/R01.analysis.json

批量模式（一次处理整个 analysis/ 目录）：
    python3 validate_evidence.py --batch --analysis-dir 03_工作底稿/analysis \
      --text-dir 03_工作底稿/text --skeleton-dir 03_工作底稿/reviews
    python3 validate_evidence.py --batch --analysis-dir 03_工作底稿/analysis \
      --text-dir 03_工作底稿/text --reviews-dir 03_工作底稿/reviews \
      --output-dir 03_工作底稿/verified
"""
import argparse
import copy
import glob
import os
import re
import sys

from pipeline_common import (
    CLAIM_TYPES,
    COVERAGE_LEVELS,
    RELATION_TYPES,
    REVIEW_RESULTS,
    atomic_write_json,
    atomic_write_text,
    claim_sha256,
    clean_controls,
    format_readable_text,
    json_sha256,
    load_json,
    location_label,
    normalize_text,
    normalize_with_offsets,
    pages_text_sha256,
    printed_page_error,
)

DEFAULT_MIN_QUOTE_LEN = 4
DEFAULT_MIN_CLAIM_QUOTE_TOTAL = 8
CONTEXT_WINDOW = 350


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
    if analysis.get("coverage") not in COVERAGE_LEVELS:
        errors.append("coverage 缺失或非法")
    if not isinstance(analysis.get("claims"), list) or not analysis["claims"]:
        errors.append("至少需要一个 claim")
    return errors


def _evidence_page_text(item, pages_by_number):
    p1 = item.get("pdf_page")
    p2 = item.get("pdf_page_end")
    if p1 not in pages_by_number:
        return None, "页码/段号不存在：%r（pdf_page 须为 pages.json 中的序号）" % p1
    if p2 is not None:
        if p2 not in pages_by_number:
            return None, "pdf_page_end 不存在：%r" % p2
        if int(p2) != int(p1) + 1:
            return None, "跨页引文仅允许连续相邻两页（pdf_page_end 须为 pdf_page + 1）"
        text = ((pages_by_number[p1].get("text") or "")
                + "\n"
                + (pages_by_number[p2].get("text") or ""))
        return text, None
    return pages_by_number[p1].get("text") or "", None


def locate_quote(quote, pages_by_number, norm_cache=None):
    """全篇搜索引文，返回 (单页命中列表, 相邻跨页命中列表)。"""
    target = normalize_text(quote)
    if not target:
        return [], []
    ordered = sorted(pages_by_number)
    cache = norm_cache if norm_cache is not None else {}

    def _norm(n):
        if n not in cache:
            cache[n] = normalize_text(pages_by_number[n].get("text") or "")
        return cache[n]

    single = [n for n in ordered if target in _norm(n)]
    if single:
        return single, []
    cross = []
    for idx in range(len(ordered) - 1):
        n1, n2 = ordered[idx], ordered[idx + 1]
        if n2 != n1 + 1:
            continue
        if target in (_norm(n1) + _norm(n2)):
            cross.append((n1, n2))
    return [], cross


def validate_claim(claim, paper_id, pages_by_number, min_quote_len=DEFAULT_MIN_QUOTE_LEN, norm_cache=None):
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
    cache = norm_cache if norm_cache is not None else {}

    def _norm_page(n):
        if n not in cache:
            cache[n] = normalize_text(pages_by_number[n].get("text") or "")
        return cache[n]

    total_norm_len = 0
    for item in evidence:
        page_number = item.get("pdf_page")
        page_end = item.get("pdf_page_end")
        page_desc = ("p.%s–%s" % (page_number, page_end)) if page_end is not None else ("p.%s" % page_number)
        quote = item.get("quote") or ""
        page_text, page_err = _evidence_page_text(item, pages_by_number)
        if page_err:
            errors.append(page_err)
            continue
        printed_err = printed_page_error(item, pages_by_number)
        if printed_err:
            errors.append("%s 的 %s" % (page_desc, printed_err))
        norm_quote = normalize_text(quote)
        if not norm_quote:
            errors.append("%s 的引文为空" % page_desc)
            continue
        total_norm_len += len(norm_quote)
        if min_quote_len and len(norm_quote) < min_quote_len:
            errors.append("%s 的引文过短（规范化后仅 %d 字符，须 ≥%d）"
                          % (page_desc, len(norm_quote), min_quote_len))
            continue
        target_norm = (_norm_page(page_number) + _norm_page(page_end)) if page_end is not None else _norm_page(page_number)
        if norm_quote not in target_norm:
            single, cross = locate_quote(quote, pages_by_number, norm_cache=cache)
            if single:
                errors.append("引文未在 %s 逐字定位；实际见于 p.%s（请改页码）"
                              % (page_desc, "、p.".join(str(h) for h in single)))
            elif cross:
                pairs = "、".join("p.%s–%s" % pair for pair in cross)
                errors.append("引文未在 %s 逐字定位；实际跨页见于 %s（请补 pdf_page_end）"
                              % (page_desc, pairs))
            else:
                errors.append("引文未在 %s 逐字定位（全篇亦无匹配，核对转录/清洗/繁简）"
                              % page_desc)
    min_total = max(DEFAULT_MIN_CLAIM_QUOTE_TOTAL, min_quote_len or 0)
    if min_quote_len and total_norm_len < min_total and not errors:
        errors.append("该 claim 合并引文过短（规范化后共 %d 字符，须 ≥%d）"
                      % (total_norm_len, min_total))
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


def _extract_quote_context(quote, raw_page_text, window=CONTEXT_WINDOW):
    """在清洗后的原文页中定位引文并截取前后 ±window 字符，防断章取义（单遍 CJK 快速偏移映射）。"""
    cleaned = clean_controls(raw_page_text or "")
    if not cleaned:
        return ""
    norm_page, orig_indices = normalize_with_offsets(cleaned)
    norm_quote = normalize_text(quote)
    pos = norm_page.find(norm_quote)
    if pos < 0 or not orig_indices:
        return re.sub(r"\s+", " ", format_readable_text(cleaned[:window * 2])).strip()
    start_orig = orig_indices[pos]
    end_pos = min(len(orig_indices) - 1, pos + len(norm_quote) - 1)
    end_orig = orig_indices[end_pos] + 1
    win_start = max(0, start_orig - window)
    win_end = min(len(cleaned), end_orig + window)
    prefix = "…" if win_start > 0 else ""
    suffix = "…" if win_end < len(cleaned) else ""
    snippet = format_readable_text(cleaned[win_start:win_end])
    snippet = re.sub(r"[ \t]+", " ", snippet).strip()
    return prefix + snippet + suffix


def run_validation(analysis, text_document, reviews=None, min_quote_len=DEFAULT_MIN_QUOTE_LEN):
    file_errors = check_analysis(analysis, text_document)
    if file_errors:
        return None, file_errors, [], []
    paper_id = analysis["paper_id"]
    pages = {int(page["pdf_page"]): page for page in text_document["pages"]}
    src_fmt = text_document.get("source_format") or "pdf"
    ptype = text_document.get("pagination_type") or "pdf_page"
    reviews_by_id, review_errors = review_map(reviews, paper_id)
    seen_ids = set()
    claims = []
    requests = []
    precheck_errors = []
    norm_cache = {}
    for original in analysis["claims"]:
        claim = copy.deepcopy(original)
        claim_id = claim.get("claim_id", "")
        local_errors = []
        if claim_id in seen_ids:
            local_errors.append("claim_id 重复")
        seen_ids.add(claim_id)
        local_errors.extend(validate_claim(claim, paper_id, pages, min_quote_len=min_quote_len,
                                           norm_cache=norm_cache))
        if local_errors:
            precheck_errors.append("%s: %s" % (claim_id or "<无ID>", "；".join(local_errors)))

        errors = list(local_errors)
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

        contexts = []
        for ev in (claim.get("evidence") or []):
            page_text, err = _evidence_page_text(ev, pages)
            if err or page_text is None:
                continue
            p_label = location_label(pages[int(ev["pdf_page"])], src_fmt, ptype)
            if ev.get("pdf_page_end") is not None:
                p_label += " → %s" % location_label(pages[int(ev["pdf_page_end"])], src_fmt, ptype)
            contexts.append({
                "page": p_label,
                "quote": ev.get("quote", ""),
                "context": _extract_quote_context(ev.get("quote", ""), page_text),
            })
        requests.append({
            "paper_id": paper_id,
            "claim_id": claim_id,
            "claim_sha256": digest,
            "claim_type": claim.get("claim_type"),
            "original_source": claim.get("original_source"),
            "claim": claim.get("claim"),
            "evidence": claim.get("evidence"),
            "contexts": contexts,
        })

    passed = {claim["claim_id"] for claim in claims if claim["verification_status"] == "passed"}
    all_ids = {claim["claim_id"] for claim in claims}
    linked = validate_linked_sections(analysis, passed, all_ids)
    output = {
        "paper_id": paper_id,
        "analysis_sha256": json_sha256(analysis),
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
    return output, review_errors, requests, precheck_errors


def _load_previous_reviews(path, paper_id):
    """读取已有复核文件，返回 {claim_id: review}；不存在/不匹配时返回空。"""
    if not path or not os.path.isfile(path):
        return {}
    try:
        data = load_json(path)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("paper_id") not in (None, paper_id):
        return {}
    return {str(r.get("claim_id")): r for r in data.get("reviews") or [] if isinstance(r, dict)}


def write_skeleton(path, paper_id, requests, pack_path=None):
    """增量写出隔离复核模板（JSON）＋紧凑上下文复核包（MD）。

    已有复核中 (claim_id, claim_sha256) 未变且已填 result 的条目原样保留；
    新增或改动过的 claim 重置为 result=null，复核包只为待核条目输出完整上下文。
    """
    previous = _load_previous_reviews(path, paper_id)
    entries = []
    pending = []
    preserved = []
    for r in requests:
        old = previous.get(str(r["claim_id"]))
        if old and old.get("claim_sha256") == r["claim_sha256"] and old.get("result") in REVIEW_RESULTS:
            entries.append({
                "claim_id": r["claim_id"],
                "claim_sha256": r["claim_sha256"],
                "result": old.get("result"),
                "note": old.get("note", ""),
            })
            preserved.append((r, old))
        else:
            entries.append({
                "claim_id": r["claim_id"],
                "claim_sha256": r["claim_sha256"],
                "result": None,
                "note": "",
            })
            pending.append(r)
    skeleton = {"paper_id": paper_id, "review_mode": "isolated", "reviews": entries}
    atomic_write_json(path, skeleton)

    if pack_path is None:
        base = os.path.splitext(os.path.splitext(path)[0])[0]
        pack_path = base + ".review_pack.md"
    lines = [
        "# 隔离语义复核包：%s（待核 %d 条；沿用既有结论 %d 条）" % (paper_id, len(pending), len(preserved)),
        "",
        "> 仅依据下方原文上下文核对每条 claim 是否成立、是否混淆作者自持(`author_claim`)与转述他人观点(`others_view`)。",
        "> 填回 `%s` 中 result 为 null 的条目：result 仅限 `supported / contradicted / insufficient / unclear`。" % os.path.basename(path),
        "",
    ]
    if pending:
        lines += ["## 待核条目", ""]
    for r in pending:
        lines.append("### %s（%s）" % (r["claim_id"], r["claim_type"]))
        if r.get("original_source"):
            lines.append("- 原文标明来源：%s" % r["original_source"])
        lines.append("- **待核结论**：%s" % r["claim"])
        for ctx in r.get("contexts", []):
            lines.append("- **引用位置（%s）原文引文**：%s" % (ctx["page"], ctx["quote"]))
            lines.append("- **同页上下文（±%d 字）**：%s" % (CONTEXT_WINDOW, ctx["context"]))
        lines.append("")
    if preserved:
        lines += ["## 已核且未改动（无需重复复核）", ""]
        for r, old in preserved:
            lines.append("- %s → `%s`%s" % (r["claim_id"], old.get("result"),
                                            ("：" + old["note"]) if old.get("note") else ""))
        lines.append("")
    atomic_write_text(pack_path, "\n".join(lines))
    return pack_path, len(pending), len(preserved)


def process_one(analysis_path, text_path, reviews_path=None, output_path=None,
                skeleton_path=None, min_quote_len=DEFAULT_MIN_QUOTE_LEN):
    analysis = load_json(analysis_path)
    text_document = load_json(text_path)
    reviews = load_json(reviews_path) if reviews_path and os.path.isfile(reviews_path) else None
    output, review_errors, requests, precheck_errors = run_validation(
        analysis, text_document, reviews, min_quote_len=min_quote_len)
    if output is None:
        for error in review_errors:
            print("ERROR (%s): %s" % (os.path.basename(analysis_path), error), file=sys.stderr)
        return 2

    pid = output["paper_id"]
    if skeleton_path:
        if precheck_errors:
            print("%s: 预检失败（%d 项），拒绝生成复核模板：" % (pid, len(precheck_errors)),
                  file=sys.stderr)
            for err in precheck_errors:
                print("  - %s" % err, file=sys.stderr)
            return 1
        pack_path, n_pending, n_kept = write_skeleton(skeleton_path, pid, requests)
        print("%s: 预检通过（%d claims；待核 %d，沿用既有复核 %d）→ 模板 %s ｜ 上下文包 %s"
              % (pid, len(requests), n_pending, n_kept,
                 os.path.basename(skeleton_path), os.path.basename(pack_path)))
        return 0

    if not reviews_path:
        if precheck_errors:
            print("%s: 预检失败（%d/%d claims 有误）：" % (pid, len(precheck_errors), len(requests)))
            for err in precheck_errors:
                print("  - %s" % err)
            return 1
        print("%s: 预检通过（%d claims，待隔离复核；用 --skeleton 生成模板）" % (pid, len(requests)))
        return 0

    if reviews is None:
        print("ERROR (%s): 找不到复核文件 %s" % (pid, reviews_path), file=sys.stderr)
        return 1

    for error in review_errors:
        print("ERROR (%s): %s" % (pid, error), file=sys.stderr)
    if output_path:
        atomic_write_json(output_path, output)
    failed = output["verification"]["claims_failed"]
    print("%s: %d/%d claims 通过；%d 个未通过%s" %
          (pid, output["verification"]["claims_passed"],
           output["verification"]["claims_total"], failed,
           "；已写 " + os.path.basename(output_path) if output_path else ""))
    if failed:
        for claim in output["claims"]:
            if claim["verification_status"] != "passed":
                print("  - %s: %s" % (claim["claim_id"], "；".join(claim["verification_reasons"])))
    return 1 if failed or review_errors else 0


def run_batch(analysis_dir, text_dir, reviews_dir=None, output_dir=None,
              skeleton_dir=None, paper=None, min_quote_len=DEFAULT_MIN_QUOTE_LEN):
    paths = sorted(glob.glob(os.path.join(analysis_dir, "*.analysis.json")))
    if not paths:
        print("未在 %s 找到 *.analysis.json" % analysis_dir, file=sys.stderr)
        return 1
    worst = 0
    matched = 0
    for apath in paths:
        pid = os.path.basename(apath).replace(".analysis.json", "")
        if paper and pid != paper:
            continue
        matched += 1
        tpath = os.path.join(text_dir, "%s.pages.json" % pid)
        if not os.path.isfile(tpath):
            print("ERROR (%s): 缺少逐页文本 %s" % (pid, tpath), file=sys.stderr)
            worst = max(worst, 2)
            continue
        rpath = os.path.join(reviews_dir, "%s.review.json" % pid) if reviews_dir else None
        opath = os.path.join(output_dir, "%s.analysis.json" % pid) if output_dir else None
        spath = os.path.join(skeleton_dir, "%s.review.json" % pid) if skeleton_dir else None
        code = process_one(apath, tpath, reviews_path=rpath, output_path=opath,
                           skeleton_path=spath, min_quote_len=min_quote_len)
        worst = max(worst, code)
    if matched == 0:
        print("未匹配到论文 %s 的证据卡" % paper, file=sys.stderr)
        return 1
    return worst


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis", nargs="?")
    parser.add_argument("text", nargs="?")
    parser.add_argument("--reviews")
    parser.add_argument("--output")
    parser.add_argument("--skeleton", help="预检通过后生成隔离复核模板与上下文包")
    parser.add_argument("--batch", action="store_true", help="批量校验整个 analysis 目录")
    parser.add_argument("--analysis-dir")
    parser.add_argument("--text-dir")
    parser.add_argument("--reviews-dir")
    parser.add_argument("--output-dir")
    parser.add_argument("--skeleton-dir")
    parser.add_argument("--paper", help="批量模式下仅处理指定 paper_id")
    parser.add_argument("--min-quote-len", type=int, default=DEFAULT_MIN_QUOTE_LEN,
                        help="单条引文规范化后最小字符数（默认 4；整条 claim 合并须 ≥8）")
    args = parser.parse_args(argv)

    if args.batch:
        if not args.analysis_dir or not args.text_dir:
            parser.error("--batch 必须提供 --analysis-dir 和 --text-dir")
        return run_batch(
            args.analysis_dir, args.text_dir,
            reviews_dir=args.reviews_dir,
            output_dir=args.output_dir,
            skeleton_dir=args.skeleton_dir,
            paper=args.paper,
            min_quote_len=args.min_quote_len,
        )

    if not args.analysis or not args.text:
        parser.error("单卡模式需要提供 analysis 与 text 位置参数（或使用 --batch）")
    return process_one(
        args.analysis, args.text,
        reviews_path=args.reviews,
        output_path=args.output,
        skeleton_path=args.skeleton,
        min_quote_len=args.min_quote_len,
    )


if __name__ == "__main__":
    raise SystemExit(main())
