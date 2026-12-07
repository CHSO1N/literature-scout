#!/usr/bin/env python3
"""登记浏览器或用户已下载的 PDF，使其进入同一验收管线。

用法：
    python3 register_pdf.py --papers papers.json --output-dir PDF \
      --report PDF/download_report.json \
      --file R01=/path/to/downloaded.pdf --file R02=/path/to/another.pdf

只复制文件，不移动或删除原文件。basic_valid 后仍须运行 audit_pdf.py。
"""
import argparse
import os
import re

from fetch_pdfs import basic_pdf_check, safe_name, sha256_file
from pipeline_common import atomic_write_json, load_json


def paper_index(data):
    papers = data.get("papers", []) if isinstance(data, dict) else data
    result = {}
    for paper in papers:
        paper_id = str(paper["paper_id"])
        if paper_id in result:
            raise ValueError("papers.json 中 paper_id 重复：%s" % paper_id)
        result[paper_id] = paper
    return result


def parse_assignment(value):
    if "=" not in value:
        raise ValueError("--file 必须为 Rxx=/path/file.pdf")
    paper_id, path = value.split("=", 1)
    if not paper_id.strip() or not path.strip():
        raise ValueError("--file 的编号和路径不能为空")
    return paper_id.strip(), os.path.abspath(os.path.expanduser(path.strip()))


def output_name(paper):
    authors = paper.get("authors") or []
    first_author = re.sub(r"\s+", "", authors[0])[:20] if authors else "佚名"
    year = str(paper.get("year") or "年份待核")
    short_title = (paper.get("title") or "标题待核")[:55]
    return safe_name("%s_%s%s_%s" % (paper["paper_id"], first_author, year, short_title)) + ".pdf"


def register_one(paper, source, output_dir):
    paper_id = paper["paper_id"]
    entry = {
        "paper_id": paper_id,
        "name": output_name(paper),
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
    try:
        if paper.get("metadata_status") != "metadata_verified":
            raise ValueError("题录未 metadata_verified")
        if not os.path.isfile(source):
            raise ValueError("源文件不存在")
        entry["bytes"] = basic_pdf_check(source)
        entry["sha256"] = sha256_file(source)
        target = os.path.join(output_dir, entry["name"])
        if os.path.abspath(source) != os.path.abspath(target):
            temporary = target + ".tmp"
            with open(source, "rb") as src, open(temporary, "wb") as dst:
                for block in iter(lambda: src.read(1024 * 1024), b""):
                    dst.write(block)
            if sha256_file(temporary) != entry["sha256"]:
                os.unlink(temporary)
                raise ValueError("复制后 SHA-256 不一致")
            os.replace(temporary, target)
        entry.update(status="basic_valid", path=os.path.abspath(target))
    except Exception as exc:
        entry["reason"] = "%s: %s" % (type(exc).__name__, exc)
    return entry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--papers", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--file", action="append", required=True,
                        help="Rxx=/path/to/file.pdf，可重复")
    args = parser.parse_args()
    papers = paper_index(load_json(args.papers))
    os.makedirs(args.output_dir, exist_ok=True)
    assignments = [parse_assignment(value) for value in args.file]
    ids = [paper_id for paper_id, _ in assignments]
    if len(ids) != len(set(ids)):
        raise ValueError("同一次登记中 paper_id 重复")

    existing = load_json(args.report) if os.path.isfile(args.report) else []
    by_id = {str(item.get("paper_id")): item for item in existing}
    for paper_id, source in assignments:
        if paper_id not in papers:
            entry = {"paper_id": paper_id, "status": "failed",
                     "identity_status": "pending", "path": "",
                     "reason": "papers.json 中无此编号"}
        else:
            entry = register_one(papers[paper_id], source, os.path.abspath(args.output_dir))
        by_id[paper_id] = entry
        print("%-8s %-11s %s" % (paper_id, entry["status"], entry["reason"]))
    report = list(by_id.values())
    atomic_write_json(args.report, report)
    print("登记完成；basic_valid 仍须 audit_pdf.py 做身份核验。")
    return 0


if __name__ == "__main__":
    main()
