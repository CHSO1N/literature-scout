#!/usr/bin/env python3
"""审计 PDF 文件有效性、目标论文身份，并提取带页码文本。

需要 pypdf：
    python3 -m venv <agent-workspace>/.venv-literature
    <agent-workspace>/.venv-literature/bin/pip install pypdf

用法：
    python3 audit_pdf.py --papers papers.json \
      --download-report PDF/download_report.json \
      --output-dir text --report-output text/pdf_audit.json

identity_status=verified 才表示自动身份核验通过；review 必须人工看首页复核。

重跑安全（非破坏性）：
- 若 text/Rxx.pages.json 已标记 text_source=visual_manual 且 pdf_sha256 一致，
  复用人工视觉转录文本，不再重新提取、不覆盖（保护乱码/扫描件的人工转录成果）。
- 自动回灌 text/manual_identity_review.json 中 result=identity_confirmed 且
  pdf_sha256 一致的人工首页复核结论，使人工确认在重跑后仍然生效。
- 文本层疑似乱码字体（CJK 占比极低或含大量私用区字符）时标 extraction_quality=garbled
  并转 review，不因“能提取出字符”就误判 good。
"""
import argparse
import difflib
import os
import re
import sys

from pipeline_common import (atomic_write_json, file_sha256, load_json,
                             normalize_doi, normalize_text,
                             pages_text_sha256)

MAX_BYTES = 150 * 1024 * 1024
MIN_BYTES = 10 * 1024

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None


def papers_by_id(data):
    papers = data.get("papers", []) if isinstance(data, dict) else data
    result = {}
    for paper in papers:
        paper_id = str(paper["paper_id"])
        if paper_id in result:
            raise ValueError("papers.json 中 paper_id 重复：%s" % paper_id)
        result[paper_id] = paper
    return result


def title_score(expected_title, front_text):
    expected = normalize_text(expected_title)
    actual = normalize_text(front_text)
    if not expected or not actual:
        return 0.0
    if expected in actual:
        return 1.0
    if len(expected) < 6:
        return 0.0

    candidates = []
    lines = [normalize_text(line) for line in front_text.splitlines()]
    lines = [line for line in lines if line]
    for index, line in enumerate(lines):
        candidates.append(line)
        if index + 1 < len(lines):
            candidates.append(line + lines[index + 1])
        if index + 2 < len(lines):
            candidates.append(line + lines[index + 1] + lines[index + 2])
    best = 0.0
    for candidate in candidates:
        if abs(len(candidate) - len(expected)) <= max(20, len(expected)):
            best = max(best, difflib.SequenceMatcher(None, expected, candidate).ratio())

    # 处理标题跨行或被页眉拆开的情况，限制计算量。
    if best < 0.9 and len(actual) <= 100000:
        minimum = max(4, int(len(expected) * 0.75))
        maximum = min(len(actual), int(len(expected) * 1.35) + 4)
        step = max(1, len(expected) // 5)
        comparisons = 0
        for size in range(minimum, maximum + 1, max(1, (maximum - minimum) // 4 or 1)):
            for start in range(0, max(1, len(actual) - size + 1), step):
                candidate = actual[start:start + size]
                best = max(best, difflib.SequenceMatcher(None, expected, candidate).ratio())
                comparisons += 1
                if comparisons >= 3000 or best >= 0.98:
                    return best
    return best


def author_match(authors, front_text):
    actual = normalize_text(front_text)
    for author in authors or []:
        full = normalize_text(author)
        if len(full) >= 2 and full in actual:
            return True
        words = re.findall(r"[A-Za-z]+", author or "")
        if words:
            surname = normalize_text(words[-1])
            if len(surname) >= 4 and surname in actual:
                return True
    return False


def looks_garbled(text, expect_cjk):
    """检测乱码字体提取出的“伪文本”。

    知网部分 PDF 字体缺少 ToUnicode，提取出泰米尔/老挝/私用区等随机字符，
    表面 nonempty 但不可读。私用区/替换符过多，或中文论文非 ASCII 中 CJK 占比
    极低时判为乱码。仅用于转人工复核，方向保守（宁可误报也不漏报）。
    """
    chars = [c for c in text if not c.isspace()]
    if len(chars) < 40:
        return False
    nonascii = sum(1 for c in chars if ord(c) > 0x7F)
    pua = sum(1 for c in chars if 0xE000 <= ord(c) <= 0xF8FF or c == "\ufffd")
    if pua >= 8 and nonascii and pua / nonascii > 0.3:
        return True
    if expect_cjk:
        cjk = sum(1 for c in chars if 0x4E00 <= ord(c) <= 0x9FFF)
        if nonascii >= 40 and cjk / nonascii < 0.2:
            return True
    return False


def structural_check(path):
    size = os.path.getsize(path)
    if size < MIN_BYTES:
        raise ValueError("文件小于 10KB")
    if size > MAX_BYTES:
        raise ValueError("文件超过 150MB")
    with open(path, "rb") as handle:
        prefix = handle.read(1024)
        handle.seek(max(0, size - 4096))
        suffix = handle.read()
    if b"%PDF-" not in prefix:
        raise ValueError("缺少 PDF 文件头")
    if b"%%EOF" not in suffix:
        raise ValueError("缺少 %%EOF，文件可能截断")


def audit_one(item, paper, output_dir, manual_reviews=None):
    paper_id = item.get("paper_id", "")
    result = {
        "paper_id": paper_id,
        "pdf_path": item.get("path", ""),
        "file_status": "failed",
        "identity_status": "failed",
        "reason": "",
        "warnings": [],
        "pdf_sha256": "",
        "text_sha256": "",
        "text_path": "",
        "page_count": 0,
        "extraction_quality": "none",
        "title_score": 0.0,
        "author_match": False,
        "doi_match": False,
    }
    path = item.get("path", "")
    try:
        if not paper:
            raise ValueError("papers.json 中找不到对应 paper_id")
        if paper.get("metadata_status") != "metadata_verified":
            raise ValueError("题录尚未 metadata_verified，不进入 PDF 身份验收")
        if not path or not os.path.isfile(path):
            raise ValueError("PDF 文件不存在")
        structural_check(path)
        result["file_status"] = "valid"
        result["pdf_sha256"] = file_sha256(path)

        reader = PdfReader(path, strict=False)
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    raise ValueError("PDF 加密且空密码无法读取")
            except Exception as exc:
                result["identity_status"] = "review"
                result["reason"] = "PDF 加密，需人工确认可读性：%s" % exc
                return result

        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", paper_id)
        text_path = os.path.join(output_dir, safe_id + ".pages.json")
        existing = load_json(text_path) if os.path.isfile(text_path) else None
        reuse_manual = (
            isinstance(existing, dict)
            and existing.get("text_source") == "visual_manual"
            and existing.get("pdf_sha256") == result["pdf_sha256"]
            and existing.get("pages")
        )
        extraction_errors = []
        if reuse_manual:
            pages = existing["pages"]
            quality = existing.get("extraction_quality") or "visual_manual"
            result["warnings"].append("复用人工视觉转录文本（text_source=visual_manual），未重新提取")
        else:
            pages = []
            for number, page in enumerate(reader.pages, 1):
                try:
                    text = page.extract_text() or ""
                except Exception as exc:
                    text = ""
                    extraction_errors.append("PDF p.%d: %s" % (number, exc))
                pages.append({"pdf_page": number, "printed_page": None, "text": text})
            if not pages:
                raise ValueError("PDF 没有页面")
            nonempty = sum(bool((page["text"] or "").strip()) for page in pages)
            if nonempty == 0:
                quality = "no_text"
            elif nonempty < len(pages) or extraction_errors:
                quality = "partial"
            else:
                quality = "good"
        result["page_count"] = len(pages)
        result["extraction_quality"] = quality
        result["text_sha256"] = pages_text_sha256(pages)
        if reuse_manual:
            # 回写哈希/页数字段（不触碰 pages 与 text_source），修复人工转录件
            # 初建时 text_sha256 为空导致 validate/build_matrix 哈希不一致的问题。
            existing["pdf_sha256"] = result["pdf_sha256"]
            existing["text_sha256"] = result["text_sha256"]
            existing["page_count"] = len(pages)
            atomic_write_json(text_path, existing)
        else:
            text_document = {
                "paper_id": paper_id,
                "pdf_path": os.path.abspath(path),
                "pdf_sha256": result["pdf_sha256"],
                "text_sha256": result["text_sha256"],
                "page_count": len(pages),
                "extraction_quality": quality,
                "extraction_errors": extraction_errors,
                "text_source": "native",
                "pages": pages,
            }
            atomic_write_json(text_path, text_document)
        result["text_path"] = os.path.abspath(text_path)

        front_text = "\n".join(page["text"] for page in pages[:3])
        try:
            metadata_title = reader.metadata.title or ""
        except Exception:
            metadata_title = ""
        comparison_text = front_text + "\n" + metadata_title
        expected_title = paper.get("title") or item.get("expected_title") or ""
        expected_authors = paper.get("authors") or item.get("expected_authors") or []
        expected_doi = paper.get("doi") or item.get("expected_doi")
        score = title_score(expected_title, comparison_text)
        result["title_score"] = round(score, 4)
        result["author_match"] = author_match(expected_authors, front_text)
        doi = normalize_doi(expected_doi)
        result["doi_match"] = bool(doi and normalize_text(doi) in normalize_text(comparison_text))

        exact_title = score >= 0.999
        if exact_title and len(normalize_text(expected_title)) >= 6:
            result["identity_status"] = "verified"
        elif score >= 0.88 and (result["author_match"] or result["doi_match"]):
            result["identity_status"] = "verified"
        elif result["doi_match"] and score >= 0.85:
            result["identity_status"] = "verified"
        else:
            result["identity_status"] = "review"
            result["reason"] = "标题/作者/DOI 自动匹配不足，必须人工查看首页"

        warnings = result["warnings"]
        if quality == "no_text":
            warnings.append("无文本层，需 OCR 或视觉阅读后才能分析")
            result["identity_status"] = "review"
        elif quality == "partial":
            warnings.append("部分页面无文本或提取失败，全文覆盖需补验")
        expect_cjk = any(0x4E00 <= ord(c) <= 0x9FFF for c in (expected_title or ""))
        if quality != "no_text" and looks_garbled(front_text, expect_cjk):
            result["extraction_quality"] = "garbled"
            warnings.append("文本层疑似乱码字体（非真实可读文本），需视觉转录后方可作全文分析")
            result["identity_status"] = "review"
        document_type = (paper.get("document_type") or "").casefold()
        if document_type in ("dissertation", "thesis", "doctoral_thesis", "masters_thesis") and len(pages) < 20:
            warnings.append("学位论文少于 20 页，疑似摘要、目次或节选")
            result["identity_status"] = "review"
        if document_type == "article" and len(pages) < 2:
            warnings.append("期刊论文仅 1 页，需确认是否摘要/目次/评论")
            if result["identity_status"] == "verified":
                result["identity_status"] = "review"
        if result["identity_status"] == "verified":
            result["reason"] = "文件有效且题录身份自动匹配"
        elif warnings and not result["reason"]:
            result["reason"] = "；".join(warnings)
        manual = (manual_reviews or {}).get(paper_id)
        if (manual and manual.get("pdf_sha256") == result["pdf_sha256"]
                and manual.get("result") == "identity_confirmed"):
            result["identity_status"] = "verified"
            result["reason"] = "人工首页视觉复核确认身份（manual_identity_review.json）"
            if result["extraction_quality"] in ("garbled", "no_text"):
                warnings.append("身份已人工确认，但文本层不可用，进入矩阵前须视觉转录")
        return result
    except Exception as exc:
        result["reason"] = "%s: %s" % (type(exc).__name__, exc)
        if result["file_status"] == "valid":
            result["identity_status"] = "failed"
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--papers", required=True)
    parser.add_argument("--download-report", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--report-output", required=True)
    args = parser.parse_args()
    if PdfReader is None:
        print("缺少 pypdf；请在任务 venv 中安装 pypdf 后重试。", file=sys.stderr)
        return 2

    papers = papers_by_id(load_json(args.papers))
    downloads = load_json(args.download_report)
    os.makedirs(args.output_dir, exist_ok=True)
    manual_reviews = {}
    manual_path = os.path.join(os.path.abspath(args.output_dir),
                               "manual_identity_review.json")
    if os.path.isfile(manual_path):
        for entry in load_json(manual_path).get("reviews", []):
            manual_reviews[str(entry.get("paper_id"))] = entry
    results = []
    for item in downloads:
        if item.get("status") != "basic_valid":
            results.append({
                "paper_id": item.get("paper_id", ""),
                "pdf_path": item.get("path", ""),
                "file_status": "not_checked",
                "identity_status": "not_checked",
                "reason": "下载基础验收未通过：%s" % item.get("reason", ""),
                "pdf_sha256": "", "text_sha256": "", "text_path": "",
                "page_count": 0, "extraction_quality": "none"
            })
            continue
        result = audit_one(item, papers.get(str(item.get("paper_id"))),
                           os.path.abspath(args.output_dir), manual_reviews)
        results.append(result)
        print("%-8s %-10s %-10s %s" %
              (result["paper_id"], result["file_status"],
               result["identity_status"], result["reason"]))
    report = {"results": results}
    atomic_write_json(args.report_output, report)
    verified = sum(item["identity_status"] == "verified" for item in results)
    print("身份自动核验通过: %d/%d；报告: %s" %
          (verified, len(results), args.report_output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
