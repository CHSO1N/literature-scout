#!/usr/bin/env python3
"""零 LLM 转抄的批量题录导入器（纯标准库，支持 RIS / RefWorks / CNKI / 万方 / NoteExpress / BibTeX / CSV / JSON）。

将知网/万方/维普/NoteExpress/Zotero/EndNote 导出的题录文件秒级解析、去重、核验并合并写入 papers.json，
同时将原始导出文件归档至 03_工作底稿/imports/ 并以文件 SHA-256 作为可审计 verification_sources。
"""
import csv
import io
import json
import os
import re
import shutil

from pipeline_common import (
    atomic_write_json,
    file_sha256,
    load_json,
    natural_id_key,
    normalize_doi,
    normalize_text,
    paper_map,
    validate_paper_contract,
)

# 内置版本化核心期刊参考表（区分 A+ 顶刊 与 A 一般 CSSCI/北大核心；未命中或跨期须人工复核，绝不编造）
JOURNAL_AUTHORITY_VERSION = "2024.2"
JOURNAL_AUTHORITY_NOTE = "内置核心期刊参考表 v2024.2（参考 CSSCI 2023-2024 / CLSCI / 北大核心参考名录；早年或跨期收录须人工核实）"

_CORE_A_PLUS_VENUES = {
    # 社科 / 法学 / 历史学公认顶级权威期刊（A+，5.0 分）
    "中国社会科学", "中国法学", "法学研究", "中外法学", "清华法学", "法学家",
    "政法论坛", "法商研究", "现代法学", "法学", "法制与社会发展", "环球法律评论",
    "历史研究", "中国史研究", "近代史研究", "世界历史", "文史", "中华文史论丛", "唐研究",
    "北京大学学报哲学社会科学版", "中国人民大学学报", "清华大学学报哲学社会科学版",
    "复旦学报社会科学版", "南京大学学报哲学人文科学社会科学",
    "harvardlawreview", "yalelawjournal", "stanfordlawreview", "columbialawreview",
    "toungpao", "harvardjournalofasiaticstudies", "journalofasianstudies",
    "lawandhistoryreview", "americanjournalofcomparativelaw",
}

# 规范化后的核心期刊名集合（一般 CSSCI / 北大核心 / 专业核心期刊，A 级 4.5 分）
_CORE_A_VENUES = {
    "当代法学", "比较法研究", "法学评论", "法律科学", "法律科学西北政法大学学报",
    "法律科学西北政法学院学报", "华东政法大学学报", "政治与法律", "东方法学",
    "法学论坛", "国家检察官学院学报", "行政法学研究", "中国刑事法杂志", "证据科学",
    "法治研究", "南大法学", "中国法律评论", "法学杂志", "人民司法", "法律适用",
    "知识产权", "国际法研究", "武大国际法评论", "财经法学", "交大法学", "北方法学",
    "中国人民公安大学学报社会科学版", "中国政法大学学报", "南京大学法律评论",
    "史学月刊", "史学集刊", "史学史研究", "中国经济史研究", "清史研究",
    "敦煌研究", "敦煌学辑刊", "文史哲", "文献", "史林", "安徽史学", "中国历史地理论丛",
    "社会科学战线", "学术研究", "学术月刊", "江苏社会科学", "江西社会科学",
    "江海学刊", "浙江社会科学", "学习与探索", "人文杂志", "社会科学研究", "思想战线",
    "开放时代", "读书", "求是学刊", "探索与争鸣", "前线",
    "武汉大学学报哲学社会科学版", "浙江大学学报人文社会科学版", "北京师范大学学报社会科学版",
    "中山大学学报社会科学版", "南开学报哲学社会科学版", "吉林大学社会科学学报",
    "四川大学学报哲学社会科学版", "厦门大学学报哲学社会科学版", "华东师范大学学报哲学社会科学版",
    "湖南科技大学学报社会科学版", "辽宁大学学报哲学社会科学版", "郑州大学学报哲学社会科学版",
    "journalofchineselaw",
}

_DOC_TYPE_MAP = {
    "jour": "article", "j": "article", "journal article": "article", "article": "article",
    "期刊": "article", "期刊论文": "article", "学术期刊": "article", "cjfd": "article", "ccjd": "article",
    "thesis": "dissertation", "thes": "dissertation", "dissertation": "dissertation",
    "d": "dissertation", "学位论文": "dissertation", "cdmd": "dissertation",
    "phdthesis": "doctoral_thesis", "doctoral": "doctoral_thesis", "博士": "doctoral_thesis", "博士论文": "doctoral_thesis",
    "mastersthesis": "masters_thesis", "master": "masters_thesis", "硕士": "masters_thesis", "硕士论文": "masters_thesis",
    "conf": "conference", "cpaper": "conference", "inproceedings": "conference", "c": "conference", "会议": "conference",
    "book": "book_chapter", "chap": "book_chapter", "incollection": "book_chapter", "m": "book_chapter",
    "preprint": "preprint", "working paper": "preprint",
}


def lookup_authority_level(venue, document_type, explicit_badges=None):
    """依据显式数据库标签或内置参考表返回 (authority_level, authority_basis)。"""
    badges = [str(b).strip() for b in (explicit_badges or []) if str(b).strip()]
    badge_upper = " ".join(badges).upper()
    norm_venue = normalize_text(re.sub(r"[《》<>（）()·.\s]", "", venue or ""))
    if norm_venue and norm_venue in _CORE_A_PLUS_VENUES:
        return "A+", "%s（匹配顶级权威刊：%s）" % (JOURNAL_AUTHORITY_NOTE, venue)
    if any(tag in badge_upper for tag in ("CSSCI", "CLSCI", "北大核心", "SSCI", "SCI", "AHCI", "A&HCI")):
        return "A", "导出题录标明核心收录（%s）" % "、".join(badges)
    dt = (document_type or "").lower()
    if dt == "doctoral_thesis":
        return "C", "博士学位论文（导出题录识别）"
    if dt == "masters_thesis":
        return "D", "硕士学位论文（导出题录识别）"
    if dt == "dissertation":
        return "C", "学位论文（导出题录识别，博/硕级别待核实）"
    if dt == "preprint":
        return "E", "预印本/工作论文"
    if norm_venue and norm_venue in _CORE_A_VENUES:
        return "A", "%s（匹配核心刊：%s）" % (JOURNAL_AUTHORITY_NOTE, venue)
    if badges:
        return "B", "导出题录标注：%s（非 CSSCI/北大核心或待核实）" % "、".join(badges)
    return "B", "普通期刊或核心收录状态待核实"


def _clean_year(raw):
    m = re.search(r"(19\d{2}|20\d{2})", str(raw or ""))
    return int(m.group(1)) if m else None


def _split_authors(raw):
    if not raw:
        return []
    if isinstance(raw, list):
        out = []
        for item in raw:
            out.extend(_split_authors(item))
        return out
    text = str(raw).strip()
    parts = re.split(r"[;；、\n]|(?:\s+and\s+)", text)
    if len(parts) == 1 and "," in text:
        # 区分中文逗号多作者与英文 "Family, Given"
        if any(0x4E00 <= ord(c) <= 0x9FFF for c in text):
            parts = text.split(",")
    cleaned = []
    for p in parts:
        p = p.strip().strip(".,;；")
        if p and p not in cleaned:
            cleaned.append(p)
    return cleaned


def _infer_doc_type(raw_type, venue="", title="", degree_hint=""):
    hint = " ".join(str(x or "") for x in (raw_type, degree_hint)).strip()
    low = hint.lower()
    if "博士" in hint or "phd" in low or "doctoral" in low:
        return "doctoral_thesis"
    if "硕士" in hint or "master" in low:
        return "masters_thesis"
    for key, mapped in _DOC_TYPE_MAP.items():
        if low == key or (len(key) >= 2 and key in low):
            return mapped
    if venue and any(k in venue for k in ("大学", "学院", "研究院")) and "学报" not in venue and "评论" not in venue:
        return "dissertation"
    return "article"


def _parse_ris(text):
    records = []
    cur = {}
    last_tag = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        m = re.match(r"^([A-Z0-9]{2})\s{1,2}-\s?(.*)$", line)
        if m:
            tag, val = m.group(1), m.group(2).strip()
            if tag == "ER":
                if cur:
                    records.append(cur)
                    cur = {}
                last_tag = None
                continue
            cur.setdefault(tag, []).append(val)
            last_tag = tag
        elif last_tag and cur.get(last_tag):
            cur[last_tag][-1] += " " + line.strip()
    if cur:
        records.append(cur)
    out = []
    for r in records:
        title = (r.get("TI") or r.get("T1") or [""])[0].strip()
        if not title:
            continue
        authors = _split_authors(r.get("AU") or r.get("A1") or [])
        year = _clean_year((r.get("PY") or r.get("Y1") or r.get("DA") or [""])[0])
        venue = (r.get("JO") or r.get("JF") or r.get("T2") or r.get("PB") or [""])[0].strip()
        sp = (r.get("SP") or [""])[0].strip()
        ep = (r.get("EP") or [""])[0].strip()
        pages = ("%s-%s" % (sp, ep)) if (sp and ep and sp != ep) else (sp or None)
        doi = normalize_doi((r.get("DO") or [""])[0]) or None
        abstract = " ".join(r.get("AB") or r.get("N2") or []).strip() or None
        url = (r.get("UR") or r.get("L1") or [""])[0].strip() or None
        raw_ty = (r.get("TY") or [""])[0]
        doc_type = _infer_doc_type(raw_ty, venue=venue, title=title)
        out.append({
            "title": title, "authors": authors, "year": year, "venue": venue,
            "pages": pages, "document_type": doc_type, "abstract": abstract,
            "doi": doi, "official_url": url, "badges": [],
        })
    return out


def _parse_refworks_or_cnki(text):
    """兼容 RefWorks（RT/T1/A1/YR/JF/OP/AB/DO）与 CNKI/万方键值对导出（Title-题名:/题名:）。"""
    # 先尝试 RefWorks 标签格式（RT / A1 / T1 / YR / JF）
    if re.search(r"^(?:RT|T1|A1)\s+", text, re.M):
        records = []
        cur = {}
        last_tag = None
        for raw_line in text.splitlines():
            line = raw_line.rstrip("\r\n")
            if not line.strip():
                if cur:
                    records.append(cur)
                    cur = {}
                last_tag = None
                continue
            m = re.match(r"^([A-Z][A-Z0-9])\s+(.*)$", line)
            if m:
                tag, val = m.group(1), m.group(2).strip()
                if tag == "RT" and cur:
                    records.append(cur)
                    cur = {}
                cur.setdefault(tag, []).append(val)
                last_tag = tag
            elif last_tag and cur.get(last_tag):
                cur[last_tag][-1] += " " + line.strip()
        if cur:
            records.append(cur)
        out = []
        for r in records:
            title = (r.get("T1") or [""])[0].strip()
            if not title:
                continue
            authors = _split_authors(r.get("A1") or [])
            year = _clean_year((r.get("YR") or [""])[0])
            venue = (r.get("JF") or r.get("T2") or r.get("PB") or r.get("PP") or [""])[0].strip()
            sp = (r.get("SP") or [""])[0].strip()
            ep = (r.get("OP") or r.get("EP") or [""])[0].strip()
            pages = ("%s-%s" % (sp, ep)) if (sp and ep and sp != ep) else (sp or ep or None)
            doi = normalize_doi((r.get("DO") or [""])[0]) or None
            abstract = " ".join(r.get("AB") or []).strip() or None
            url = (r.get("LK") or r.get("UL") or [""])[0].strip() or None
            raw_rt = (r.get("RT") or [""])[0]
            doc_type = _infer_doc_type(raw_rt, venue=venue, title=title)
            out.append({
                "title": title, "authors": authors, "year": year, "venue": venue,
                "pages": pages, "document_type": doc_type, "abstract": abstract,
                "doi": doi, "official_url": url, "badges": [],
            })
        if out:
            return out

    # NoteExpress 格式：{Reference Type}: ... {Title}: ...
    if "{Title}" in text or "{Author}" in text:
        blocks = re.split(r"(?=\{Reference Type\})", text)
        out = []
        for blk in blocks:
            fields = {}
            for m in re.finditer(r"^\{([^}]+)\}\s*[:：]?\s*(.*)$", blk, re.M):
                fields.setdefault(m.group(1).strip().lower(), []).append(m.group(2).strip())
            title = (fields.get("title") or [""])[0].strip()
            if not title:
                continue
            authors = _split_authors(fields.get("author") or [])
            year = _clean_year((fields.get("year") or [""])[0])
            venue = (fields.get("journal") or fields.get("publisher") or [""])[0].strip()
            pages = (fields.get("pages") or [""])[0].strip() or None
            doi = normalize_doi((fields.get("doi") or [""])[0]) or None
            abstract = " ".join(fields.get("abstract") or []).strip() or None
            url = (fields.get("url") or [""])[0].strip() or None
            doc_type = _infer_doc_type((fields.get("reference type") or [""])[0], venue=venue, title=title)
            out.append({
                "title": title, "authors": authors, "year": year, "venue": venue,
                "pages": pages, "document_type": doc_type, "abstract": abstract,
                "doi": doi, "official_url": url, "badges": [],
            })
        if out:
            return out

    # CNKI 自定义导出（Title-题名: / Author-作者:）或万方/维普中文键值（题名:/作者:/刊名:）
    key_map = {
        "title": "title", "题名": "title", "标题": "title", "篇名": "title",
        "author": "authors", "作者": "authors",
        "source": "venue", "文献来源": "venue", "刊名": "venue", "期刊": "venue", "学位授予单位": "venue", "来源": "venue",
        "year": "year", "年": "year", "年份": "year", "出版年": "year", "发表时间": "year",
        "page": "pages", "pages": "pages", "页码": "pages", "起止页码": "pages",
        "doi": "doi", "summary": "abstract", "abstract": "abstract", "摘要": "abstract",
        "srctype": "doc_type", "文献类型": "doc_type", "类型": "doc_type", "学位": "doc_type",
        "url": "official_url", "链接": "official_url", "核心": "badges", "收录": "badges",
    }
    records = []
    cur = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if cur.get("title"):
                records.append(cur)
                cur = {}
            continue
        m = re.match(r"^(?:[A-Za-z]+-)?([\u4e00-\u9fffA-Za-z]+)\s*[:：]\s*(.*)$", line)
        if not m:
            continue
        raw_k = m.group(1).strip().lower()
        val = m.group(2).strip()
        mapped = key_map.get(raw_k)
        if not mapped:
            continue
        if mapped == "title" and cur.get("title"):
            records.append(cur)
            cur = {}
        cur[mapped] = val
    if cur.get("title"):
        records.append(cur)
    out = []
    for r in records:
        venue = r.get("venue") or ""
        out.append({
            "title": r["title"],
            "authors": _split_authors(r.get("authors")),
            "year": _clean_year(r.get("year")),
            "venue": venue,
            "pages": r.get("pages") or None,
            "document_type": _infer_doc_type(r.get("doc_type"), venue=venue, title=r["title"]),
            "abstract": r.get("abstract") or None,
            "doi": normalize_doi(r.get("doi")) or None,
            "official_url": r.get("official_url") or None,
            "badges": _split_authors(r.get("badges")),
        })
    return out


def _parse_bibtex(text):
    out = []
    for m in re.finditer(r"@(\w+)\s*\{\s*([^,]+),([\s\S]*?)\n\s*\}", text):
        etype = m.group(1).lower()
        body = m.group(3)
        fields = {}
        for fm in re.finditer(r"(\w+)\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]*)\"|(\d+))", body):
            k = fm.group(1).lower()
            v = fm.group(2) if fm.group(2) is not None else (fm.group(3) if fm.group(3) is not None else fm.group(4))
            fields[k] = re.sub(r"\s+", " ", (v or "").replace("{", "").replace("}", "")).strip()
        title = fields.get("title") or ""
        if not title:
            continue
        venue = fields.get("journal") or fields.get("booktitle") or fields.get("school") or fields.get("publisher") or ""
        out.append({
            "title": title,
            "authors": _split_authors(fields.get("author")),
            "year": _clean_year(fields.get("year")),
            "venue": venue,
            "pages": (fields.get("pages") or "").replace("--", "-") or None,
            "document_type": _infer_doc_type(etype, venue=venue, title=title),
            "abstract": fields.get("abstract") or None,
            "doi": normalize_doi(fields.get("doi")) or None,
            "official_url": fields.get("url") or None,
            "badges": [],
        })
    return out


def _parse_csv(text, delimiter=","):
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    out = []
    for row in reader:
        norm_row = {str(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        title = norm_row.get("title") or norm_row.get("题名") or norm_row.get("标题") or norm_row.get("篇名") or ""
        if not title:
            continue
        venue = norm_row.get("venue") or norm_row.get("journal") or norm_row.get("期刊") or norm_row.get("来源") or norm_row.get("文献来源") or ""
        raw_type = norm_row.get("document_type") or norm_row.get("type") or norm_row.get("文献类型") or ""
        out.append({
            "title": title,
            "authors": _split_authors(norm_row.get("authors") or norm_row.get("author") or norm_row.get("作者")),
            "year": _clean_year(norm_row.get("year") or norm_row.get("年份") or norm_row.get("年")),
            "venue": venue,
            "pages": norm_row.get("pages") or norm_row.get("页码") or None,
            "document_type": _infer_doc_type(raw_type, venue=venue, title=title),
            "abstract": norm_row.get("abstract") or norm_row.get("摘要") or None,
            "doi": normalize_doi(norm_row.get("doi")) or None,
            "official_url": norm_row.get("official_url") or norm_row.get("url") or norm_row.get("链接") or None,
            "badges": _split_authors(norm_row.get("badges") or norm_row.get("核心") or norm_row.get("收录")),
        })
    return out


def _parse_json_records(text):
    data = json.loads(text)
    rows = data.get("papers") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("title"):
            continue
        venue = str(r.get("venue") or r.get("journal") or r.get("source") or "").strip()
        out.append({
            "title": str(r.get("title")).strip(),
            "authors": _split_authors(r.get("authors") or r.get("author")),
            "year": _clean_year(r.get("year")),
            "venue": venue,
            "pages": str(r["pages"]).strip() if r.get("pages") else None,
            "document_type": _infer_doc_type(r.get("document_type") or r.get("type"), venue=venue, title=r["title"]),
            "abstract": str(r["abstract"]).strip() if r.get("abstract") else None,
            "doi": normalize_doi(r.get("doi")) or None,
            "official_url": str(r["official_url"]).strip() if r.get("official_url") else (str(r.get("url") or "").strip() or None),
            "oa_url": str(r["oa_url"]).strip() if r.get("oa_url") else None,
            "badges": _split_authors(r.get("badges") or r.get("core_tags")),
            "alt_title": r.get("alt_title"),
            "alt_authors": r.get("alt_authors"),
        })
    return out


def parse_bib_file(path):
    """自动探测格式并解析单份题录导出文件，返回 (format_name, records)。"""
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        text = handle.read()
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json" or text.lstrip().startswith(("[", "{")):
        if "{Reference Type}" not in text[:200] and "{Title}" not in text[:200]:
            try:
                return "json", _parse_json_records(text)
            except ValueError:
                pass
    if ext == ".bib" or re.search(r"@(?:article|book|inproceedings|phdthesis|mastersthesis|misc)\s*\{", text, re.I):
        recs = _parse_bibtex(text)
        if recs:
            return "bibtex", recs
    if ext == ".ris" or re.search(r"^TY\s{1,2}-", text, re.M):
        recs = _parse_ris(text)
        if recs:
            return "ris", recs
    if ext in (".csv", ".tsv"):
        return ext.lstrip("."), _parse_csv(text, delimiter="\t" if ext == ".tsv" else ",")
    recs = _parse_refworks_or_cnki(text)
    if recs:
        return "refworks_cnki", recs
    # 兜底尝试 RIS / BibTeX
    for name, fn in (("ris", _parse_ris), ("bibtex", _parse_bibtex)):
        recs = fn(text)
        if recs:
            return name, recs
    return "unknown", []


def _dedup_key(rec):
    doi = normalize_doi(rec.get("doi"))
    if doi:
        return ("doi", doi)
    title = normalize_text(rec.get("title"))[:45]
    first_author = normalize_text((rec.get("authors") or [""])[0])[:16]
    return ("ta", title, first_author)


def _next_paper_num(existing_papers):
    max_num = 0
    for pid in existing_papers:
        m = re.fullmatch(r"R(\d+)", str(pid))
        if m:
            max_num = max(max_num, int(m.group(1)))
    return max_num + 1


def import_bib_files(task_paths_dict, file_paths, auto_authority=True, default_stars=3, dry_run=False):
    """批量导入并合并题录至 papers.json，自动去重、归档原导出文件并记录 SHA-256 核验来源。"""
    papers_path = task_paths_dict["papers"]
    imports_dir = task_paths_dict["imports_dir"]
    if os.path.isfile(papers_path):
        papers_data = load_json(papers_path)
        topic, existing = paper_map(papers_data)
        paper_list = list(papers_data.get("papers", []))
    else:
        spec = load_json(task_paths_dict["task_spec"]) if os.path.isfile(task_paths_dict["task_spec"]) else {}
        topic = spec.get("topic", "")
        existing = {}
        paper_list = []

    by_key = {}
    for p in paper_list:
        by_key[_dedup_key(p)] = p
        # 同时建立无作者标题前缀索引，防止重复导入缺失作者的同一条目
        t_only = ("t", normalize_text(p.get("title"))[:45])
        by_key.setdefault(t_only, p)

    next_num = _next_paper_num(existing)
    added = 0
    enriched = 0
    skipped = 0
    file_summaries = []

    if not dry_run:
        os.makedirs(imports_dir, exist_ok=True)

    for src in file_paths:
        src = os.path.abspath(os.path.expanduser(src))
        if not os.path.isfile(src):
            raise FileNotFoundError("导入文件不存在：%s" % src)
        digest = file_sha256(src)
        fmt, recs = parse_bib_file(src)
        basename = os.path.basename(src)
        source_tag = "import:%s#sha256:%s" % (basename, digest[:12])
        if not dry_run:
            archived = os.path.join(imports_dir, "%s_%s" % (digest[:8], basename))
            if not os.path.isfile(archived):
                shutil.copy2(src, archived)

        f_added = f_enriched = f_skipped = 0
        for rec in recs:
            key = _dedup_key(rec)
            hit = by_key.get(key)
            if not hit and not rec.get("doi"):
                cand = by_key.get(("t", normalize_text(rec.get("title"))[:45]))
                if cand and (not rec.get("year") or not cand.get("year") or rec["year"] == cand["year"]):
                    hit = cand
            if hit:
                # 仅增量补全原有缺失字段，绝不破坏已有星级/人工注释
                changed = False
                for fld in ("pages", "doi", "abstract", "official_url", "oa_url"):
                    if not hit.get(fld) and rec.get(fld):
                        hit[fld] = rec[fld]
                        if fld in (hit.get("unverified_fields") or []):
                            hit["unverified_fields"].remove(fld)
                        changed = True
                if source_tag not in (hit.get("verification_sources") or []):
                    hit.setdefault("verification_sources", []).append(source_tag)
                    changed = True
                if changed:
                    enriched += 1
                    f_enriched += 1
                else:
                    skipped += 1
                    f_skipped += 1
                continue

            pid = "R%02d" % next_num
            next_num += 1
            unverified = [f for f in ("pages", "doi", "abstract") if not rec.get(f)]
            core_ok = all([rec.get("title"), rec.get("authors"), rec.get("year"), rec.get("venue"), rec.get("document_type")])
            auth_level, auth_basis = (lookup_authority_level(rec.get("venue"), rec.get("document_type"), rec.get("badges"))
                                      if auto_authority else ("B", "待核实"))
            entry = {
                "paper_id": pid,
                "title": rec["title"],
                "authors": rec["authors"],
                "year": rec["year"],
                "venue": rec["venue"],
                "pages": rec.get("pages"),
                "document_type": rec.get("document_type") or "article",
                "abstract": rec.get("abstract"),
                "doi": rec.get("doi"),
                "official_url": rec.get("official_url"),
                "oa_url": rec.get("oa_url"),
                "metadata_status": "metadata_verified" if core_ok else "partially_verified",
                "verification_sources": [source_tag],
                "unverified_fields": unverified,
                "version_of": None,
                "relevance_score": default_stars,
                "relevance_stars": default_stars,
                "relevance_reason": "批量导入候选（待按选题复核相关度与权威度）",
                "authority_level": auth_level,
                "authority_basis": auth_basis,
                "reference_use": "待结合摘要/全文评估",
                "access_note": "来自批量题录导出（%s），待按需获取全文" % basename,
            }
            if rec.get("alt_title"):
                entry["alt_title"] = rec["alt_title"]
            if rec.get("alt_authors"):
                entry["alt_authors"] = rec["alt_authors"]
            if validate_paper_contract(entry):
                entry["metadata_status"] = "partially_verified"
            paper_list.append(entry)
            by_key[key] = entry
            by_key.setdefault(("t", normalize_text(entry["title"])[:45]), entry)
            added += 1
            f_added += 1
        file_summaries.append({
            "file": basename, "format": fmt, "parsed": len(recs),
            "added": f_added, "enriched": f_enriched, "skipped": f_skipped,
        })

    if not dry_run:
        paper_list.sort(key=lambda x: natural_id_key(x.get("paper_id")))
        atomic_write_json(papers_path, {"topic": topic, "papers": paper_list})

    return {
        "total_papers": len(paper_list),
        "added": added,
        "enriched": enriched,
        "skipped": skipped,
        "files": file_summaries,
        "dry_run": dry_run,
    }
