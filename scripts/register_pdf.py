#!/usr/bin/env python3
"""登记浏览器或本地已获取的文献文件（支持 PDF 优先，兼容 HTML/MD/TXT/DOCX 及 CAJ 备读），并支持扫漏与去重。

用法：
    python3 register_pdf.py --papers 03_工作底稿/papers.json \
      --output-dir 02_全文文献 --report 03_工作底稿/download_report.json \
      --file R01=/path/to/downloaded.pdf [--file R02=/path/to/article.html]

只复制文件，不移动原文件。PDF/HTML/MD/TXT/DOCX 登记后须运行 audit_pdf.py；
CAJ 仅登记为 caj_manual_only 供用户本地备读，绝不冒充 PDF。
"""
import argparse
import os
import re
import sys
import tempfile

from pipeline_common import (
    MANUAL_ONLY_EXTS,
    SUPPORTED_READABLE_EXTS,
    atomic_write_json,
    basic_readable_check,
    canonical_doc_name,
    file_sha256,
    is_non_preferred_version,
    load_json,
    natural_id_key,
    normalize_doi,
    normalize_text,
    paper_map,
    sniff_file_format,
    validate_paper_contract,
)

ALL_SCAN_EXTS = SUPPORTED_READABLE_EXTS | MANUAL_ONLY_EXTS
GENERIC_NAME_RE = re.compile(r"^(?:pdf|download|fulltext|article|paper|document|file|untitled)(?:\s*\(\d+\)|\s*[-_]\s*\d+)?$", re.I)


def parse_assignment(value):
    if "=" not in value:
        raise ValueError("--file 必须为 Rxx=/path/file.<ext>")
    paper_id, path = value.split("=", 1)
    if not paper_id.strip() or not path.strip():
        raise ValueError("--file 的编号和路径不能为空")
    return paper_id.strip(), os.path.abspath(os.path.expanduser(path.strip()))


def _available_target(target):
    """同名不同内容时分配新路径，默认绝不覆盖已有文件。"""
    if not os.path.exists(target):
        return target
    stem, ext = os.path.splitext(target)
    counter = 2
    while os.path.exists("%s_%d%s" % (stem, counter, ext)):
        counter += 1
    return "%s_%d%s" % (stem, counter, ext)


def register_one(paper, source, output_dir, replace=False):
    paper_id = paper["paper_id"]
    ext = os.path.splitext(source)[1].lower() or ".pdf"
    entry = {
        "paper_id": paper_id,
        "name": canonical_doc_name(paper, ext),
        "format": ext.lstrip("."),
        "url": None,
        "source_path": source,
        "expected_title": paper.get("title"),
        "expected_authors": paper.get("authors", []),
        "expected_doi": paper.get("doi"),
        "status": "failed",
        "identity_status": "pending",
        "reason": "",
        "bytes": 0,
        "sha256": "",
        "path": "",
    }
    temporary = None
    try:
        contract_errors = validate_paper_contract(paper)
        if contract_errors:
            raise ValueError("题录契约未通过：%s" % "；".join(contract_errors))
        if paper.get("metadata_status") != "metadata_verified":
            raise ValueError("题录未 metadata_verified")
        if not os.path.isfile(source):
            raise ValueError("源文件不存在")
        size, fmt, status = basic_readable_check(source)
        entry["bytes"] = size
        entry["format"] = fmt
        entry["name"] = canonical_doc_name(paper, "." + fmt)
        entry["sha256"] = file_sha256(source)
        target = os.path.join(output_dir, entry["name"])
        notes = []
        copy_needed = os.path.abspath(source) != os.path.abspath(target)
        if os.path.exists(target):
            target_hash = file_sha256(target)
            if target_hash == entry["sha256"]:
                copy_needed = False
                notes.append("目标文件已存在且 SHA-256 一致，直接复用")
            elif not replace:
                target = _available_target(target)
                copy_needed = True
                notes.append("同名文件内容不同，已分配新文件名且未覆盖原文件；如需替换请加 --replace")
        if copy_needed:
            fd, temporary = tempfile.mkstemp(prefix=".register_", dir=output_dir)
            with open(source, "rb") as src, os.fdopen(fd, "wb") as dst:
                for block in iter(lambda: src.read(1024 * 1024), b""):
                    dst.write(block)
            if file_sha256(temporary) != entry["sha256"]:
                raise ValueError("复制后 SHA-256 不一致")
            os.replace(temporary, target)
            temporary = None
        if status == "caj_manual_only":
            notes.append("CAJ 仅作人工备读（需 CAJViewer），不冒充 PDF")
        entry.update(status=status, name=os.path.basename(target),
                     path=os.path.abspath(target), reason="；".join(notes))
    except Exception as exc:
        entry["reason"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return entry


def _iter_doc_files(directory, include_sniffed=False):
    if not os.path.isdir(directory):
        return []
    out = []
    for name in sorted(os.listdir(directory)):
        if name.startswith("."):
            continue
        full = os.path.join(directory, name)
        if not os.path.isfile(full):
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext in ALL_SCAN_EXTS:
            out.append(full)
        elif include_sniffed and not ext:
            if sniff_file_format(full) in ("pdf", "caj", "docx", "html"):
                out.append(full)
    return out


def _extract_head_text(path, fmt):
    """仅抽取前 2 页文本用于无语义文件名内容扫漏（pymupdf 下约 1-2ms/文件）。"""
    if fmt == "pdf":
        try:
            try:
                import pymupdf as _fitz
            except ImportError:
                import fitz as _fitz
            doc = _fitz.open(path)
            try:
                parts = [doc.load_page(i).get_text("text") or "" for i in range(min(2, len(doc)))]
                meta_title = (doc.metadata or {}).get("title") or ""
                return "\n".join(parts), meta_title
            finally:
                doc.close()
        except Exception:
            pass
        try:
            from pypdf import PdfReader
            reader = PdfReader(path, strict=False)
            parts = [(reader.pages[i].extract_text() or "") for i in range(min(2, len(reader.pages)))]
            meta_title = (reader.metadata.title or "") if reader.metadata else ""
            return "\n".join(parts), meta_title
        except Exception:
            return "", ""
    return "", ""


def _existing_hashes(output_dir):
    return {file_sha256(path): path for path in _iter_doc_files(output_dir)}


def scan_unregistered(scan_dir, papers, by_id, output_dir, content_match=False):
    """扫描下载目录，按文件名与（无语义文件名/显式开启时）PDF 首页文本做候选匹配（PDF 优先）。"""
    scan_dir = os.path.abspath(os.path.expanduser(scan_dir))
    if not os.path.isdir(scan_dir):
        raise ValueError("扫描目录不存在：%s" % scan_dir)
    known_hashes = _existing_hashes(output_dir)
    missing = {
        pid: paper for pid, paper in papers.items()
        if paper.get("metadata_status") == "metadata_verified"
        and not is_non_preferred_version(paper)
        and (by_id.get(pid, {}).get("status") != "basic_valid"
             or not os.path.isfile(by_id.get(pid, {}).get("path") or ""))
    }
    candidates = []
    for path in _iter_doc_files(scan_dir, include_sniffed=True):
        try:
            _, fmt, _ = basic_readable_check(path)
            digest = file_sha256(path)
        except Exception:
            continue
        if digest in known_hashes:
            continue
        stem = os.path.splitext(os.path.basename(path))[0]
        norm_name = normalize_text(stem)
        hits = []
        for pid, paper in missing.items():
            titles = [paper.get("title") or "", paper.get("alt_title") or ""]
            title_hit = False
            for raw_t in titles:
                t = normalize_text(raw_t)
                if len(t) < 4:
                    continue
                prefix = t[:min(len(t), 14)]
                if (t in norm_name) or (len(prefix) >= 6 and prefix in norm_name):
                    title_hit = True
                    break
            authors = list(paper.get("authors") or []) + list(paper.get("alt_authors") or [])
            author_hit = any(
                len(normalize_text(a)) >= 2 and normalize_text(a) in norm_name
                for a in authors
            )
            if title_hit:
                score = (3 if fmt == "pdf" else 2) if author_hit else 1
                hits.append((pid, score, fmt))
        # 文件名未命中且（开启 --content-match 或文件名形如万方默认 pdf / download.pdf）→ 读取前 2 页内容匹配
        if not hits and fmt == "pdf" and (content_match or GENERIC_NAME_RE.match(stem) or len(norm_name) <= 6):
            head_text, meta_title = _extract_head_text(path, fmt)
            norm_head = normalize_text(head_text + "\n" + meta_title)
            if len(norm_head) >= 30:
                from audit_pdf import author_match, best_title_match
                for pid, paper in missing.items():
                    titles = [t for t in (paper.get("title"), paper.get("alt_title")) if t]
                    authors = list(paper.get("authors") or []) + list(paper.get("alt_authors") or [])
                    doi = normalize_doi(paper.get("doi"))
                    doi_hit = bool(doi and normalize_text(doi) in norm_head)
                    t_score, _ = best_title_match(titles, head_text)
                    a_hit = author_match(authors, head_text)
                    if doi_hit and t_score >= 0.85:
                        hits.append((pid, 4, fmt))
                    elif t_score >= 0.88 and a_hit:
                        hits.append((pid, 3, fmt))
                    elif t_score >= 0.92 and not authors:
                        hits.append((pid, 2, fmt))
        if hits:
            hits.sort(key=lambda t: (-t[1], natural_id_key(t[0])))
            candidates.append((path, hits))
    return candidates


def dedupe_directory(dedupe_dir, output_dir, apply=False):
    """清理下载目录中与全文目录 SHA-256 严格一致的重复副本，绝不触碰其他文件。"""
    dedupe_dir = os.path.abspath(os.path.expanduser(dedupe_dir))
    output_dir = os.path.abspath(output_dir)
    if dedupe_dir == output_dir:
        raise ValueError("去重目录不得与全文文献目录相同")
    known_hashes = _existing_hashes(output_dir)
    duplicates = []
    for path in _iter_doc_files(dedupe_dir):
        digest = file_sha256(path)
        if digest in known_hashes:
            duplicates.append((path, known_hashes[digest]))
            if apply:
                os.unlink(path)
    return duplicates


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--papers", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--file", action="append", default=[],
                        help="Rxx=/path/to/file.<ext>，可重复")
    parser.add_argument("--scan-dir", help="扫描下载目录查找漏登记文献")
    parser.add_argument("--content-match", action="store_true",
                        help="配合 --scan-dir，对所有未命中文件名的 PDF 自动读取前 2 页内容匹配台账（无后缀/通用名默认自动开启）")
    parser.add_argument("--auto-register", action="store_true",
                        help="配合 --scan-dir，自动登记唯一高置信匹配（标题+作者均命中）")
    parser.add_argument("--dedupe-dir", help="查找/清理下载目录中与 output-dir SHA-256 一致的重复副本")
    parser.add_argument("--apply", action="store_true", help="配合 --dedupe-dir 实际删除重复原件")
    parser.add_argument("--replace", action="store_true",
                        help="允许用新内容替换同名目标文件；默认同名不同内容自动分配新文件名")
    args = parser.parse_args(argv)

    if not (args.file or args.scan_dir or args.dedupe_dir):
        parser.error("至少需要提供 --file、--scan-dir 或 --dedupe-dir 之一")

    _, papers = paper_map(load_json(args.papers))
    output_dir = os.path.abspath(args.output_dir)
    os.makedirs(output_dir, exist_ok=True)
    existing = load_json(args.report) if os.path.isfile(args.report) else []
    by_id = {str(item.get("paper_id")): item for item in existing if item.get("paper_id")}

    assignments = [parse_assignment(value) for value in args.file]
    if args.scan_dir:
        candidates = scan_unregistered(args.scan_dir, papers, by_id, output_dir,
                                       content_match=args.content_match)
        if not candidates:
            print("扫漏：未发现匹配台账的漏登记文献。")
        else:
            seen_auto = set()
            for path, hits in candidates:
                label = ", ".join("%s(%s,score=%d)" % (pid, fmt, sc) for pid, sc, fmt in hits)
                print("扫漏候选: %s -> %s" % (os.path.basename(path), label))
                if args.auto_register and len(hits) == 1 and hits[0][1] >= 2 and hits[0][0] not in seen_auto:
                    assignments.append((hits[0][0], path))
                    seen_auto.add(hits[0][0])

    failed = 0
    if assignments:
        ids = [paper_id for paper_id, _ in assignments]
        if len(ids) != len(set(ids)):
            raise ValueError("同一次登记中 paper_id 重复")
        for paper_id, source in assignments:
            if paper_id not in papers:
                entry = {
                    "paper_id": paper_id, "status": "failed",
                    "identity_status": "pending", "path": "",
                    "reason": "papers.json 中无此编号",
                }
            else:
                entry = register_one(papers[paper_id], source, output_dir, replace=args.replace)
            failed_now = entry["status"] not in ("basic_valid", "caj_manual_only")
            previous = by_id.get(paper_id)
            previous_valid = (previous and previous.get("status") in ("basic_valid", "caj_manual_only")
                              and os.path.isfile(previous.get("path") or ""))
            if not (failed_now and previous_valid):
                by_id[paper_id] = entry
            if failed_now:
                failed += 1
                if previous_valid:
                    print("%-8s %-15s 登记失败，保留原有有效记录：%s" %
                          (paper_id, previous["status"], entry["reason"]))
                else:
                    print("%-8s %-15s %-6s %s" % (
                        paper_id, entry["status"], entry.get("format", ""), entry["reason"]))
            else:
                print("%-8s %-15s %-6s %s" % (
                    paper_id, entry["status"], entry.get("format", ""), entry["reason"]))
        report = [by_id[pid] for pid in sorted(by_id, key=natural_id_key)]
        atomic_write_json(args.report, report)
        print("登记完成（失败 %d）；basic_valid 须继续运行 audit_pdf.py 核验身份。" % failed)

    if args.dedupe_dir:
        duplicates = dedupe_directory(args.dedupe_dir, output_dir, apply=args.apply)
        action = "已删除重复原件" if args.apply else "dry-run 检测到重复原件（加 --apply 删除）"
        print("%s: %d 个" % (action, len(duplicates)))
        for dup, kept in duplicates:
            print("  - %s  ==  %s" % (os.path.basename(dup), os.path.basename(kept)))

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
