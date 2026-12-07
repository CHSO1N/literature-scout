#!/usr/bin/env python3
"""文献证据管线的共享确定性基础层（纯标准库，支持多格式可读文献与用户档案）。"""
from html.parser import HTMLParser
import hashlib
import json
import os
import re
import threading
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

MIN_PDF_BYTES = 10 * 1024
MAX_PDF_BYTES = 150 * 1024 * 1024
MIN_ALT_TEXT_BYTES = 200
MAX_ALT_FILE_BYTES = 50 * 1024 * 1024

METADATA_STATUSES = {"candidate", "partially_verified", "metadata_verified", "rejected"}
CLAIM_TYPES = {"author_claim", "others_view", "reviewer_inference"}
RELATION_TYPES = {"support", "challenge", "method", "material", "background", "gap", "none"}
REVIEW_RESULTS = {"supported", "contradicted", "insufficient", "unclear"}
COVERAGE_LEVELS = {"abstract_only", "structured_skim", "targeted_fulltext"}
LANGUAGE_PREFERENCES = {"zh_priority", "zh_only", "balanced", "en_priority"}

SUPPORTED_READABLE_EXTS = {".pdf", ".html", ".htm", ".md", ".txt", ".docx"}
MANUAL_ONLY_EXTS = {".caj"}

_ID_NUM_RE = re.compile(r"(\d+)")
_VIRTUAL_SECTION_CHARS = 1600


class PermanentPdfError(ValueError):
    """确定性文件结构/格式/类型错误（重试无意义）。"""


class TransientDownloadError(IOError):
    """可恢复的下载/截断错误（值得回退 curl 或重试）。"""


def load_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _temp_path_for(path):
    return "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())


def atomic_write_text(path, text):
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    temporary = _temp_path_for(path)
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except Exception:
        if os.path.exists(temporary):
            try:
                os.unlink(temporary)
            except OSError:
                pass
        raise


def atomic_write_json(path, data):
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, rendered)


def safe_name(name):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", str(name)).strip(" ._")
    return name[:120].rstrip(" ._") or "paper"


def natural_id_key(paper_id):
    text = str(paper_id or "")
    parts = _ID_NUM_RE.split(text)
    return tuple(int(part) if part.isdigit() else part.casefold() for part in parts)


def normalize_text(value):
    """保守规范化：兼容空白、控制符、全角字符和英文换行断词，不做繁简转换或语义改写。"""
    value = unicodedata.normalize("NFKC", value or "")
    value = value.replace("\u00ad", "")
    value = re.sub(r"(?<=[A-Za-z])[-‐‑–]\s*\n\s*(?=[a-z])", "", value)
    value = "".join(character for character in value
                    if unicodedata.category(character) not in ("Cc", "Cf"))
    value = "".join(character for character in value if not character.isspace())
    return value.casefold()


def clean_controls(value):
    """生成可读阅读文本：剔除控制字符（\\0、缺字占位\\x82、零宽符等），保留换行/制表符。

    仅用于派生阅读件（dump/skim/review_pack），不改动 pages.json 原文与哈希；
    normalize_text 已同步剔除控制字符，故清洗后文本的引文仍可定位回原文。
    """
    return "".join(character for character in (value or "")
                   if character in "\n\t"
                   or unicodedata.category(character) not in ("Cc", "Cf"))


def format_readable_text(value):
    """清洗控制字符并自动折叠日文/中文竖排 PDF 的单字换行（仅用于派生阅读件）。"""
    cleaned = clean_controls(value or "")
    nonempty = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if len(nonempty) >= 20:
        avg_len = sum(len(line) for line in nonempty) / len(nonempty)
        if avg_len <= 2.3:
            # 折叠竖排单字换行为紧凑段落，并在句末标点后适度换行提升可读性
            joined = "".join(nonempty)
            joined = re.sub(r"([。！？])", r"\1\n", joined)
            return joined.strip()
    return cleaned


def location_label(page, source_format="pdf", pagination_type="pdf_page"):
    """统一的页码/段位标签：PDF 显示 pdf_page（及印刷页码），非 PDF 可读版本显式标注非原版分页。"""
    num = page.get("pdf_page") if isinstance(page, dict) else page
    printed = page.get("printed_page") if isinstance(page, dict) else None
    if pagination_type == "virtual_section":
        return "%s 非原版分页-段%s" % (str(source_format or "alt").upper(), num)
    if printed not in (None, ""):
        return "pdf_page %s | printed %s" % (num, printed)
    return "pdf_page %s" % num


def printed_page_error(item, pages_by_number):
    """校验人工填写的 printed_page 与提取/人工转录的页码标签一致。"""
    evidence_label = item.get("printed_page")
    if evidence_label in (None, ""):
        return None
    page1 = pages_by_number.get(item.get("pdf_page")) or {}
    actual1 = page1.get("printed_page")
    if actual1 in (None, "") or str(actual1).startswith("非原版分页"):
        return "printed_page 无可靠页码标签可核对；未知时须填 null"
    actual_labels = [str(actual1)]
    if item.get("pdf_page_end") is not None:
        page2 = pages_by_number.get(item.get("pdf_page_end")) or {}
        actual2 = page2.get("printed_page")
        if actual2 in (None, "") or str(actual2).startswith("非原版分页"):
            return "跨页 printed_page 缺少可靠的终止页标签"
        actual_labels.append(str(actual2))
    expected = "-".join(actual_labels)

    def normalize_label(value):
        return re.sub(r"[-–—]", "-", normalize_text(str(value)))

    if normalize_label(evidence_label) != normalize_label(expected):
        return "printed_page %r 与实际页码标签 %r 不一致" % (evidence_label, expected)
    return None


def merge_intervals(intervals):
    """合并重叠/相邻的 [start, end) 区间，用于去除同页重复命中的上下文窗口。"""
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(s, e) for s, e in merged]


def normalize_doi(value):
    value = (value or "").strip()
    value = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value, flags=re.I)
    value = re.sub(r"^doi:\s*", "", value, flags=re.I)
    return value.rstrip(" .;，。").casefold()


def pages_text_sha256(pages):
    digest = hashlib.sha256()
    for page in sorted(pages, key=lambda item: int(item["pdf_page"])):
        digest.update(str(int(page["pdf_page"])).encode("ascii"))
        digest.update(b"\0")
        digest.update(str(page.get("printed_page") or "").encode("utf-8"))
        digest.update(b"\0")
        digest.update((page.get("text") or "").encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def claim_sha256(claim):
    material = {
        "claim_id": claim.get("claim_id"),
        "claim_type": claim.get("claim_type"),
        "claim": claim.get("claim"),
        "original_source": claim.get("original_source"),
        "evidence": claim.get("evidence"),
    }
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def json_sha256(data):
    """计算 JSON 语义内容哈希，忽略缩进与键顺序，用于绑定源证据卡。"""
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def audit_file_freshness(audit):
    """核对审计记录对应的当前磁盘文件，返回 (是否新鲜, 失败原因)。"""
    path = (audit or {}).get("pdf_path") or ""
    expected = (audit or {}).get("pdf_sha256") or ""
    if not path or not os.path.isfile(path):
        return False, "审计对应的全文文件不存在"
    if not expected:
        return False, "审计记录缺少全文 SHA-256"
    try:
        actual = file_sha256(path)
    except OSError as exc:
        return False, "全文文件无法读取：%s" % exc
    if actual != expected:
        return False, "当前全文文件 SHA-256 已变化，须重新 audit 与 validate"
    return True, ""


def is_caj_file(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".caj":
        return True
    try:
        with open(path, "rb") as handle:
            head = handle.read(64)
        return b"CAJ" in head[:16] or b"COMPRESSTEXT" in head
    except OSError:
        return False


def basic_pdf_check(path):
    """基础 PDF 物理校验：优先判别非 PDF/HTML/CAJ 特征，再检大小与 %%EOF 截断。"""
    size = os.path.getsize(path)
    if size > MAX_PDF_BYTES:
        raise PermanentPdfError("文件超过 150MB")
    if size == 0:
        raise PermanentPdfError("空文件(0B)")
    with open(path, "rb") as handle:
        prefix = handle.read(1024)
        handle.seek(max(0, size - 4096))
        suffix = handle.read()
    prefix_lower = prefix.lower()
    header = prefix.find(b"%PDF-")
    if header < 0:
        if b"<html" in prefix_lower or b"<!doctype" in prefix_lower or b"<head" in prefix_lower:
            raise PermanentPdfError("非 PDF 内容（返回 HTML 登录/拦截/跳转页，%dB）" % size)
        if b"compresstext" in prefix_lower or prefix.startswith(b"CAJ"):
            raise PermanentPdfError("非 PDF 内容（知网 CAJ 格式，请取文章页 PDF 下载或作备读登记）")
        raise PermanentPdfError("非 PDF 内容（缺少 %%PDF- 文件头，%dB）" % size)
    if b"<html" in prefix[:header].lower() or b"<!doctype" in prefix[:header].lower():
        raise PermanentPdfError("PDF 文件头前存在 HTML，疑似伪装内容")
    if size < MIN_PDF_BYTES:
        raise PermanentPdfError("PDF 文件过小(%dB)，疑似空白/摘要/拦截页" % size)
    if b"%%EOF" not in suffix:
        raise TransientDownloadError("文件尾缺少 %%EOF，疑似截断 PDF")
    return size


class _HtmlTextExtractor(HTMLParser):
    """纯标准库 HTML 正文提取器，剔除 script/style/nav/noscript 等非正文标签。"""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "header", "footer"}
    BLOCK_TAGS = {"p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "li", "br", "tr"}

    def __init__(self):
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title = ""
        self._parts = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK_TAGS and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK_TAGS and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._skip_depth == 0 and data:
            self._parts.append(data)

    def get_text(self):
        raw = "".join(self._parts)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        out = []
        blank = False
        for line in lines:
            if not line:
                if not blank:
                    out.append("")
                blank = True
            else:
                out.append(line)
                blank = False
        return "\n".join(out).strip()


def extract_alt_readable_text(path):
    """纯标准库提取 HTML / MD / TXT / DOCX 正文，返回 (full_text, doc_title, source_format)。"""
    ext = os.path.splitext(path)[1].lower()
    size = os.path.getsize(path)
    if size > MAX_ALT_FILE_BYTES:
        raise PermanentPdfError("可读文件超过 50MB")
    if size < MIN_ALT_TEXT_BYTES:
        raise PermanentPdfError("可读文件内容过短(%dB)，疑似空页或错误页" % size)

    if ext in (".html", ".htm"):
        with open(path, encoding="utf-8", errors="replace") as handle:
            raw = handle.read()
        parser = _HtmlTextExtractor()
        parser.feed(raw)
        text = parser.get_text()
        if len(normalize_text(text)) < 80:
            raise PermanentPdfError("HTML 正文有效字符过少，疑似登录拦截或空壳页")
        return text, parser.title.strip(), "html"

    if ext in (".md", ".txt"):
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read().strip()
        if len(normalize_text(text)) < 80:
            raise PermanentPdfError("文本文件有效字符过少")
        first_line = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.strip()), "")
        return text, first_line, ("md" if ext == ".md" else "txt")

    if ext == ".docx":
        try:
            with zipfile.ZipFile(path) as zf:
                xml_bytes = zf.read("word/document.xml")
        except Exception as exc:
            raise PermanentPdfError("DOCX 解析失败：%s" % exc) from exc
        root = ET.fromstring(xml_bytes)
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        paras = []
        for para in root.iter(ns + "p"):
            chunks = [node.text for node in para.iter(ns + "t") if node.text]
            line = "".join(chunks).strip()
            if line:
                paras.append(line)
        text = "\n".join(paras)
        if len(normalize_text(text)) < 80:
            raise PermanentPdfError("DOCX 正文有效字符过少")
        return text, (paras[0] if paras else ""), "docx"

    raise PermanentPdfError("不支持的文本提取格式：%s" % ext)


def split_virtual_pages(full_text, chunk_chars=_VIRTUAL_SECTION_CHARS):
    """将非分页可读全文（HTML/MD/TXT/DOCX）按自然段落切分为虚拟段页，明标非原版分页。"""
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", full_text or "") if p.strip()]
    if not paragraphs:
        paragraphs = [ln.strip() for ln in (full_text or "").splitlines() if ln.strip()]
    pages = []
    buf = []
    cur = 0
    for para in paragraphs:
        if buf and cur + len(para) > chunk_chars:
            num = len(pages) + 1
            pages.append({
                "pdf_page": num,
                "printed_page": "非原版分页-段%d" % num,
                "text": "\n\n".join(buf),
            })
            buf = [para]
            cur = len(para)
        else:
            buf.append(para)
            cur += len(para) + 2
    if buf:
        num = len(pages) + 1
        pages.append({
            "pdf_page": num,
            "printed_page": "非原版分页-段%d" % num,
            "text": "\n\n".join(buf),
        })
    return pages


def basic_readable_check(path):
    """多格式统一基础校验，返回 (size, format_name, status)。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return basic_pdf_check(path), "pdf", "basic_valid"
    if ext in MANUAL_ONLY_EXTS or is_caj_file(path):
        size = os.path.getsize(path)
        if size < MIN_PDF_BYTES:
            raise PermanentPdfError("CAJ 文件过小(%dB)，疑似损坏或不完整" % size)
        return size, "caj", "caj_manual_only"
    if ext in SUPPORTED_READABLE_EXTS:
        extract_alt_readable_text(path)
        return os.path.getsize(path), ("html" if ext == ".htm" else ext.lstrip(".")), "basic_valid"
    raise PermanentPdfError("不支持的文件格式：%s（支持 PDF / HTML / MD / TXT / DOCX，或 CAJ 备读）" % ext)


def paper_map(data):
    """解析 papers.json，返回 (topic, {paper_id: paper})；重复 paper_id 直接报错。"""
    papers = data.get("papers", []) if isinstance(data, dict) else data
    result = {}
    for paper in papers:
        paper_id = str(paper["paper_id"])
        if paper_id in result:
            raise ValueError("papers.json 中 paper_id 重复：%s" % paper_id)
        result[paper_id] = paper
    topic = data.get("topic", "") if isinstance(data, dict) else ""
    return topic, result


def validate_paper_contract(paper):
    """校验单篇题录契约；metadata_verified 必须同时具有可回溯的核验来源。"""
    errors = []
    if not isinstance(paper, dict):
        return ["论文记录必须是 JSON 对象"]
    paper_id = str(paper.get("paper_id") or "")
    if not re.fullmatch(r"R\d+", paper_id):
        errors.append("paper_id 须匹配 R<数字>，当前为 %r" % paper_id)
    status = paper.get("metadata_status")
    if status not in METADATA_STATUSES:
        errors.append("metadata_status 非法 (%r)" % status)
    if status == "metadata_verified":
        for field in ("title", "year", "venue", "document_type"):
            if paper.get(field) in (None, "", []):
                errors.append("metadata_verified 缺少核心字段 %s" % field)
        authors = paper.get("authors")
        if not isinstance(authors, list) or not any(str(a or "").strip() for a in authors):
            errors.append("metadata_verified 缺少核心字段 authors（至少第一作者）")
        if not isinstance(paper.get("year"), int) or isinstance(paper.get("year"), bool) or paper.get("year") <= 0:
            errors.append("year 须为正整数")
        sources = paper.get("verification_sources")
        if not isinstance(sources, list) or not any(
                (isinstance(source, str) and source.strip())
                or (isinstance(source, dict) and (source.get("url") or source.get("record_id")))
                for source in sources or []):
            errors.append("metadata_verified 必须提供非空 verification_sources（权威 URL/记录 ID）")
    stars = paper.get("relevance_stars")
    if stars is not None:
        valid_stars = (isinstance(stars, int) and not isinstance(stars, bool))
        if isinstance(stars, str) and stars.strip().isdigit():
            valid_stars = True
            stars = int(stars.strip())
        if not valid_stars or not (1 <= stars <= 5):
            errors.append("relevance_stars 须为 1–5 的整数 (%r)" % paper.get("relevance_stars"))
    return errors


def validate_papers_contract(data):
    """校验完整 papers.json，包括重复 ID、version_of 引用与版本环。"""
    try:
        _, papers = paper_map(data)
    except (KeyError, TypeError, ValueError) as exc:
        return ["papers.json 结构错误：%s" % exc]
    errors = []
    for pid in sorted(papers, key=natural_id_key):
        errors.extend("%s: %s" % (pid, issue) for issue in validate_paper_contract(papers[pid]))
        version_ref = papers[pid].get("version_of")
        if version_ref:
            if str(version_ref) == str(pid):
                errors.append("%s: version_of 不得指向自身" % pid)
            elif str(version_ref) not in papers:
                errors.append("%s: version_of 指向不存在编号 %s" % (pid, version_ref))
    for pid in papers:
        seen = set()
        current = str(pid)
        while current in papers and papers[current].get("version_of"):
            if current in seen:
                errors.append("%s: version_of 存在循环引用" % pid)
                break
            seen.add(current)
            current = str(papers[current].get("version_of"))
    return errors


def audit_map(data):
    """解析 pdf_audit.json，返回 {paper_id: audit_item}；重复 paper_id 直接报错。"""
    results = data.get("results", []) if isinstance(data, dict) else data
    result = {}
    for item in results:
        paper_id = str(item.get("paper_id"))
        if paper_id in result:
            raise ValueError("pdf_audit.json 中 paper_id 重复：%s" % paper_id)
        result[paper_id] = item
    return result


def is_non_preferred_version(paper):
    """统一版本去重判断：同时兼容 version_of（规范主字段）与旧 duplicate_of / is_preferred_version。"""
    return bool(
        paper.get("version_of")
        or paper.get("duplicate_of")
        or paper.get("is_preferred_version") is False
    )


def paper_sort_key(paper):
    return (
        -int(paper.get("relevance_stars") or 0),
        str(paper.get("authority_level") or "Z"),
        -int(paper.get("year") or 0),
        natural_id_key(paper.get("paper_id")),
    )


def canonical_doc_name(paper, ext=".pdf"):
    authors = paper.get("authors") or []
    first_author = re.sub(r"\s+", "", authors[0])[:20] if authors else "佚名"
    year = str(paper.get("year") or "年份待核")
    short_title = (paper.get("title") or "标题待核")[:55]
    ext = ext if ext.startswith(".") else ("." + ext)
    return safe_name("%s_%s%s_%s" % (paper["paper_id"], first_author, year, short_title)) + ext.lower()


def canonical_pdf_name(paper):
    return canonical_doc_name(paper, ".pdf")


def _workspace_profile_path():
    return os.path.abspath(os.path.join(".literature-scout", "profile.json"))


def default_profile_path():
    override = os.environ.get("LITSCOUT_PROFILE")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    ws_path = _workspace_profile_path()
    if os.path.isfile(ws_path):
        return ws_path
    return os.path.expanduser("~/.literature-scout/profile.json")


def default_profile():
    return {
        "language_preference": "zh_priority",
        "institution_name": "",
        "library_portal_url": "",
        "preferred_databases": ["CNKI", "Wanfang", "VIP"],
        "auth_strategy": "auth_first",
        "allow_alt_formats": True,
    }


def load_user_profile(path=None):
    target = path or default_profile_path()
    base = default_profile()
    try:
        if os.path.isfile(target):
            loaded = load_json(target)
            if isinstance(loaded, dict):
                base.update(loaded)
            return base, True, target
    except PermissionError:
        if path is None and not os.environ.get("LITSCOUT_PROFILE"):
            ws_path = _workspace_profile_path()
            if os.path.isfile(ws_path):
                loaded = load_json(ws_path)
                if isinstance(loaded, dict):
                    base.update(loaded)
                return base, True, ws_path
            return base, False, ws_path
        raise
    return base, False, target


def save_user_profile(profile, path=None):
    target = path or default_profile_path()
    # 严禁保存任何密码/凭证字段
    sanitized = {k: v for k, v in profile.items()
                 if not any(secret in k.lower() for secret in ("pass", "pwd", "token", "cookie", "secret"))}
    try:
        atomic_write_json(target, sanitized)
        return target
    except PermissionError:
        if not os.environ.get("LITSCOUT_PROFILE"):
            ws_path = _workspace_profile_path()
            if os.path.abspath(target) != ws_path:
                atomic_write_json(ws_path, sanitized)
                return ws_path
        raise


def task_paths(task_dir):
    """返回符合三分离目录契约的标准路径集合（自动兼容旧目录名 02_全文PDF/）。"""
    root = os.path.abspath(task_dir)
    deliverables = os.path.join(root, "01_交付成果")
    new_docs = os.path.join(root, "02_全文文献")
    legacy_pdfs = os.path.join(root, "02_全文PDF")
    pdfs = legacy_pdfs if (os.path.isdir(legacy_pdfs) and not os.path.isdir(new_docs)) else new_docs
    work = os.path.join(root, "03_工作底稿")
    text_dir = os.path.join(work, "text")
    return {
        "root": root,
        "deliverables": deliverables,
        "pdfs": pdfs,
        "docs": pdfs,
        "work": work,
        "task_spec": os.path.join(work, "task_spec.json"),
        "papers": os.path.join(work, "papers.json"),
        "items": os.path.join(work, "items.json"),
        "search_log": os.path.join(work, "search_log.jsonl"),
        "download_report": os.path.join(work, "download_report.json"),
        "text_dir": text_dir,
        "pdf_audit": os.path.join(text_dir, "pdf_audit.json"),
        "manual_identity": os.path.join(text_dir, "manual_identity_review.json"),
        "analysis_dir": os.path.join(work, "analysis"),
        "reviews_dir": os.path.join(work, "reviews"),
        "verified_dir": os.path.join(work, "verified"),
        "matrix": os.path.join(deliverables, "文献综述矩阵.md"),
        "matrix_audit": os.path.join(work, "matrix_audit.json"),
        "synthesis": os.path.join(work, "synthesis.json"),
    }
