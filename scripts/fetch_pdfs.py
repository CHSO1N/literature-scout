#!/usr/bin/env python3
"""下载论文 PDF 并做基础文件验收（仅标准库）。

basic_valid 不表示 PDF 是目标论文；必须继续运行 audit_pdf.py 做身份核验。

用法:
    python3 fetch_pdfs.py items.json output_dir [report.json]

items.json:
    [{"paper_id":"R01", "name":"R01_张三2024_短标题",
      "url":"https://.../paper.pdf", "expected_title":"...",
      "expected_authors":["..."], "expected_doi":"...",
      "referer":"https://.../landing.html",   # 可选：防盗链站点必需
      "headers":{"X-Token":"..."}}]            # 可选：额外请求头

健壮性（实测教训固化）:
- 默认完整 Chrome UA；可选 Referer/headers 应对 403 防盗链（如 IDEALS）。
- Content-Length 与实际字节不符判为截断，自动改用系统 curl 重下（不关证书验证）。
- urllib 遇 401/403/503 等 HTTP 错误自动回退 curl 一次。
"""
import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
MIN_BYTES = 10 * 1024
MAX_BYTES = 150 * 1024 * 1024
TIMEOUT = 90
CHUNK = 1024 * 1024
RETRY_HTTP = {401, 403, 429, 500, 502, 503, 504}


def safe_name(name):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", str(name)).strip(" ._")
    return name[:120].rstrip(" ._") or "paper"


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_url(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("仅允许有效的 http/https PDF 地址")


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
        if length and int(length) > MAX_BYTES:
            raise ValueError("服务器声明文件超过 150MB，拒绝下载")
        total = 0
        with open(path, "wb") as handle:
            while True:
                block = response.read(CHUNK)
                if not block:
                    break
                total += len(block)
                if total > MAX_BYTES:
                    raise ValueError("文件超过 150MB，已中止且不会保存为成功")
                handle.write(block)
        return {
            "final_url": response.geturl(),
            "http_status": getattr(response, "status", None),
            "content_type": response.headers.get("Content-Type", ""),
            "content_length": int(length) if length and length.isdigit() else None,
        }


def download_curl(url, path, headers):
    validate_url(url)
    marker = "\n__FETCH_META__\n"
    command = ["curl", "-sSL", "--fail", "--max-time", str(TIMEOUT), "-A", UA,
               "-H", "Accept: application/pdf,*/*"]
    for key, value in headers.items():
        if key.lower() in ("user-agent", "accept"):
            continue
        command += ["-H", "%s: %s" % (key, value)]
    command += ["-w", marker + "%{url_effective}\n%{http_code}\n%{content_type}",
                "-o", path, url]
    result = subprocess.run(command, capture_output=True, text=True,
                            timeout=TIMEOUT + 15)
    if result.returncode != 0:
        raise RuntimeError("curl exit %d: %s" % (result.returncode, result.stderr[-500:]))
    parts = result.stdout.split(marker)
    meta = parts[1].splitlines() if len(parts) == 2 else []
    if os.path.getsize(path) > MAX_BYTES:
        raise ValueError("文件超过 150MB，已删除临时文件")
    return {
        "final_url": meta[0] if meta else url,
        "http_status": int(meta[1]) if len(meta) > 1 and meta[1].isdigit() else None,
        "content_type": meta[2] if len(meta) > 2 else "",
        "content_length": None,
    }


def download(url, path, headers, force_curl=False):
    if force_curl:
        return download_curl(url, path, headers)
    try:
        return download_urllib(url, path, headers)
    except urllib.error.HTTPError as exc:
        if exc.code not in RETRY_HTTP:
            raise
    except urllib.error.URLError as exc:
        if "CERTIFICATE" not in str(exc).upper():
            raise
    # 证书链不完整或防盗链/限流 HTTP 错误：回退系统 curl（不关闭证书验证）。
    if os.path.exists(path):
        os.unlink(path)
    return download_curl(url, path, headers)


def basic_pdf_check(path):
    size = os.path.getsize(path)
    if size < MIN_BYTES:
        raise ValueError("文件过小(%dB)，疑似摘要、拦截页或不完整文件" % size)
    if size > MAX_BYTES:
        raise ValueError("文件超过 150MB")
    with open(path, "rb") as handle:
        prefix = handle.read(1024)
        handle.seek(max(0, size - 4096))
        suffix = handle.read()
    header = prefix.find(b"%PDF-")
    if header < 0:
        raise ValueError("非 PDF 内容（可能是登录页/HTML/CAJ）")
    if b"<html" in prefix[:header].lower() or b"<!doctype" in prefix[:header].lower():
        raise ValueError("PDF 文件头前存在 HTML，疑似伪装内容")
    if b"%%EOF" not in suffix:
        raise ValueError("文件尾缺少 %%EOF，疑似截断 PDF")
    return size


def unique_path(outdir, filename, paper_id, used):
    base = os.path.join(outdir, filename)
    candidate = base
    counter = 2
    while candidate.lower() in used:
        stem, ext = os.path.splitext(base)
        suffix = paper_id or str(counter)
        candidate = "%s_%s%s" % (stem, suffix, ext)
        counter += 1
    used.add(candidate.lower())
    return candidate


def process_item(item, outdir, used_names):
    paper_id = str(item.get("paper_id") or "").strip()
    if not paper_id:
        raise ValueError("每个下载项必须有稳定 paper_id")
    filename = safe_name(item.get("name") or paper_id) + ".pdf"
    path = unique_path(outdir, filename, paper_id, used_names)
    entry = {
        "paper_id": paper_id,
        "name": os.path.basename(path),
        "url": item["url"],
        "expected_title": item.get("expected_title"),
        "expected_authors": item.get("expected_authors", []),
        "expected_doi": item.get("expected_doi"),
        "status": "failed",
        "identity_status": "pending",
        "reason": "",
        "bytes": 0,
        "sha256": "",
        "path": ""
    }
    headers = build_headers(item)
    last_error = None
    for attempt in (1, 2):
        fd, temp_path = tempfile.mkstemp(prefix=".download_", dir=outdir)
        os.close(fd)
        try:
            metadata = download(item["url"], temp_path, headers,
                                force_curl=(attempt == 2))
            size = basic_pdf_check(temp_path)
            declared = metadata.get("content_length")
            if declared and size != declared:
                raise IOError("截断：实际 %dB ≠ Content-Length %dB" % (size, declared))
            entry["bytes"] = size
            entry["sha256"] = sha256_file(temp_path)
            os.replace(temp_path, path)
            entry.update(metadata, status="basic_valid", reason="", path=path)
            return entry
        except Exception as exc:
            last_error = exc
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            # 文件结构、类型、大小、URL 等确定性错误重试无意义。
            if isinstance(exc, ValueError):
                break
            if attempt == 1:
                time.sleep(3)
    entry["reason"] = "%s: %s" % (type(last_error).__name__, last_error)
    return entry


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    with open(sys.argv[1], encoding="utf-8") as handle:
        items = json.load(handle)
    if not isinstance(items, list):
        raise ValueError("items.json 必须是数组")
    outdir = os.path.abspath(sys.argv[2])
    report_path = (os.path.abspath(sys.argv[3]) if len(sys.argv) > 3
                   else os.path.join(outdir, "download_report.json"))
    os.makedirs(outdir, exist_ok=True)
    os.makedirs(os.path.dirname(report_path), exist_ok=True)
    seen_ids = set()
    report = []
    used_names = set()
    for index, item in enumerate(items, 1):
        paper_id = str(item.get("paper_id") or "")
        if paper_id in seen_ids:
            entry = {"paper_id": paper_id, "status": "failed",
                     "identity_status": "pending", "path": "",
                     "reason": "items.json 中 paper_id 重复"}
        else:
            seen_ids.add(paper_id)
            entry = process_item(item, outdir, used_names)
        report.append(entry)
        print("[%d/%d] %-11s %-8s %s" %
              (index, len(items), entry["status"], paper_id, entry["reason"]))
        time.sleep(1.5)
    temp_report = report_path + ".tmp"
    with open(temp_report, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    os.replace(temp_report, report_path)
    valid = sum(entry["status"] == "basic_valid" for entry in report)
    print("基础验收: %d/%d；身份仍待 audit_pdf.py 核验。报告: %s" %
          (valid, len(items), report_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())