#!/usr/bin/env python3
"""下载论文 PDF 并做基础文件验收（纯标准库，增量合并＋跨域名并发＋三级回退）。

basic_valid 不表示 PDF 是目标论文；必须继续运行 audit_pdf.py 做身份核验。

三级回退链（针对防盗链/TLS 指纹/网络闪断）：
1. urllib（Chrome UA + 同域 Referer）
2. 系统 curl（Chrome UA + --retry 2）
3. 系统 curl（干净默认 UA、无 Referer + --retry 2，绕过 UA/TLS 指纹冲突如 DSpace/Cloudflare）
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from pipeline_common import (
    MAX_PDF_BYTES,
    PermanentPdfError,
    TransientDownloadError,
    atomic_write_json,
    basic_pdf_check,
    canonical_pdf_name,
    file_sha256,
    is_non_preferred_version,
    load_json,
    natural_id_key,
    paper_map,
    safe_name,
    validate_paper_contract,
)

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
TIMEOUT = 90
CHUNK = 1024 * 1024
HOST_INTERVAL = 1.5
RETRY_HTTP = {401, 403, 429, 500, 502, 503, 504}


class DomainRateLimiter:
    """按域名限流，保证同域名礼貌间隔，不同域名可并行。"""

    def __init__(self, interval=HOST_INTERVAL):
        self.interval = interval
        self._guard = threading.Lock()
        self._locks = {}
        self._last = {}

    def wait(self, url):
        host = urllib.parse.urlparse(url).netloc.casefold() or "default"
        with self._guard:
            lock = self._locks.setdefault(host, threading.Lock())
        with lock:
            now = time.monotonic()
            prev = self._last.get(host)
            if prev is not None:
                gap = self.interval - (now - prev)
                if gap > 0:
                    time.sleep(gap)
            self._last[host] = time.monotonic()


def validate_url(url):
    parsed = urllib.parse.urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise PermanentPdfError("仅允许有效的 http/https PDF 地址")


def _same_host(url_a, url_b):
    if not url_a or not url_b:
        return False
    ha = urllib.parse.urlparse(url_a).netloc.casefold()
    hb = urllib.parse.urlparse(url_b).netloc.casefold()
    return bool(ha and hb and ha == hb)


def build_headers(item):
    headers = {"User-Agent": UA, "Accept": "application/pdf,*/*"}
    if item.get("referer"):
        headers["Referer"] = item["referer"]
    headers.update(item.get("headers") or {})
    return headers


def download_urllib(url, path, headers):
    validate_url(url)
    request = urllib.request.Request(url, headers=headers)
    context = ssl.create_default_context()
    with urllib.request.urlopen(request, timeout=TIMEOUT, context=context) as response:
        length = response.headers.get("Content-Length")
        if length and length.isdigit() and int(length) > MAX_PDF_BYTES:
            raise PermanentPdfError("服务器声明文件超过 150MB，拒绝下载")
        total = 0
        with open(path, "wb") as handle:
            while True:
                block = response.read(CHUNK)
                if not block:
                    break
                total += len(block)
                if total > MAX_PDF_BYTES:
                    raise PermanentPdfError("文件超过 150MB，已中止且不会保存为成功")
                handle.write(block)
        return {
            "final_url": response.geturl(),
            "http_status": getattr(response, "status", None),
            "content_type": response.headers.get("Content-Type", ""),
            "content_length": int(length) if length and length.isdigit() else None,
        }


def download_curl(url, path, headers, plain_curl=False):
    validate_url(url)
    marker = "\n__FETCH_META__\n"
    command = ["curl", "-sSL", "--fail", "--retry", "2", "--retry-delay", "2",
               "--max-time", str(TIMEOUT)]
    if not plain_curl:
        command += ["-A", UA, "-H", "Accept: application/pdf,*/*"]
        for key, value in headers.items():
            if key.lower() in ("user-agent", "accept"):
                continue
            command += ["-H", "%s: %s" % (key, value)]
    command += ["-w", marker + "%{url_effective}\n%{http_code}\n%{content_type}",
                "-o", path, url]
    result = subprocess.run(command, capture_output=True, text=True,
                            timeout=TIMEOUT + 25)
    if result.returncode != 0:
        raise TransientDownloadError(
            "curl exit %d: %s" % (result.returncode, (result.stderr or "").strip()[-500:]))
    parts = result.stdout.split(marker)
    meta = parts[1].splitlines() if len(parts) == 2 else []
    if os.path.getsize(path) > MAX_PDF_BYTES:
        raise PermanentPdfError("文件超过 150MB，已删除临时文件")
    return {
        "final_url": meta[0] if meta else url,
        "http_status": int(meta[1]) if len(meta) > 1 and meta[1].isdigit() else None,
        "content_type": meta[2] if len(meta) > 2 else "",
        "content_length": None,
    }


def download(url, path, headers, mode="urllib"):
    if mode == "curl_chrome":
        return download_curl(url, path, headers, plain_curl=False)
    if mode == "curl_plain":
        return download_curl(url, path, headers, plain_curl=True)
    try:
        return download_urllib(url, path, headers)
    except urllib.error.HTTPError as exc:
        if exc.code not in RETRY_HTTP:
            raise
    except urllib.error.URLError as exc:
        if "CERTIFICATE" not in str(exc).upper():
            raise
    if os.path.exists(path):
        os.unlink(path)
    return download_curl(url, path, headers, plain_curl=False)


def unique_path(outdir, filename, paper_id, used, lock=None):
    base = os.path.join(outdir, filename)
    stem, ext = os.path.splitext(base)

    def _allocate():
        candidate = base
        counter = 1
        while candidate.lower() in used or os.path.exists(candidate):
            suffix = ("%s_%d" % (paper_id, counter)) if paper_id else str(counter + 1)
            candidate = "%s_%s%s" % (stem, suffix, ext)
            counter += 1
        used.add(candidate.lower())
        return candidate

    if lock is not None:
        with lock:
            return _allocate()
    return _allocate()


def items_from_papers(papers_data, existing_by_id=None, overwrite=False):
    """从 papers.json 确定性生成待下载 items（仅 metadata_verified、首选版本、含 oa_url）。

    注意：仅当 official_url 与 oa_url 同域名时才自动填 Referer，避免跨站 Referer 触发 403。
    """
    _, papers = paper_map(papers_data)
    existing_by_id = existing_by_id or {}
    items = []
    for pid in sorted(papers, key=natural_id_key):
        paper = papers[pid]
        if paper.get("metadata_status") != "metadata_verified":
            continue
        contract_errors = validate_paper_contract(paper)
        if contract_errors:
            raise ValueError("%s 题录契约未通过：%s" % (pid, "；".join(contract_errors)))
        if is_non_preferred_version(paper):
            continue
        url = (paper.get("oa_url") or "").strip()
        if not url:
            continue
        old = existing_by_id.get(pid)
        if (not overwrite and old and old.get("status") in ("basic_valid", "caj_manual_only")
                and old.get("path") and os.path.isfile(old["path"])):
            continue
        stem = os.path.splitext(canonical_pdf_name(paper))[0]
        item = {
            "paper_id": pid,
            "name": stem,
            "url": url,
            "expected_title": paper.get("title"),
            "expected_authors": paper.get("authors", []),
            "expected_doi": paper.get("doi"),
            "document_type": paper.get("document_type"),
        }
        official = paper.get("official_url")
        if _same_host(official, url):
            item["referer"] = official
        items.append(item)
    return items


def _already_valid(existing_entry):
    if not existing_entry or existing_entry.get("status") != "basic_valid":
        return False
    path = existing_entry.get("path") or ""
    if not path or not os.path.isfile(path):
        return False
    expected_sha = existing_entry.get("sha256")
    if expected_sha and file_sha256(path) != expected_sha:
        return False
    return True


def process_item(item, outdir, used_names, name_lock=None, limiter=None):
    paper_id = str(item.get("paper_id") or "").strip()
    if not paper_id:
        raise PermanentPdfError("每个下载项必须有稳定 paper_id")
    filename = safe_name(item.get("name") or paper_id) + ".pdf"
    path = unique_path(outdir, filename, paper_id, used_names, lock=name_lock)
    entry = {
        "paper_id": paper_id,
        "name": os.path.basename(path),
        "format": "pdf",
        "url": item.get("url") or "",
        "expected_title": item.get("expected_title"),
        "expected_authors": item.get("expected_authors", []),
        "expected_doi": item.get("expected_doi"),
        "status": "failed",
        "identity_status": "pending",
        "reason": "",
        "bytes": 0,
        "sha256": "",
        "path": "",
    }
    headers = build_headers(item)
    last_error = None
    modes = ("urllib", "curl_chrome", "curl_plain")
    for idx, mode in enumerate(modes):
        fd, temp_path = tempfile.mkstemp(prefix=".download_", dir=outdir)
        os.close(fd)
        try:
            if limiter is not None:
                limiter.wait(entry["url"])
            metadata = download(entry["url"], temp_path, headers, mode=mode)
            size = basic_pdf_check(temp_path)
            declared = metadata.get("content_length")
            if declared and size != declared:
                raise TransientDownloadError(
                    "截断：实际 %dB ≠ Content-Length %dB" % (size, declared))
            entry["bytes"] = size
            entry["sha256"] = file_sha256(temp_path)
            os.replace(temp_path, path)
            entry.update(metadata, status="basic_valid", reason="", path=path,
                         fetch_mode=mode)
            return entry
        except Exception as exc:
            last_error = exc
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            if isinstance(exc, PermanentPdfError):
                break
            if idx < len(modes) - 1:
                time.sleep(1.5)
    entry["reason"] = "%s: %s" % (type(last_error).__name__, last_error)
    return entry


def run_fetch(items, outdir, report_path, overwrite=False, workers=4):
    outdir = os.path.abspath(outdir)
    report_path = os.path.abspath(report_path)
    os.makedirs(outdir, exist_ok=True)
    os.makedirs(os.path.dirname(report_path), exist_ok=True)

    existing = load_json(report_path) if os.path.isfile(report_path) else []
    by_id = {str(entry.get("paper_id")): entry for entry in existing if entry.get("paper_id")}
    used_names = {entry["path"].lower() for entry in by_id.values() if entry.get("path")}
    name_lock = threading.Lock()
    limiter = DomainRateLimiter()

    to_run = []
    seen_ids = set()
    skipped = 0
    for item in items:
        paper_id = str(item.get("paper_id") or "").strip()
        if not paper_id:
            continue
        if paper_id in seen_ids:
            by_id[paper_id] = {
                "paper_id": paper_id, "status": "failed",
                "identity_status": "pending", "path": "",
                "reason": "items.json 中 paper_id 重复",
            }
            continue
        seen_ids.add(paper_id)
        if not overwrite and _already_valid(by_id.get(paper_id)):
            skipped += 1
            continue
        to_run.append(item)

    max_workers = max(1, min(int(workers or 1), len(to_run) or 1))
    completed = 0
    if max_workers == 1:
        for item in to_run:
            entry = process_item(item, outdir, used_names, name_lock, limiter)
            by_id[entry["paper_id"]] = entry
            completed += 1
            print("[%d/%d] %-11s %-8s %s" %
                  (completed, len(to_run), entry["status"], entry["paper_id"], entry["reason"]))
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(process_item, item, outdir, used_names, name_lock, limiter): item
                for item in to_run
            }
            for future in as_completed(futures):
                entry = future.result()
                by_id[entry["paper_id"]] = entry
                completed += 1
                print("[%d/%d] %-11s %-8s %s" %
                      (completed, len(to_run), entry["status"], entry["paper_id"], entry["reason"]))

    report = [by_id[pid] for pid in sorted(by_id, key=natural_id_key)]
    atomic_write_json(report_path, report)
    valid = sum(entry.get("status") == "basic_valid" for entry in report)
    print("基础验收: %d/%d（本次执行 %d，复用已有 %d）；身份仍待 audit_pdf.py 核验。报告: %s" %
          (valid, len(report), len(to_run), skipped, report_path))
    return report


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("positional", nargs="*",
                        help="兼容旧用法: items.json output_dir [report.json]")
    parser.add_argument("--items", help="items.json 路径")
    parser.add_argument("--from-papers", help="直接从 papers.json 自动筛选 oa_url 生成下载清单")
    parser.add_argument("--items-output", help="配合 --from-papers 时写出生成的 items.json")
    parser.add_argument("--output-dir", help="全文输出目录")
    parser.add_argument("--report", help="download_report.json 路径")
    parser.add_argument("--overwrite", action="store_true", help="强制重下已有 basic_valid 条目")
    parser.add_argument("--workers", type=int, default=4, help="跨域名并发数（默认 4）")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    pos = args.positional
    items_path = args.items or (pos[0] if len(pos) >= 1 and not args.from_papers else None)
    outdir = args.output_dir or (pos[1] if len(pos) >= 2 else None)
    report_path = args.report or (pos[2] if len(pos) >= 3 else None)

    if not outdir or (not items_path and not args.from_papers):
        print(__doc__)
        return 1
    if not report_path:
        report_path = os.path.join(os.path.abspath(outdir), "download_report.json")

    if args.from_papers:
        existing = load_json(report_path) if os.path.isfile(report_path) else []
        existing_by_id = {str(e.get("paper_id")): e for e in existing if e.get("paper_id")}
        items = items_from_papers(load_json(args.from_papers), existing_by_id,
                                  overwrite=args.overwrite)
        if args.items_output:
            atomic_write_json(args.items_output, items)
    else:
        items = load_json(items_path)
        if not isinstance(items, list):
            raise ValueError("items.json 必须是数组")

    report = run_fetch(items, outdir, report_path, overwrite=args.overwrite, workers=args.workers)
    failed = [entry for entry in report
              if entry.get("status") not in ("basic_valid", "caj_manual_only")]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
