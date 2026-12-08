#!/usr/bin/env python3
"""审计文献文件有效性、目标论文身份，并提取带页码/段号文本（多格式 + 增量缓存 + 双引擎 + 双语匹配）。

支持格式：
- PDF（首选，pymupdf 优先 / pypdf 兜底；pagination_type=pdf_page）
- HTML / MD / TXT / DOCX（纯标准库提取并切分虚拟段页；pagination_type=virtual_section，明标非原版分页）
- CAJ（登记为 caj_manual_only 时标记 manual_only_format，供人工备读、不入自动文本与矩阵）
"""
import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
import difflib
import os
import re
import sys

from pipeline_common import (
    atomic_write_json,
    basic_pdf_check,
    extract_alt_readable_text,
    file_sha256,
    load_json,
    normalize_doi,
    normalize_text,
    pages_text_sha256,
    paper_map,
    split_virtual_pages,
    validate_paper_contract,
)

try:
    import pymupdf as _fitz  # PyMuPDF >=1.24 (preferred for CJK & speed)
except ImportError:
    try:
        import fitz as _fitz
    except ImportError:
        _fitz = None

EXTRACTION_SCHEMA_VERSION = 2

try:
    from pypdf import PdfReader as _PdfReader
except ImportError:
    _PdfReader = None


def _select_engine(requested="auto"):
    if requested == "pymupdf":
        if _fitz is None:
            raise RuntimeError("指定了 --engine pymupdf，但当前环境未安装 pymupdf")
        return "pymupdf"
    if requested == "pypdf":
        if _PdfReader is None:
            raise RuntimeError("指定了 --engine pypdf，但当前环境未安装 pypdf")
        return "pypdf"
    if _fitz is not None:
        return "pymupdf"
    if _PdfReader is not None:
        return "pypdf"
    raise RuntimeError("缺少 pypdf（或 pymupdf）；请在技能 .venv-litscout 中安装 pypdf 后重试。")


def _extract_with_pymupdf(path):
    doc = _fitz.open(path)
    try:
        if doc.is_encrypted and not doc.authenticate(""):
            raise PermissionError("PDF 加密且空密码无法读取")
        metadata_title = (doc.metadata or {}).get("title") or ""
        pages = []
        errors = []
        for number in range(1, len(doc) + 1):
            printed_page = None
            try:
                page = doc.load_page(number - 1)
                text = page.get_text("text") or ""
                try:
                    printed_page = page.get_label() or str(number)
                except Exception:
                    printed_page = str(number)
            except Exception as exc:
                text = ""
                errors.append("PDF p.%d: %s" % (number, exc))
            pages.append({"pdf_page": number, "printed_page": printed_page, "text": text})
        return pages, errors, metadata_title
    finally:
        doc.close()


def _extract_with_pypdf(path):
    reader = _PdfReader(path, strict=False)
    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                raise PermissionError("PDF 加密且空密码无法读取")
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError(str(exc)) from exc
    try:
        metadata_title = (reader.metadata.title or "") if reader.metadata else ""
    except Exception:
        metadata_title = ""
    try:
        page_labels = list(reader.page_labels or [])
    except Exception:
        page_labels = []
    pages = []
    errors = []
    for number, page in enumerate(reader.pages, 1):
        try:
            text = page.extract_text() or ""
        except Exception as exc:
            text = ""
            errors.append("PDF p.%d: %s" % (number, exc))
        printed_page = page_labels[number - 1] if number <= len(page_labels) else None
        pages.append({"pdf_page": number, "printed_page": printed_page or None, "text": text})
    return pages, errors, metadata_title


def extract_pdf(path, engine="auto"):
    chosen = _select_engine(engine)
    if chosen == "pymupdf":
        pages, errors, metadata_title = _extract_with_pymupdf(path)
    else:
        pages, errors, metadata_title = _extract_with_pypdf(path)
    return pages, errors, metadata_title, chosen


def read_metadata_title(path, engine="auto"):
    try:
        chosen = _select_engine(engine)
        if chosen == "pymupdf":
            doc = _fitz.open(path)
            try:
                return (doc.metadata or {}).get("title") or ""
            finally:
                doc.close()
        reader = _PdfReader(path, strict=False)
        return (reader.metadata.title or "") if reader.metadata else ""
    except Exception:
        return ""


_TITLE_PUNCT_RE = re.compile(r"[\"'“”‘’《》〈〉「」『』（）()\[\]【】·•—–\-:：,，.。;；!?！？、/\\]+")


def _title_key(value):
    return _TITLE_PUNCT_RE.sub("", normalize_text(value))


def title_score(expected_title, front_text):
    expected = normalize_text(expected_title)
    actual = normalize_text(front_text)
    if not expected or not actual:
        return 0.0
    if expected in actual:
        return 1.0
    # 兼容数据库将中文引号“”转为ASCII ""、破折号——转为--等标点差异（仅限标题身份比对）
    exp_plain = _title_key(expected_title)
    act_plain = _title_key(front_text)
    if len(exp_plain) >= 6 and exp_plain in act_plain:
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

    if best < 0.9 and len(actual) <= 100000:
        # 3-gram 粗筛：仅在局部重合度足够高时运行 SequenceMatcher，最坏耗时降低 20-40x
        grams = {expected[i:i + 3] for i in range(len(expected) - 2)} if len(expected) >= 3 else set()
        if grams and sum(1 for g in grams if g in actual) / len(grams) < 0.35:
            return best
        minimum = max(4, int(len(expected) * 0.75))
        maximum = min(len(actual), int(len(expected) * 1.35) + 4)
        step = max(1, len(expected) // 5)
        comparisons = 0
        for size in range(minimum, maximum + 1, max(1, (maximum - minimum) // 4 or 1)):
            for start in range(0, max(1, len(actual) - size + 1), step):
                candidate = actual[start:start + size]
                if grams and sum(1 for g in grams if g in candidate) / len(grams) < 0.45:
                    continue
                best = max(best, difflib.SequenceMatcher(None, expected, candidate).ratio())
                comparisons += 1
                if comparisons >= 600 or best >= 0.98:
                    return best
    return best


def best_title_match(titles, text):
    best = 0.0
    best_len = 0
    for t in titles:
        if not t:
            continue
        sc = title_score(t, text)
        if sc > best:
            best = sc
            best_len = len(normalize_text(t))
    return best, best_len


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


def audit_one(item, paper, output_dir, manual_reviews=None, force=False, engine="auto"):
    paper_id = str(item.get("paper_id") or "")
    path = item.get("path", "")
    ext = os.path.splitext(path)[1].lower() if path else ""
    fmt = (item.get("format") or ext.lstrip(".") or "pdf").lower()
    if fmt == "htm":
        fmt = "html"

    result = {
        "paper_id": paper_id,
        "pdf_path": path,
        "source_format": fmt,
        "pagination_type": "pdf_page" if fmt == "pdf" else "virtual_section",
        "file_status": "failed",
        "identity_status": "failed",
        "reason": "",
        "warnings": [],
        "pdf_sha256": "",
        "text_sha256": "",
        "text_path": "",
        "page_count": 0,
        "extraction_quality": "none",
        "text_source": "",
        "title_score": 0.0,
        "author_match": False,
        "doi_match": False,
    }
    try:
        if not paper:
            raise ValueError("papers.json 中找不到对应 paper_id")
        contract_errors = validate_paper_contract(paper)
        if contract_errors:
            raise ValueError("题录契约未通过：%s" % "；".join(contract_errors))
        if paper.get("metadata_status") != "metadata_verified":
            raise ValueError("题录尚未 metadata_verified，不进入身份验收")
        if not path or not os.path.isfile(path):
            raise ValueError("全文文件不存在")

        if fmt == "pdf":
            basic_pdf_check(path)
        result["file_status"] = "valid"
        result["pdf_sha256"] = file_sha256(path)

        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", paper_id)
        text_path = os.path.join(output_dir, safe_id + ".pages.json")
        existing = load_json(text_path) if os.path.isfile(text_path) else None
        reuse_manual = (
            isinstance(existing, dict)
            and existing.get("text_source") == "visual_manual"
            and existing.get("pdf_sha256") == result["pdf_sha256"]
            and bool(existing.get("pages"))
        )
        reuse_native = (
            not force
            and not reuse_manual
            and isinstance(existing, dict)
            and existing.get("schema_version") == EXTRACTION_SCHEMA_VERSION
            and existing.get("text_source") in ("native", "alt_readable")
            and existing.get("pdf_sha256") == result["pdf_sha256"]
            and bool(existing.get("pages"))
            and existing.get("extraction_quality") not in ("garbled", "no_text")
            and pages_text_sha256(existing["pages"]) == existing.get("text_sha256")
        )

        extraction_errors = []
        metadata_title = ""
        used_engine = ""
        if reuse_manual:
            pages = existing["pages"]
            quality = existing.get("extraction_quality") or "visual_manual"
            result["text_source"] = "visual_manual"
            result["warnings"].append("复用人工视觉转录文本（text_source=visual_manual），未重新提取")
        elif reuse_native:
            pages = existing["pages"]
            quality = existing.get("extraction_quality") or "good"
            result["text_source"] = existing.get("text_source", "native")
            result["pagination_type"] = existing.get("pagination_type", result["pagination_type"])
            metadata_title = existing.get("metadata_title") or (
                read_metadata_title(path, engine) if fmt == "pdf" else ""
            )
        elif fmt == "pdf":
            try:
                pages, extraction_errors, metadata_title, used_engine = extract_pdf(path, engine)
            except PermissionError as exc:
                result["identity_status"] = "review"
                result["reason"] = "PDF 加密，需人工确认可读性：%s" % exc
                return result
            if not pages:
                raise ValueError("PDF 没有页面")
            nonempty = sum(bool((page["text"] or "").strip()) for page in pages)
            if nonempty == 0:
                quality = "no_text"
            elif nonempty < len(pages) or extraction_errors:
                quality = "partial"
            else:
                quality = "good"
            result["text_source"] = "native"
        else:
            full_text, metadata_title, parsed_fmt = extract_alt_readable_text(path)
            pages = split_virtual_pages(full_text)
            if not pages:
                raise ValueError("非 PDF 可读文件未能切出正文段落")
            quality = "good"
            used_engine = "stdlib_" + parsed_fmt
            result["source_format"] = parsed_fmt
            result["pagination_type"] = "virtual_section"
            result["text_source"] = "alt_readable"
            result["warnings"].append(
                "来源为非 PDF 可读版本（%s），采用虚拟段落分段（非原版页码）" % parsed_fmt.upper()
            )

        result["page_count"] = len(pages)
        result["extraction_quality"] = quality
        result["text_sha256"] = pages_text_sha256(pages)

        if reuse_manual:
            existing["pdf_path"] = os.path.abspath(path)
            existing["schema_version"] = EXTRACTION_SCHEMA_VERSION
            existing["pdf_sha256"] = result["pdf_sha256"]
            existing["text_sha256"] = result["text_sha256"]
            existing["page_count"] = len(pages)
            atomic_write_json(text_path, existing)
        elif reuse_native:
            if existing.get("pdf_path") != os.path.abspath(path):
                existing["pdf_path"] = os.path.abspath(path)
                atomic_write_json(text_path, existing)
        else:
            text_document = {
                "paper_id": paper_id,
                "schema_version": EXTRACTION_SCHEMA_VERSION,
                "pdf_path": os.path.abspath(path),
                "source_format": result["source_format"],
                "pagination_type": result["pagination_type"],
                "pdf_sha256": result["pdf_sha256"],
                "text_sha256": result["text_sha256"],
                "page_count": len(pages),
                "extraction_quality": quality,
                "extraction_errors": extraction_errors,
                "text_source": result["text_source"],
                "extractor": used_engine,
                "metadata_title": metadata_title,
                "pages": pages,
            }
            atomic_write_json(text_path, text_document)
        result["text_path"] = os.path.abspath(text_path)

        front_text = "\n".join(page["text"] for page in pages[:3])
        expected_titles = [
            t for t in (paper.get("title"), paper.get("alt_title"), item.get("expected_title")) if t
        ]
        expected_authors = [
            a for a in (
                list(paper.get("authors") or [])
                + list(paper.get("alt_authors") or [])
                + list(item.get("expected_authors") or [])
            ) if a
        ]
        expected_doi = paper.get("doi") or item.get("expected_doi")

        body_score, body_title_len = best_title_match(expected_titles, front_text)
        meta_score, _ = best_title_match(expected_titles, metadata_title) if metadata_title else (0.0, 0)
        score = max(body_score, meta_score)
        result["title_score"] = round(score, 4)
        result["author_match"] = author_match(expected_authors, front_text)
        doi = normalize_doi(expected_doi)
        result["doi_match"] = bool(
            doi and normalize_text(doi) in normalize_text(front_text + "\n" + metadata_title))

        has_authors = bool(expected_authors)
        if result["doi_match"] and score >= 0.85:
            result["identity_status"] = "verified"
        elif body_score >= 0.88 and result["author_match"]:
            result["identity_status"] = "verified"
        elif body_score >= 0.999 and body_title_len >= 6 and not has_authors:
            result["identity_status"] = "verified"
        else:
            result["identity_status"] = "review"
            if body_score >= 0.95 and has_authors and not result["author_match"]:
                result["reason"] = "标题匹配但首页未匹配到预期作者（防同名不同作者误取），必须人工核对首页"
            elif meta_score >= 0.88 and body_score < 0.75:
                result["reason"] = "仅文件元数据标题匹配而正文首页不符，必须人工查看首页"
            else:
                result["reason"] = "标题/作者/DOI 自动匹配不足，必须人工查看首页"

        warnings = result["warnings"]
        if quality == "no_text":
            warnings.append("无文本层，需 OCR 或视觉阅读后才能分析")
            result["identity_status"] = "review"
        elif quality == "partial":
            warnings.append("部分页面无文本或提取失败，全文覆盖需补验")

        expect_cjk = any(0x4E00 <= ord(c) <= 0x9FFF for t in expected_titles for c in t)
        if fmt == "pdf" and quality != "no_text" and not reuse_manual and looks_garbled(front_text, expect_cjk):
            result["extraction_quality"] = "garbled"
            warnings.append("文本层疑似乱码字体（非真实可读文本），需视觉转录后方可作全文分析")
            result["identity_status"] = "review"

        document_type = (paper.get("document_type") or "").casefold()
        if fmt == "pdf":
            if document_type in ("dissertation", "thesis", "doctoral_thesis", "masters_thesis") and len(pages) < 20:
                warnings.append("学位论文少于 20 页，疑似摘要、目次或节选")
                result["identity_status"] = "review"
            if document_type == "article" and len(pages) < 2:
                warnings.append("期刊论文仅 1 页，需确认是否摘要/目次/评论")
                if result["identity_status"] == "verified":
                    result["identity_status"] = "review"

        if result["identity_status"] == "verified":
            result["reason"] = (
                "文件有效且题录身份自动匹配"
                if fmt == "pdf"
                else "非 PDF 可读版本（%s）有效且身份匹配（虚拟分段）" % fmt.upper()
            )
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


def _audit_worker(task):
    item, paper, output_dir, manual_reviews, force, engine = task
    return audit_one(item, paper, output_dir, manual_reviews, force=force, engine=engine)


def run_audit(papers_path, download_report_path, output_dir, report_output,
              force=False, engine="auto", with_reading_pack=False, workers=None):
    downloads = load_json(download_report_path)
    needs_pdf_engine = any(
        d.get("status") == "basic_valid" and (d.get("format") or "pdf").lower() == "pdf"
        for d in downloads
    )
    if needs_pdf_engine:
        _select_engine(engine)

    _, papers = paper_map(load_json(papers_path))
    output_dir = os.path.abspath(output_dir)
    os.makedirs(output_dir, exist_ok=True)

    manual_reviews = {}
    manual_path = os.path.join(output_dir, "manual_identity_review.json")
    if os.path.isfile(manual_path):
        for entry in load_json(manual_path).get("reviews", []):
            manual_reviews[str(entry.get("paper_id"))] = entry

    ordered_results = [None] * len(downloads)
    parallel_jobs = []
    for idx, item in enumerate(downloads):
        st = item.get("status")
        if st == "caj_manual_only":
            ordered_results[idx] = {
                "paper_id": item.get("paper_id", ""),
                "pdf_path": item.get("path", ""),
                "source_format": "caj",
                "pagination_type": "manual_only",
                "file_status": "manual_only",
                "identity_status": "manual_only_format",
                "reason": "CAJ 格式仅作本地人工备读（需 CAJViewer），不参与自动文本提取与矩阵",
                "pdf_sha256": item.get("sha256", ""), "text_sha256": "", "text_path": "",
                "page_count": 0, "extraction_quality": "none", "text_source": "",
            }
            print("%-8s %-10s %-18s %s" % (
                item.get("paper_id", ""), "manual_only", "manual_only_format", "CAJ 人工备读"))
            continue
        if st != "basic_valid":
            ordered_results[idx] = {
                "paper_id": item.get("paper_id", ""),
                "pdf_path": item.get("path", ""),
                "source_format": item.get("format", "pdf"),
                "pagination_type": "none",
                "file_status": "not_checked",
                "identity_status": "not_checked",
                "reason": "下载基础验收未通过：%s" % item.get("reason", ""),
                "pdf_sha256": "", "text_sha256": "", "text_path": "",
                "page_count": 0, "extraction_quality": "none", "text_source": "",
            }
            continue
        parallel_jobs.append((idx, (
            item, papers.get(str(item.get("paper_id"))),
            output_dir, manual_reviews, force, engine,
        )))

    max_workers = workers if workers is not None else min(8, os.cpu_count() or 1)
    chosen_engine = _select_engine(engine) if needs_pdf_engine else "none"
    main_file = getattr(sys.modules.get("__main__"), "__file__", None)
    can_spawn = bool(main_file and os.path.isfile(str(main_file)))
    # pymupdf C 引擎单篇仅 ~20ms，小批量(<16)用线程池零 spawn 开销；大批量或纯 Python pypdf 用多进程吃满多核
    use_process = (
        can_spawn
        and max_workers > 1
        and ((chosen_engine == "pypdf" and len(parallel_jobs) >= 4) or len(parallel_jobs) >= 16)
    )
    use_thread = (not use_process) and max_workers > 1 and len(parallel_jobs) >= 2

    if use_process:
        try:
            with ProcessPoolExecutor(max_workers=min(max_workers, len(parallel_jobs))) as pool:
                job_results = list(pool.map(_audit_worker, [j[1] for j in parallel_jobs]))
            for (idx, _), result in zip(parallel_jobs, job_results):
                ordered_results[idx] = result
                print("%-8s %-10s %-10s %s" %
                      (result["paper_id"], result["file_status"],
                       result["identity_status"], result["reason"]))
        except (OSError, PermissionError, BrokenProcessPool):
            use_thread = True
    if use_thread:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(parallel_jobs))) as pool:
            job_results = list(pool.map(_audit_worker, [j[1] for j in parallel_jobs]))
        for (idx, _), result in zip(parallel_jobs, job_results):
            ordered_results[idx] = result
            print("%-8s %-10s %-10s %s" %
                  (result["paper_id"], result["file_status"],
                   result["identity_status"], result["reason"]))
    elif not use_process:
        for idx, task in parallel_jobs:
            result = _audit_worker(task)
            ordered_results[idx] = result
            print("%-8s %-10s %-10s %s" %
                  (result["paper_id"], result["file_status"],
                   result["identity_status"], result["reason"]))

    results = [r for r in ordered_results if r is not None]
    report = {"results": results}
    atomic_write_json(report_output, report)
    verified = sum(item["identity_status"] == "verified" for item in results)
    print("身份核验通过: %d/%d；报告: %s" % (verified, len(results), report_output))

    # 增量同步 SQLite FTS5 单源索引（纯标准库，加速跨篇检索、Dossier 预召回与自动锚定）
    try:
        from corpus_index import sync_text_dir
        sync_text_dir(output_dir)
    except Exception:
        pass

    if with_reading_pack:
        from reading_pack import build as build_reading_pack
        build_reading_pack(output_dir, force=force)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--papers", required=True)
    parser.add_argument("--download-report", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--report-output", required=True)
    parser.add_argument("--force", action="store_true", help="忽略缓存强制重新提取（仍保护 visual_manual）")
    parser.add_argument("--engine", choices=("auto", "pymupdf", "pypdf"), default="auto")
    parser.add_argument("--with-reading-pack", action="store_true", help="审计后同步生成/刷新阅读件")
    args = parser.parse_args(argv)
    try:
        run_audit(args.papers, args.download_report, args.output_dir,
                  args.report_output, force=args.force, engine=args.engine,
                  with_reading_pack=args.with_reading_pack)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
