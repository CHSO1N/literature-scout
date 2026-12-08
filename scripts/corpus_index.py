#!/usr/bin/env python3
"""单源 SQLite FTS5 证据索引、Evidence Dossier 预召回、Quote-First 自动锚定与本地共被引挖掘（纯标准库）。"""
import difflib
import glob
import json
import os
import re
import sqlite3
import time

from pipeline_common import (
    CLAIM_TYPES,
    COVERAGE_LEVELS,
    RELATION_TYPES,
    atomic_write_json,
    atomic_write_text,
    audit_map,
    clean_controls,
    file_sha256,
    format_readable_text,
    load_json,
    location_label,
    merge_intervals,
    natural_id_key,
    normalize_text,
    normalize_with_offsets,
    pages_text_sha256,
    paper_map,
)

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS docs (
    paper_id TEXT PRIMARY KEY,
    pdf_path TEXT,
    pdf_sha256 TEXT,
    text_sha256 TEXT,
    source_format TEXT,
    pagination_type TEXT,
    page_count INTEGER,
    extraction_quality TEXT,
    text_source TEXT,
    metadata_title TEXT,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS pages (
    paper_id TEXT NOT NULL,
    pdf_page INTEGER NOT NULL,
    printed_page TEXT,
    raw_text TEXT NOT NULL,
    norm_text TEXT NOT NULL,
    PRIMARY KEY (paper_id, pdf_page)
);
CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
    paper_id UNINDEXED,
    pdf_page UNINDEXED,
    tokens,
    tokenize='unicode61'
);
CREATE TABLE IF NOT EXISTS file_state (
    path TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL
);
"""

_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_LATIN_WORD_RE = re.compile(r"[A-Za-z0-9_]{2,}")
_CN_TITLE_REF_RE = re.compile(r"《([^《》\n]{2,45})》")


def _fts_tokenize(text):
    """生成中英双语 FTS5 索引词流：英文保留整词，中文切分为 2-gram + 3-gram 以支持原生 BM25。"""
    cleaned = format_readable_text(text or "")
    tokens = []
    for m in _LATIN_WORD_RE.finditer(cleaned):
        tokens.append(m.group(0).casefold())
    for m in _CJK_RUN_RE.finditer(cleaned):
        run = m.group(0)
        n = len(run)
        for i in range(n - 1):
            tokens.append(run[i:i + 2])
        if n >= 3:
            for i in range(n - 2):
                tokens.append(run[i:i + 3])
    return " ".join(tokens)


def _open_db(db_path):
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.executescript(SCHEMA_SQL)
    return conn


def cached_file_sha256(db_path, path):
    """按 (mtime_ns, size) 缓存文件 SHA-256（仅用于 status/增量判断；build 最终闸门仍重算真哈希）。"""
    abs_path = os.path.abspath(path)
    st = os.stat(abs_path)
    try:
        conn = _open_db(db_path)
        try:
            row = conn.execute(
                "SELECT mtime_ns, size, sha256 FROM file_state WHERE path = ?", (abs_path,)
            ).fetchone()
            if row and row[0] == st.st_mtime_ns and row[1] == st.st_size:
                return row[2]
            digest = file_sha256(abs_path)
            conn.execute(
                "INSERT OR REPLACE INTO file_state(path, mtime_ns, size, sha256) VALUES (?, ?, ?, ?)",
                (abs_path, st.st_mtime_ns, st.st_size, digest),
            )
            conn.commit()
            return digest
        finally:
            conn.close()
    except sqlite3.Error:
        return file_sha256(abs_path)


def _upsert_paper_in_conn(conn, text_doc):
    pid = str(text_doc.get("paper_id") or "")
    if not pid:
        return False
    text_sha = text_doc.get("text_sha256") or ""
    pages = text_doc.get("pages") or []
    conn.execute("DELETE FROM pages WHERE paper_id = ?", (pid,))
    conn.execute("DELETE FROM pages_fts WHERE paper_id = ?", (pid,))
    conn.execute(
        """INSERT OR REPLACE INTO docs(
            paper_id, pdf_path, pdf_sha256, text_sha256, source_format,
            pagination_type, page_count, extraction_quality, text_source,
            metadata_title, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            pid, text_doc.get("pdf_path") or "", text_doc.get("pdf_sha256") or "",
            text_sha, text_doc.get("source_format") or "pdf",
            text_doc.get("pagination_type") or "pdf_page",
            len(pages), text_doc.get("extraction_quality") or "good",
            text_doc.get("text_source") or "native",
            text_doc.get("metadata_title") or "", time.time(),
        ),
    )
    page_rows = []
    fts_rows = []
    for p in pages:
        pno = int(p["pdf_page"])
        raw = p.get("text") or ""
        norm = normalize_text(raw)
        page_rows.append((pid, pno, p.get("printed_page"), raw, norm))
        fts_rows.append((pid, pno, _fts_tokenize(raw)))
    conn.executemany(
        "INSERT INTO pages(paper_id, pdf_page, printed_page, raw_text, norm_text) VALUES (?, ?, ?, ?, ?)",
        page_rows,
    )
    conn.executemany(
        "INSERT INTO pages_fts(paper_id, pdf_page, tokens) VALUES (?, ?, ?)",
        fts_rows,
    )
    return True


def sync_paper(db_path, text_doc):
    """将单篇 pages.json 文档原子同步至 corpus.sqlite（若 text_sha256 未变则跳过）。"""
    pid = str(text_doc.get("paper_id") or "")
    if not pid:
        return False
    text_sha = text_doc.get("text_sha256") or ""
    conn = _open_db(db_path)
    try:
        row = conn.execute("SELECT text_sha256 FROM docs WHERE paper_id = ?", (pid,)).fetchone()
        if row and text_sha and row[0] == text_sha:
            return False
        with conn:
            return _upsert_paper_in_conn(conn, text_doc)
    finally:
        conn.close()


def sync_text_dir(text_dir, db_path=None):
    """单事务批量增量同步 text_dir 下所有未同步或已更新的 *.pages.json 至 corpus.sqlite。"""
    db_path = db_path or os.path.join(text_dir, "corpus.sqlite")
    paths = sorted(glob.glob(os.path.join(text_dir, "*.pages.json")))
    if not paths:
        return 0
    conn = _open_db(db_path)
    try:
        existing = dict(conn.execute("SELECT paper_id, text_sha256 FROM docs").fetchall())
        synced = 0
        with conn:
            for path in paths:
                try:
                    doc = load_json(path)
                except (OSError, ValueError):
                    continue
                pid = str(doc.get("paper_id") or "")
                if pid and existing.get(pid) == doc.get("text_sha256") and doc.get("text_sha256"):
                    continue
                if _upsert_paper_in_conn(conn, doc):
                    synced += 1
        return synced
    finally:
        conn.close()


def _build_fts_query(raw_query):
    """将用户自然语言/中英文关键词转为安全 FTS5 MATCH 查询（OR 连接核心词与 2-gram）。"""
    terms = []
    seen = set()
    for part in re.split(r"[\s|｜,，、;；]+", raw_query or ""):
        part = part.strip()
        if not part:
            continue
        if _CJK_RUN_RE.search(part):
            for m in _CJK_RUN_RE.finditer(part):
                run = m.group(0)
                if len(run) <= 3:
                    t = run
                    if t not in seen:
                        seen.add(t)
                        terms.append('"%s"' % t)
                else:
                    # 长中文词拆为关键 2-gram / 3-gram
                    for i in range(0, len(run) - 1, 2):
                        g = run[i:i + 2]
                        if len(g) == 2 and g not in seen:
                            seen.add(g)
                            terms.append('"%s"' % g)
                    tail = run[-2:]
                    if tail not in seen:
                        seen.add(tail)
                        terms.append('"%s"' % tail)
        else:
            for m in _LATIN_WORD_RE.finditer(part):
                w = m.group(0).casefold()
                if w not in seen:
                    seen.add(w)
                    terms.append('"%s"' % w)
    return " OR ".join(terms[:30])


def _extract_snippet(raw_text, raw_terms, window=220):
    readable = format_readable_text(raw_text or "")
    spans = []
    for term in raw_terms:
        if len(term) < 2:
            continue
        for m in re.finditer(re.escape(term), readable, re.I):
            spans.append((max(0, m.start() - window), min(len(readable), m.end() + window)))
            if len(spans) >= 4:
                break
    if not spans:
        return re.sub(r"\s+", " ", readable[:window * 2]).strip()
    merged = merge_intervals(spans)[:2]
    parts = [re.sub(r"\s+", " ", readable[s:e]).strip() for s, e in merged]
    return " ... ".join(parts)


def query_corpus(text_dir, query, paper_id=None, top_k=15, window=220, db_path=None):
    """毫秒级跨篇 BM25 全文检索（支持中文与英文），返回带精确页码标签的命中列表。"""
    db_path = db_path or os.path.join(text_dir, "corpus.sqlite")
    sync_text_dir(text_dir, db_path)
    fts_q = _build_fts_query(query)
    if not fts_q:
        return []
    raw_terms = [t.strip() for t in re.split(r"[\s|｜,，、;；]+", query or "") if len(t.strip()) >= 2]
    conn = _open_db(db_path)
    try:
        sql = """
            SELECT f.paper_id, f.pdf_page, bm25(pages_fts) AS rank,
                   p.printed_page, p.raw_text, d.source_format, d.pagination_type
            FROM pages_fts f
            JOIN pages p ON p.paper_id = f.paper_id AND p.pdf_page = f.pdf_page
            JOIN docs d ON d.paper_id = f.paper_id
            WHERE pages_fts MATCH ?
        """
        params = [fts_q]
        if paper_id:
            sql += " AND f.paper_id = ?"
            params.append(paper_id)
        sql += " ORDER BY rank LIMIT ?"
        params.append(int(top_k))
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()

    results = []
    for pid, pno, rank, printed, raw_text, src_fmt, ptype in rows:
        page_obj = {"pdf_page": pno, "printed_page": printed}
        results.append({
            "paper_id": pid,
            "pdf_page": pno,
            "printed_page": printed,
            "location": location_label(page_obj, src_fmt, ptype),
            "score": round(-float(rank), 4),
            "snippet": _extract_snippet(raw_text, raw_terms, window=window),
        })
    return results


def build_dossier(paths, paper_id, max_chars=5500):
    """为单篇论文生成高密度 Evidence Dossier（<6KB），支持 1-shot 精准建卡免多轮翻页。"""
    from reading_pack import _pick_front_excerpt, _pick_tail_excerpt, headings_of

    text_dir = paths["text_dir"]
    pages_path = os.path.join(text_dir, "%s.pages.json" % paper_id)
    if not os.path.isfile(pages_path):
        raise FileNotFoundError("缺少逐页文本：%s（请先运行 audit）" % pages_path)
    doc = load_json(pages_path)
    sync_paper(paths["corpus_db"], doc)

    spec = load_json(paths["task_spec"]) if os.path.isfile(paths["task_spec"]) else {}
    _, papers = paper_map(load_json(paths["papers"])) if os.path.isfile(paths["papers"]) else ("", {})
    paper = papers.get(paper_id, {})

    pages = doc.get("pages", [])
    fmt = doc.get("source_format") or "pdf"
    ptype = doc.get("pagination_type") or "pdf_page"
    heads = headings_of(pages, max_items=40)
    front_label, front_txt = _pick_front_excerpt(pages, limit=1300, source_format=fmt, pagination_type=ptype)
    tail_label, tail_txt = _pick_tail_excerpt(pages, limit=1100, source_format=fmt, pagination_type=ptype)

    # 汇总研究问题与选题词，利用 FTS5 BM25 预召回与本选题最相关的 Top-K 论证页段
    rq_texts = [spec.get("topic") or ""] + list(spec.get("research_questions") or [])
    if paper.get("relevance_reason"):
        rq_texts.append(paper["relevance_reason"])
    rq_query = " ".join(x for x in rq_texts if x)
    hits = query_corpus(text_dir, rq_query, paper_id=paper_id, top_k=8, window=280,
                        db_path=paths["corpus_db"]) if rq_query.strip() else []

    lines = [
        "# Evidence Dossier: %s｜%s" % (paper_id, paper.get("title") or doc.get("metadata_title") or ""),
        "- 作者/年份/出处：%s｜%s｜%s" % (
            "、".join(paper.get("authors") or []) or "待核",
            paper.get("year") or "?",
            paper.get("venue") or "待核",
        ),
        "- 总页/段数：%d（格式 `%s`；分页 `%s`；text_sha256: `%s`）" % (
            len(pages), fmt, ptype, (doc.get("text_sha256") or "")[:12]
        ),
        "- 选题：%s" % (spec.get("topic") or "未指定"),
    ]
    if spec.get("research_questions"):
        lines.append("- 核心研究问题：" + "；".join(spec["research_questions"][:4]))
    lines += [
        "",
        "> 用法：直接从此包中提炼 3–8 条核心 claim，每条附**逐字原文 quote**（保持原字形，≥8 字），",
        "> 提交给 `litscout.py commit-card` 即可 1ms 自动锚定 `pdf_page`/`printed_page`/双哈希并生成隔离复核包。",
        "",
        "## 一、结构大纲（%d 条）" % len(heads),
    ]
    if heads:
        for h in heads[:30]:
            lbl = location_label(h, fmt, ptype)
            lines.append("- [%s] %s" % (lbl, h["heading"]))
    else:
        lines.append("- （未检出标准章节标题）")

    lines += ["", "## 二、摘要与引言（%s）" % (front_label or "无"), front_txt]

    if hits:
        lines += ["", "## 三、与研究问题最高相关的原文切片（BM25 预召回 Top-%d）" % len(hits)]
        budget = max(1200, max_chars - sum(len(x) for x in lines) - len(tail_txt) - 200)
        used = 0
        for h in hits:
            block = "\n### [%s]（score=%.2f）\n%s\n" % (h["location"], h["score"], h["snippet"])
            if used + len(block) > budget and used > 0:
                break
            lines.append(block)
            used += len(block)

    lines += ["", "## 四、结论与后段（%s）" % (tail_label or "无"), tail_txt, ""]
    content = "\n".join(lines)
    os.makedirs(paths["dossiers_dir"], exist_ok=True)
    out_path = os.path.join(paths["dossiers_dir"], "dossier_%s.md" % paper_id)
    atomic_write_text(out_path, content)
    return out_path, len(content)


def _locate_quote_fast(quote, ordered_pages, norm_by_page):
    """利用预计算的 norm_by_page 毫秒级定位引文，返回 (single_hits, cross_hits)。"""
    target = normalize_text(quote)
    if not target:
        return [], []
    single = [pno for pno in ordered_pages if target in norm_by_page[pno]]
    if single:
        return single, []
    cross = []
    for idx in range(len(ordered_pages) - 1):
        p1, p2 = ordered_pages[idx], ordered_pages[idx + 1]
        if p2 != p1 + 1:
            continue
        if target in (norm_by_page[p1] + norm_by_page[p2]):
            cross.append((p1, p2))
    return [], cross


def _fuzzy_closest_snippet(quote, pages_by_num, ordered_pages, norm_by_page):
    """引文未能逐字命中时，返回文档中最接近的真实原文片段，协助 1 步纠正。"""
    target = normalize_text(quote)
    if len(target) < 4:
        return None
    grams = {target[i:i + 3] for i in range(len(target) - 2)} if len(target) >= 3 else {target}
    best_pno = None
    best_overlap = 0
    for pno in ordered_pages:
        nt = norm_by_page[pno]
        overlap = sum(1 for g in grams if g in nt)
        if overlap > best_overlap:
            best_overlap = overlap
            best_pno = pno
    if best_pno is None or best_overlap == 0:
        return None
    raw = format_readable_text(pages_by_num[best_pno].get("text") or "")
    norm_raw, offsets = normalize_with_offsets(raw)
    if not norm_raw:
        return None
    wlen = len(target)
    step = max(1, wlen // 4)
    best_ratio = 0.0
    best_pos = 0
    for start in range(0, max(1, len(norm_raw) - wlen + 1), step):
        cand = norm_raw[start:start + int(wlen * 1.15) + 4]
        r = difflib.SequenceMatcher(None, target, cand).ratio()
        if r > best_ratio:
            best_ratio = r
            best_pos = start
    if best_ratio < 0.45:
        return None
    orig_s = offsets[min(best_pos, len(offsets) - 1)]
    orig_e = offsets[min(best_pos + wlen, len(offsets) - 1)] + 1
    snippet = re.sub(r"\s+", " ", raw[max(0, orig_s - 40):min(len(raw), orig_e + 40)]).strip()
    return {"pdf_page": best_pno, "similarity": round(best_ratio, 3), "closest_excerpt": snippet}


def ground_and_commit_card(paths, payload, auto_skeleton=True, min_quote_len=4):
    """Quote-First 自动锚定建卡：LLM 只需提供 claim + 逐字 quote，程序 1ms 自动反填页码、印刷页码、双哈希与复核包。"""
    from validate_evidence import process_one as validate_process_one

    if not isinstance(payload, dict):
        raise ValueError("commit-card 输入必须是 JSON 对象")
    pid = str(payload.get("paper_id") or "").strip()
    if not pid:
        raise ValueError("缺少 paper_id")
    if not os.path.isfile(paths["pdf_audit"]):
        raise FileNotFoundError("缺少 %s，请先运行 audit" % paths["pdf_audit"])
    audit = audit_map(load_json(paths["pdf_audit"])).get(pid)
    if not audit or audit.get("identity_status") != "verified" or audit.get("file_status") != "valid":
        raise ValueError("%s 尚未通过 identity_verified，禁止建卡" % pid)

    pages_path = os.path.join(paths["text_dir"], "%s.pages.json" % pid)
    if not os.path.isfile(pages_path):
        raise FileNotFoundError("缺少逐页文本：%s" % pages_path)
    text_doc = load_json(pages_path)
    pages_by_num = {int(p["pdf_page"]): p for p in text_doc.get("pages", [])}
    ordered_pages = sorted(pages_by_num)
    # 优先从 corpus.sqlite 读取预规范化文本
    norm_by_page = {}
    if os.path.isfile(paths["corpus_db"]):
        try:
            conn = _open_db(paths["corpus_db"])
            try:
                row = conn.execute("SELECT text_sha256 FROM docs WHERE paper_id = ?", (pid,)).fetchone()
                if row and row[0] == text_doc.get("text_sha256"):
                    norm_by_page = dict(conn.execute(
                        "SELECT pdf_page, norm_text FROM pages WHERE paper_id = ?", (pid,)
                    ).fetchall())
            finally:
                conn.close()
        except sqlite3.Error:
            norm_by_page = {}
    if len(norm_by_page) != len(ordered_pages):
        norm_by_page = {pno: normalize_text(pages_by_num[pno].get("text") or "") for pno in ordered_pages}

    raw_claims = payload.get("claims") or []
    if not isinstance(raw_claims, list) or not raw_claims:
        raise ValueError("claims 必须为非空数组")

    grounded_claims = []
    grounding_errors = []
    all_claim_ids = []
    for idx, rc in enumerate(raw_claims, 1):
        cid = str(rc.get("claim_id") or ("%s-C%02d" % (pid, idx)))
        all_claim_ids.append(cid)
        ctype = rc.get("claim_type") or "author_claim"
        if ctype not in CLAIM_TYPES:
            grounding_errors.append({"claim_id": cid, "error": "非法 claim_type: %r" % ctype})
            continue
        ctext = str(rc.get("claim") or "").strip()
        if not ctext:
            grounding_errors.append({"claim_id": cid, "error": "claim 文本为空"})
            continue

        # 同时兼容简洁 quotes: ["..."] 与标准 evidence: [{"quote": "...", "pdf_page": ...}]
        raw_ev = rc.get("evidence")
        if not raw_ev and rc.get("quotes"):
            raw_ev = [{"quote": q} for q in rc["quotes"]]
        if not isinstance(raw_ev, list) or not raw_ev:
            grounding_errors.append({"claim_id": cid, "error": "缺少 quotes 或 evidence"})
            continue

        grounded_ev = []
        for ev in raw_ev:
            quote = str((ev.get("quote") if isinstance(ev, dict) else ev) or "").strip()
            hint_p1 = ev.get("pdf_page") if isinstance(ev, dict) else None
            if len(normalize_text(quote)) < min_quote_len:
                grounding_errors.append({"claim_id": cid, "error": "引文过短（<%d 字）：%r" % (min_quote_len, quote)})
                continue
            single, cross = _locate_quote_fast(quote, ordered_pages, norm_by_page)
            if single:
                chosen = hint_p1 if (hint_p1 in single) else single[0]
                printed = pages_by_num[chosen].get("printed_page")
                if printed and str(printed).startswith("非原版分页"):
                    printed = None
                grounded_ev.append({
                    "pdf_page": chosen,
                    "pdf_page_end": None,
                    "printed_page": printed,
                    "quote": quote,
                })
            elif cross:
                pair = next((pr for pr in cross if pr[0] == hint_p1), cross[0])
                p1, p2 = pair
                lbl1 = pages_by_num[p1].get("printed_page")
                lbl2 = pages_by_num[p2].get("printed_page")
                if lbl1 and lbl2 and not str(lbl1).startswith("非原版分页") and not str(lbl2).startswith("非原版分页"):
                    printed = "%s-%s" % (lbl1, lbl2)
                else:
                    printed = None
                grounded_ev.append({
                    "pdf_page": p1,
                    "pdf_page_end": p2,
                    "printed_page": printed,
                    "quote": quote,
                })
            else:
                hint = _fuzzy_closest_snippet(quote, pages_by_num, ordered_pages, norm_by_page)
                grounding_errors.append({
                    "claim_id": cid,
                    "error": "引文未在全文逐字定位（核对字形/繁简/漏字）",
                    "quote": quote,
                    "closest_match": hint,
                })

        claim_obj = {
            "claim_id": cid,
            "claim_type": ctype,
            "original_source": str(rc.get("original_source") or ""),
            "claim": ctext,
            "evidence": grounded_ev,
        }
        grounded_claims.append(claim_obj)

    if grounding_errors:
        return {"ok": False, "paper_id": pid, "errors": grounding_errors}

    coverage = payload.get("coverage") or "targeted_fulltext"
    if coverage not in COVERAGE_LEVELS:
        raise ValueError("非法 coverage: %r" % coverage)

    # 规范化 topic_relevance / limitations（默认绑定已有 claim_id）
    rel_list = []
    for item in (payload.get("topic_relevance") or []):
        rtype = item.get("relation_type") or "background"
        if rtype not in RELATION_TYPES:
            rtype = "background"
        rel_list.append({
            "relation_type": rtype,
            "content": str(item.get("content") or "").strip(),
            "based_on_claims": list(item.get("based_on_claims") or all_claim_ids[:1]),
        })
    lim_list = []
    for item in (payload.get("limitations") or []):
        lim_list.append({
            "content": str(item.get("content") or "").strip(),
            "based_on_claims": list(item.get("based_on_claims") or all_claim_ids[:1]),
        })

    card = {
        "paper_id": pid,
        "pdf_sha256": audit.get("pdf_sha256"),
        "text_sha256": pages_text_sha256(text_doc.get("pages", [])),
        "coverage": coverage,
        "source_format": audit.get("source_format") or "pdf",
        "pagination_type": audit.get("pagination_type") or "pdf_page",
        "claims": grounded_claims,
        "topic_relevance": rel_list,
        "limitations": lim_list,
    }
    os.makedirs(paths["analysis_dir"], exist_ok=True)
    analysis_path = os.path.join(paths["analysis_dir"], "%s.analysis.json" % pid)
    atomic_write_json(analysis_path, card)

    result = {
        "ok": True,
        "paper_id": pid,
        "analysis_path": analysis_path,
        "claims_grounded": len(grounded_claims),
        "skeleton_code": None,
        "review_path": None,
        "review_pack_path": None,
    }
    if auto_skeleton:
        os.makedirs(paths["reviews_dir"], exist_ok=True)
        rev_path = os.path.join(paths["reviews_dir"], "%s.review.json" % pid)
        code = validate_process_one(
            analysis_path, pages_path, skeleton_path=rev_path, min_quote_len=min_quote_len
        )
        result["skeleton_code"] = code
        if code == 0:
            result["review_path"] = rev_path
            result["review_pack_path"] = os.path.join(paths["reviews_dir"], "%s.review_pack.md" % pid)
        else:
            result["ok"] = False
    return result


def mine_local_references(paths, min_freq=2, top_k=30):
    """本地共被引挖掘（专解中文无 DOI 经典文献发现）：跨已审计全文提取高频共引《文献名》。"""
    text_dir = paths["text_dir"]
    _, papers = paper_map(load_json(paths["papers"])) if os.path.isfile(paths["papers"]) else ("", {})
    known_titles = set()
    for p in papers.values():
        for t in (p.get("title"), p.get("alt_title")):
            nt = normalize_text(re.sub(r"[《》]", "", t or ""))
            if len(nt) >= 3:
                known_titles.add(nt)

    # 排除过泛的法典/期刊通用名，聚焦具体专著与论文引用
    ref_counts = {}  # norm_title -> {"display": str, "papers": set(), "in_ledger": bool}
    page_files = sorted(glob.glob(os.path.join(text_dir, "*.pages.json")))
    for pf in page_files:
        try:
            doc = load_json(pf)
        except (OSError, ValueError):
            continue
        pid = str(doc.get("paper_id") or "")
        own_title = normalize_text(re.sub(r"[《》]", "", (papers.get(pid) or {}).get("title") or ""))
        seen_in_paper = set()
        for page in doc.get("pages", []):
            txt = format_readable_text(page.get("text") or "")
            for m in _CN_TITLE_REF_RE.finditer(txt):
                raw_t = re.sub(r"\s+", "", m.group(1)).strip("·•：:")
                nt = normalize_text(raw_t)
                if len(nt) < 3 or nt == own_title:
                    continue
                if nt in seen_in_paper:
                    continue
                seen_in_paper.add(nt)
                rec = ref_counts.setdefault(nt, {
                    "title": raw_t,
                    "cited_by_papers": [],
                    "in_ledger": any(nt in kt or kt in nt for kt in known_titles if len(kt) >= 4),
                })
                rec["cited_by_papers"].append(pid)

    ranked = []
    for rec in ref_counts.values():
        freq = len(rec["cited_by_papers"])
        if freq >= min_freq:
            ranked.append({
                "title": rec["title"],
                "citation_freq": freq,
                "cited_by_papers": sorted(rec["cited_by_papers"], key=natural_id_key),
                "in_ledger": rec["in_ledger"],
            })
    ranked.sort(key=lambda r: (-r["citation_freq"], r["in_ledger"], r["title"]))
    return {
        "scanned_papers": len(page_files),
        "min_freq": min_freq,
        "candidates": ranked[:top_k],
    }
