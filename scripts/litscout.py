#!/usr/bin/env python3
"""Literature Scout 统一 CLI 门面（基于三分离目录契约，缩短命令并节省续跑 Token）。

子命令:
    litscout.py profile    [--show] [--set-lang zh_priority] [--institution ...] [--portal URL] [--dbs CNKI,Wanfang]
    litscout.py init       <task_dir> --topic "选题" [--lang ...] [--auth-confirmed]（默认读取用户档案）
    litscout.py status     <task_dir>
    litscout.py search     <task_dir> --query "..." [--source openalex|crossref|both] [--title-only] [--limit 20]
    litscout.py check-meta <task_dir> [--verify-doi]
    litscout.py fetch      <task_dir> [--items ...] [--overwrite] [--workers 4]
    litscout.py register   <task_dir> [--file R01=...] [--scan-dir ...] [--dedupe-dir ...]
    litscout.py audit      <task_dir> [--force] [--engine auto|pymupdf|pypdf] [--no-reading-pack]
    litscout.py read       <task_dir> <paper_id> [--pages ... | --search ... | --locate ...]
    litscout.py init-card  <task_dir> <paper_id> [--claims 4] [--force]
    litscout.py validate   <task_dir> [--paper R01] [--skeleton] [--min-quote-len 4]
    litscout.py build      <task_dir>
"""
import argparse
from datetime import date
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request

from audit_pdf import author_match, run_audit, title_score
from build_deliverables import is_verified_pdf, run_build_deliverables
from build_matrix import run_build_matrix
from fetch_pdfs import UA, items_from_papers, run_fetch
from pipeline_common import (
    LANGUAGE_PREFERENCES,
    atomic_write_json,
    audit_map,
    is_non_preferred_version,
    json_sha256,
    load_json,
    load_user_profile,
    natural_id_key,
    normalize_doi,
    normalize_text,
    paper_map,
    paper_sort_key,
    save_user_profile,
    task_paths,
    validate_papers_contract,
)

LANG_DESC = {
    "zh_priority": "中文优先（约 70–85% 中文核心期刊/学位论文 + 15–30% 高权威外文经典）",
    "zh_only": "仅中文文献",
    "balanced": "中外均衡（约各半）",
    "en_priority": "外文优先（中文仅保留必要的权威文献）",
}


def _split_list(value):
    return [x.strip() for x in re.split(r"[,，;；]", value or "") if x.strip()]


def cmd_profile(args):
    """查看/更新本机可复用用户档案（只存偏好与机构入口，绝不存密码/Cookie/Token）。"""
    profile, exists, path = load_user_profile()
    changed = False
    if args.set_lang:
        profile["language_preference"] = args.set_lang
        changed = True
    if args.institution is not None:
        profile["institution_name"] = args.institution
        changed = True
    if args.portal is not None:
        profile["library_portal_url"] = args.portal
        changed = True
    if args.dbs is not None:
        profile["preferred_databases"] = _split_list(args.dbs)
        changed = True
    if args.no_alt_formats:
        profile["allow_alt_formats"] = False
        changed = True
    if args.allow_alt_formats:
        profile["allow_alt_formats"] = True
        changed = True
    if changed:
        saved_path = save_user_profile(profile, path)
        exists = True
        print("用户档案已保存：%s" % saved_path)
    elif not exists:
        print("尚无用户档案（%s）；以下为默认值，用 --set-lang/--institution/--portal/--dbs 保存。" % path)
    _print_profile(profile, exists)
    return 0


def _print_profile(profile, exists=True):
    lang = profile.get("language_preference", "zh_priority")
    print("- 语言偏好：%s ｜ %s" % (lang, LANG_DESC.get(lang, "未知")))
    print("- 机构：%s ｜ 图书馆入口：%s" % (profile.get("institution_name") or "未设置",
                                     profile.get("library_portal_url") or "未设置"))
    print("- 首选数据库：%s" % ("、".join(profile.get("preferred_databases") or []) or "未设置"))
    print("- 授权策略：%s ｜ 允许非 PDF 可读版：%s" % (
        profile.get("auth_strategy", "auth_first"), "是" if profile.get("allow_alt_formats", True) else "否"))
    if not exists:
        print("- （未保存档案：首次使用请先向用户确认上述设置）")
from reading_pack import build as build_reading_pack
from reading_pack import locate as locate_quote_in_text
from reading_pack import search_pages, show_pages
from register_pdf import main as register_main
from validate_evidence import DEFAULT_MIN_QUOTE_LEN, run_batch


def cmd_init(args):
    p = task_paths(args.task_dir)
    profile, exists, _ = load_user_profile()
    for directory in (
        p["deliverables"], p["pdfs"], p["work"],
        p["text_dir"], p["analysis_dir"], p["reviews_dir"], p["verified_dir"],
    ):
        os.makedirs(directory, exist_ok=True)
    if not os.path.isfile(p["task_spec"]):
        spec = {
            "topic": args.topic or "",
            "created_at": date.today().isoformat(),
            "research_questions": [],
            "jurisdiction": args.jurisdiction or "",
            "law_as_of": args.law_as_of or "",
            "date_range": args.date_range or "近5年优先并保留经典文献",
            "target_count": args.target_count,
            "deep_read_count": args.deep_read_count,
            "language_preference": args.lang or profile.get("language_preference", "zh_priority"),
            "institution_name": args.institution if args.institution is not None else profile.get("institution_name", ""),
            "library_portal_url": args.portal if args.portal is not None else profile.get("library_portal_url", ""),
            "preferred_databases": (_split_list(args.dbs) if args.dbs is not None
                                    else profile.get("preferred_databases", [])),
            "auth_strategy": profile.get("auth_strategy", "auth_first"),
            "allow_alt_formats": bool(profile.get("allow_alt_formats", True)),
            "auth_confirmed": bool(args.auth_confirmed),
        }
        atomic_write_json(p["task_spec"], spec)
    else:
        spec = load_json(p["task_spec"])
        if args.auth_confirmed and not spec.get("auth_confirmed"):
            spec["auth_confirmed"] = True
            atomic_write_json(p["task_spec"], spec)
    print("任务目录就绪: %s（全文目录 %s/）" % (p["root"], os.path.basename(p["docs"])))
    _print_profile(spec, exists)
    return 0


def cmd_status(args):
    """输出 ~20 行紧凑状态摘要，替代断点续跑时反复读取数十 KB 大 JSON。"""
    p = task_paths(args.task_dir)
    if not os.path.isdir(p["root"]):
        print("目录不存在：%s" % p["root"], file=sys.stderr)
        return 1

    topic = ""
    papers = {}
    if os.path.isfile(p["papers"]):
        topic, papers = paper_map(load_json(p["papers"]))
    downloads = load_json(p["download_report"]) if os.path.isfile(p["download_report"]) else []
    dl_by_id = {str(d.get("paper_id")): d for d in downloads if d.get("paper_id")}
    audits = audit_map(load_json(p["pdf_audit"])) if os.path.isfile(p["pdf_audit"]) else {}

    analysis_ids = {os.path.basename(x).replace(".analysis.json", "")
                    for x in glob.glob(os.path.join(p["analysis_dir"], "*.analysis.json"))}
    review_ids = {os.path.basename(x).replace(".review.json", "")
                  for x in glob.glob(os.path.join(p["reviews_dir"], "*.review.json"))}
    verified_ids = {os.path.basename(x).replace(".analysis.json", "")
                    for x in glob.glob(os.path.join(p["verified_dir"], "*.analysis.json"))}
    fresh_verified_ids = set()
    stale_verified_ids = set()
    for pid in verified_ids:
        verified_path = os.path.join(p["verified_dir"], "%s.analysis.json" % pid)
        source_path = os.path.join(p["analysis_dir"], "%s.analysis.json" % pid)
        try:
            verified_card = load_json(verified_path)
            if (os.path.isfile(source_path)
                    and verified_card.get("analysis_sha256") == json_sha256(load_json(source_path))):
                fresh_verified_ids.add(pid)
            else:
                stale_verified_ids.add(pid)
        except (OSError, ValueError):
            stale_verified_ids.add(pid)
    skim_ids = {os.path.basename(x)[5:-4]
                for x in glob.glob(os.path.join(p["text_dir"], "skim_*.txt"))}

    active = [x for x in papers.values()
              if x.get("metadata_status") != "rejected" and not is_non_preferred_version(x)]
    meta_ok = [x for x in active if x.get("metadata_status") == "metadata_verified"]
    dl_ok = [x for x in meta_ok if dl_by_id.get(x["paper_id"], {}).get("status") == "basic_valid"]
    id_ok = [x for x in meta_ok if is_verified_pdf(audits.get(x["paper_id"]))]
    id_review = [x["paper_id"] for x in meta_ok
                 if audits.get(x["paper_id"], {}).get("identity_status") == "review"]
    high_star = [x["paper_id"] for x in sorted(id_ok, key=paper_sort_key)
                 if int(x.get("relevance_stars") or 0) >= 4]
    need_deep = [pid for pid in high_star if pid not in fresh_verified_ids]
    dl_ok_ids = {d["paper_id"] for d in dl_ok}
    caj_ids = [x["paper_id"] for x in meta_ok
               if dl_by_id.get(x["paper_id"], {}).get("status") == "caj_manual_only"]
    pending_oa = [x["paper_id"] for x in meta_ok
                  if x.get("oa_url") and x["paper_id"] not in dl_ok_ids and x["paper_id"] not in caj_ids]
    # 已尝试失败的 oa_url 不再反复推荐 fetch，改为提示走机构/浏览器/可读版获取
    failed_oa = [pid for pid in pending_oa if dl_by_id.get(pid, {}).get("status") == "failed"]
    untried_oa = [pid for pid in pending_oa if pid not in failed_oa]
    no_access = [x["paper_id"] for x in meta_ok
                 if not x.get("oa_url") and x["paper_id"] not in dl_ok_ids and x["paper_id"] not in caj_ids]
    need_review = sorted(analysis_ids - fresh_verified_ids, key=natural_id_key)

    spec = load_json(p["task_spec"]) if os.path.isfile(p["task_spec"]) else {}
    print("# Literature Scout 状态：%s" % (topic or spec.get("topic") or os.path.basename(p["root"])))
    lang = spec.get("language_preference") or "未设置"
    print("- 任务设置: 语言 %s ｜ 机构 %s ｜ 授权确认 %s ｜ 全文目录 %s/"
          % (lang, spec.get("institution_name") or "未设置",
             "是" if spec.get("auth_confirmed") else "否", os.path.basename(p["docs"])))
    print("- 关卡1 题录核验: %d/%d 有效篇目 metadata_verified（总台账 %d）"
          % (len(meta_ok), len(active), len(papers)))
    print("- 关卡2 全文获取: %d/%d basic_valid ｜ CAJ 备读 %d ｜ oa 未尝试 %d ｜ oa 已失败 %d ｜ 需机构获取 %d"
          % (len(dl_ok), len(meta_ok), len(caj_ids), len(untried_oa), len(failed_oa), len(no_access)))
    print("- 关卡3 身份审计: %d/%d verified；review 待人工核对 %d 篇%s"
          % (len(id_ok), len(dl_ok), len(id_review),
             (" [" + ",".join(id_review) + "]") if id_review else ""))
    print("- 阅读件就绪: %d 篇 skim/dump" % len(skim_ids))
    print("- 关卡4 证据复核: analysis %d ｜ reviews %d ｜ verified %d（stale/孤立 %d）"
          % (len(analysis_ids), len(review_ids), len(fresh_verified_ids), len(stale_verified_ids)))
    deliverables_exist = [name for name in ("阅读指南.md", "文献排序清单.md", "文献摘要.md", "文献综述矩阵.md")
                          if os.path.isfile(os.path.join(p["deliverables"], name))]
    print("- 关卡5 交付产物: %d/4（%s）" % (len(deliverables_exist), "、".join(deliverables_exist) or "未生成"))

    print("## 建议下一步")
    if not papers:
        print("1. 检索并写入 03_工作底稿/papers.json 与 search_log.jsonl")
    elif untried_oa:
        print("1. 运行 `litscout.py fetch %s` 下载 %d 篇公开 PDF（%s）"
              % (args.task_dir, len(untried_oa), ",".join(untried_oa[:8])))
    elif len(dl_ok) > len(id_ok) + len(id_review):
        print("1. 运行 `litscout.py audit %s` 完成身份审计与阅读件生成" % args.task_dir)
    elif id_review:
        print("1. 人工核对首页并将结论写入 text/manual_identity_review.json：%s" % ",".join(id_review))
    elif need_review:
        print("1. 对未受验卡执行隔离复核与校验（%s）：`litscout.py validate %s`"
              % (",".join(need_review), args.task_dir))
    elif need_deep:
        print("1. 为 ★★★★+ 核心文献建卡：`litscout.py init-card %s <Rxx>`（%s）"
              % (args.task_dir, ",".join(need_deep)))
    else:
        print("1. 运行 `litscout.py build %s` 生成/刷新全部 4 份交付件" % args.task_dir)
    blocked = failed_oa + no_access
    if blocked:
        print("2. 以下 %d 篇需经机构权限/浏览器获取（PDF 不可得时可存 HTML/DOCX/TXT 可读版或 CAJ 备读后 register）：%s"
              % (len(blocked), ",".join(sorted(blocked, key=natural_id_key)[:12])))
    return 0


API_UA = "LiteratureScout/3.1 (+https://github.com/CHSO1N/literature-scout)"


def _http_get_json(url, timeout=20, extra_headers=None):
    """优先 curl（带严格超时上限，对代理/SSL 中断更稳），失败再退回 urllib。"""
    headers = {"User-Agent": API_UA}
    if extra_headers:
        headers.update(extra_headers)
    errors = []
    if shutil.which("curl"):
        cmd = [
            "curl", "-sS", "-L",
            "--connect-timeout", "10",
            "--max-time", str(timeout),
            "--retry", "1",
            "--retry-delay", "1",
            "--retry-max-time", str(timeout + 5),
        ]
        for k, v in headers.items():
            cmd.extend(["-H", "%s: %s" % (k, v)])
        cmd.append(url)
        try:
            out = subprocess.run(cmd, capture_output=True, check=True, timeout=timeout + 10)
            return json.loads(out.stdout.decode("utf-8"))
        except (subprocess.SubprocessError, ValueError, OSError) as exc:
            errors.append("curl: %s" % exc)
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        errors.append("urllib: %s" % exc)
    raise RuntimeError("；".join(errors))


def _search_openalex(query, limit, title_only, year_from=None):
    params = {"per-page": str(min(max(limit, 1), 50)),
              "select": "id,doi,display_name,publication_year,authorships,primary_location,"
                        "open_access,language,cited_by_count,biblio,type"}
    filters = []
    if title_only:
        filters.append("title.search:" + query)
    else:
        params["search"] = query
    if year_from:
        filters.append("from_publication_date:%s-01-01" % year_from)
    if filters:
        params["filter"] = ",".join(filters)
    mailto = os.environ.get("LITSCOUT_MAILTO")
    if mailto:
        params["mailto"] = mailto
    headers = {}
    api_key = os.environ.get("OPENALEX_API_KEY")
    if api_key:
        headers["Authorization"] = "Bearer " + api_key.strip()
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
    data = _http_get_json(url, extra_headers=headers)
    if not isinstance(data, dict) or data.get("error"):
        err_msg = data.get("message") or data.get("error") if isinstance(data, dict) else "响应格式异常"
        raise RuntimeError("OpenAlex API 错误：%s" % err_msg)
    out = []
    for w in data.get("results", []):
        loc = w.get("primary_location") or {}
        src = loc.get("source") or {}
        bib = w.get("biblio") or {}
        pages = "-".join(x for x in (bib.get("first_page"), bib.get("last_page")) if x) or None
        out.append({
            "source": "openalex", "id": w.get("id"),
            "title": w.get("display_name") or "",
            "authors": [(a.get("author") or {}).get("display_name") for a in w.get("authorships") or []
                        if (a.get("author") or {}).get("display_name")],
            "year": w.get("publication_year"),
            "venue": src.get("display_name") or "",
            "doi": normalize_doi(w.get("doi")),
            "pages": pages, "type": w.get("type"), "language": w.get("language"),
            "oa_url": (w.get("open_access") or {}).get("oa_url") or "",
            "cited_by": w.get("cited_by_count"),
        })
    return url, out


def _search_crossref(query, limit, title_only, year_from=None):
    params = {("query.title" if title_only else "query.bibliographic"): query,
              "rows": str(min(max(limit, 1), 50)),
              "select": "DOI,title,author,issued,published-print,published-online,"
                        "container-title,page,type,is-referenced-by-count,link"}
    if year_from:
        params["filter"] = "from-pub-date:%s" % year_from
    mailto = os.environ.get("LITSCOUT_MAILTO")
    if mailto:
        params["mailto"] = mailto
    url = "https://api.crossref.org/works?" + urllib.parse.urlencode(params)
    data = _http_get_json(url)
    msg = data.get("message") if isinstance(data, dict) else None
    if not isinstance(msg, dict) or data.get("status") == "failed":
        raise RuntimeError("Crossref API 错误：%r" % (msg,))
    out = []
    for m in msg.get("items", []):
        authors = []
        for a in m.get("author") or []:
            name = (a.get("family") or "") + (" " + a["given"] if a.get("given") else "")
            authors.append(name.strip() or a.get("name") or "")
        date_holder = m.get("published-print") or m.get("published-online") or m.get("issued") or {}
        issued = (date_holder.get("date-parts") or [[None]])[0]
        oa_link = ""
        for lnk in m.get("link") or []:
            if "pdf" in (lnk.get("content-type") or "").lower() and lnk.get("URL"):
                oa_link = lnk["URL"]
                break
        out.append({
            "source": "crossref", "id": "https://doi.org/" + (m.get("DOI") or ""),
            "title": (m.get("title") or [""])[0],
            "authors": [a for a in authors if a],
            "year": issued[0] if issued else None,
            "venue": (m.get("container-title") or [""])[0],
            "doi": normalize_doi(m.get("DOI")),
            "pages": m.get("page"), "type": m.get("type"), "language": None,
            "oa_url": oa_link, "cited_by": m.get("is-referenced-by-count"),
        })
    return url, out


def cmd_search(args):
    """结构化检索 OpenAlex/Crossref：原始记录自动写入 search_log.jsonl，输出去重紧凑表。

    注意：OpenAlex/Crossref 对中文核心期刊覆盖有限；中文文献须经 CNKI/万方/维普（用户机构权限）检索。
    """
    p = task_paths(args.task_dir)
    os.makedirs(p["work"], exist_ok=True)
    sources = ["openalex", "crossref"] if args.source == "both" else [args.source]
    known = {}
    if os.path.isfile(p["papers"]):
        _, papers = paper_map(load_json(p["papers"]))
        for pid, paper in papers.items():
            if paper.get("doi"):
                known["doi:" + normalize_doi(paper["doi"])] = pid
            known["t:" + normalize_text(paper.get("title"))[:40]] = pid
    records = []
    failures = 0
    with open(p["search_log"], "a", encoding="utf-8") as log:
        for source in sources:
            fn = _search_openalex if source == "openalex" else _search_crossref
            try:
                url, rows = fn(args.query, args.limit, args.title_only, args.year_from)
            except RuntimeError as exc:
                failures += 1
                print("[%s 检索失败] %s" % (source, exc), file=sys.stderr)
                log.write(json.dumps({"date": date.today().isoformat(), "source": source,
                                      "query": args.query, "error": str(exc)}, ensure_ascii=False) + "\n")
                continue
            for row in rows:
                log.write(json.dumps(dict(row, date=date.today().isoformat(), query=args.query,
                                          request_url=url), ensure_ascii=False) + "\n")
            records.extend(rows)
    seen = {}
    for row in records:
        key = ("doi:" + row["doi"]) if row["doi"] else ("t:" + normalize_text(row["title"])[:40])
        if key in seen:
            seen[key]["source"] += "+" + row["source"]
            seen[key]["oa_url"] = seen[key]["oa_url"] or row["oa_url"]
            continue
        seen[key] = dict(row)
    print("检索「%s」：%d 条原始记录 → 去重 %d 条（已记入 %s）"
          % (args.query, len(records), len(seen), os.path.relpath(p["search_log"], p["root"])))
    for idx, row in enumerate(seen.values(), 1):
        in_ledger = known.get("doi:" + row["doi"]) if row["doi"] else None
        in_ledger = in_ledger or known.get("t:" + normalize_text(row["title"])[:40])
        authors = "、".join(row["authors"][:2]) + ("等" if len(row["authors"]) > 2 else "")
        print("%2d. [%s] %s｜%s｜%s%s%s%s" % (
            idx, row.get("year") or "?", authors or "佚名", row["title"][:60],
            (row["venue"] or "")[:24],
            ("｜doi:" + row["doi"]) if row["doi"] else "",
            "｜OA" if row["oa_url"] else "",
            ("｜已在台账 " + in_ledger) if in_ledger else ""))
    print("提示：作者/题名以本表与原始记录为准，勿用摘要式网页搜索结果补全（易张冠李戴）。")
    return 2 if failures == len(sources) else 0


def cmd_init_card(args):
    """从 pdf_audit.json 预填证据卡骨架（自动写入 pdf/text SHA-256，杜绝手抄哈希出错）。"""
    p = task_paths(args.task_dir)
    if not os.path.isfile(p["pdf_audit"]):
        print("缺少 %s，请先运行 audit" % p["pdf_audit"], file=sys.stderr)
        return 1
    audit = audit_map(load_json(p["pdf_audit"])).get(args.paper_id)
    if not audit:
        print("pdf_audit.json 中没有 %s" % args.paper_id, file=sys.stderr)
        return 1
    if not is_verified_pdf(audit):
        print("%s 身份状态为 %s，不能建证据卡（CAJ 备读/待核文件不进入自动核验）"
              % (args.paper_id, audit.get("identity_status")), file=sys.stderr)
        return 1
    os.makedirs(p["analysis_dir"], exist_ok=True)
    path = os.path.join(p["analysis_dir"], "%s.analysis.json" % args.paper_id)
    if os.path.isfile(path) and not args.force:
        if not args.refresh_hash:
            print("已存在 %s（如需重建请加 --force；仅需刷新哈希请用 --refresh-hash）" % path, file=sys.stderr)
            return 1
        card = load_json(path)
        card["pdf_sha256"] = audit.get("pdf_sha256")
        card["text_sha256"] = audit.get("text_sha256")
        atomic_write_json(path, card)
        print("已刷新 %s 的 pdf_sha256/text_sha256" % args.paper_id)
        return 0
    pid = args.paper_id
    n = max(1, args.claims)
    card = {
        "paper_id": pid,
        "pdf_sha256": audit.get("pdf_sha256"),
        "text_sha256": audit.get("text_sha256"),
        "coverage": "targeted_fulltext",
        "source_format": audit.get("source_format") or "pdf",
        "pagination_type": audit.get("pagination_type") or "pdf_page",
        "claims": [{
            "claim_id": "%s-C%02d" % (pid, i),
            "claim_type": "author_claim",
            "original_source": "",
            "claim": "",
            "evidence": [{"quote": "", "pdf_page": None, "printed_page": None}],
        } for i in range(1, n + 1)],
        "topic_relevance": [{"relation_type": "support", "content": "", "based_on_claims": ["%s-C01" % pid]}],
        "limitations": [{"content": "", "based_on_claims": ["%s-C01" % pid]}],
    }
    atomic_write_json(path, card)
    unit = "虚拟段号（非原版分页）" if card["pagination_type"] == "virtual_section" else "PDF 页序号"
    print("已生成证据卡骨架 %s（%d 条 claim；pdf_page 填 %s；不用的 claim 请删除）"
          % (os.path.relpath(path, p["root"]), n, unit))
    print("填写后：`litscout.py validate %s --paper %s --skeleton`" % (args.task_dir, pid))
    return 0


def _fetch_crossref_doi(doi):
    url = "https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="")
    data = _http_get_json(url)
    msg = data.get("message") if isinstance(data, dict) else {}
    return url, (msg if isinstance(msg, dict) else {})


def _crossref_metadata_mismatches(paper, msg):
    """比对 Crossref 核心题录；任一冲突都必须显式处理，不能只写日志。"""
    mismatches = []
    actual_title = (msg.get("title") or [""])[0]
    expected_titles = [paper.get("title"), paper.get("alt_title")]
    score = max((title_score(expected, actual_title) for expected in expected_titles if expected), default=0.0)
    if not actual_title or score < 0.88:
        mismatches.append("题名不一致（Crossref=%r，匹配度=%.3f）" % (actual_title, score))

    expected_year = paper.get("year")
    actual_years = set()
    for field in ("published-print", "published-online", "issued"):
        parts = (msg.get(field) or {}).get("date-parts") or []
        if parts and parts[0] and parts[0][0]:
            actual_years.add(parts[0][0])
    if expected_year and actual_years and expected_year not in actual_years:
        mismatches.append("年份不一致（台账=%s，Crossref=%s；含线上优先年份）" %
                          (expected_year, sorted(actual_years)))

    expected_authors = []
    if paper.get("authors"):
        expected_authors.append(paper["authors"][0])
    if paper.get("alt_authors"):
        expected_authors.append(paper["alt_authors"][0])
    actual_names = []
    for author in msg.get("author") or []:
        name = " ".join(x for x in (author.get("given"), author.get("family")) if x).strip()
        actual_names.append(name or author.get("name") or "")
    if expected_authors:
        if not actual_names:
            mismatches.append("Crossref 未返回作者，无法核对第一作者")
        elif not author_match(expected_authors, "\n".join(actual_names)):
            mismatches.append("作者不一致（Crossref=%s）" % "、".join(actual_names))
    return mismatches


def cmd_check_meta(args):
    p = task_paths(args.task_dir)
    if not os.path.isfile(p["papers"]):
        print("缺少 %s" % p["papers"], file=sys.stderr)
        return 1
    papers_data = load_json(p["papers"])
    issues = validate_papers_contract(papers_data)
    try:
        _, papers = paper_map(papers_data)
    except (KeyError, TypeError, ValueError) as exc:
        print("papers.json 无法解析：%s" % exc, file=sys.stderr)
        return 2

    if issues:
        print("papers.json 发现 %d 处契约问题：" % len(issues), file=sys.stderr)
        for line in issues:
            print("  - %s" % line, file=sys.stderr)
    else:
        print("papers.json 契约校验通过（共 %d 篇）。" % len(papers))

    verification_issues = []
    fetch_failures = 0
    if args.verify_doi:
        os.makedirs(p["work"], exist_ok=True)
        checked = 0
        with open(p["search_log"], "a", encoding="utf-8") as log:
            for pid in sorted(papers, key=natural_id_key):
                doi = normalize_doi(papers[pid].get("doi"))
                if not doi:
                    continue
                try:
                    url, msg = _fetch_crossref_doi(doi)
                    cr_title = (msg.get("title") or [""])[0]
                    cr_year = ((msg.get("published-print") or msg.get("published-online")
                                or msg.get("issued") or {}).get("date-parts") or [[None]])[0][0]
                    mismatches = _crossref_metadata_mismatches(papers[pid], msg)
                    log.write(json.dumps({
                        "date": date.today().isoformat(), "source": "crossref_doi_check",
                        "paper_id": pid, "url": url, "title": cr_title, "year": cr_year,
                        "container": (msg.get("container-title") or [""])[0],
                        "mismatches": mismatches,
                    }, ensure_ascii=False) + "\n")
                    checked += 1
                    if mismatches:
                        verification_issues.extend("%s: %s" % (pid, issue) for issue in mismatches)
                        print("[DOI冲突] %s: %s" % (pid, "；".join(mismatches)), file=sys.stderr)
                    else:
                        print("[DOI核验] %s: 核心题录一致 Crossref=(%s, %s)" % (pid, cr_year, cr_title[:60]))
                except Exception as exc:
                    fetch_failures += 1
                    print("[DOI失败] %s (%s): %s" % (pid, doi, exc), file=sys.stderr)
        print("Crossref DOI 核验完成 %d 篇；冲突 %d 项；请求失败 %d 篇。原始响应已追加至 %s"
              % (checked, len(verification_issues), fetch_failures, p["search_log"]))
    if fetch_failures:
        return 2
    return 1 if issues or verification_issues else 0


def cmd_fetch(args):
    p = task_paths(args.task_dir)
    if args.items:
        items = load_json(args.items)
    elif os.path.isfile(p["papers"]):
        existing = load_json(p["download_report"]) if os.path.isfile(p["download_report"]) else []
        existing_by_id = {str(e.get("paper_id")): e for e in existing if e.get("paper_id")}
        items = items_from_papers(load_json(p["papers"]), existing_by_id,
                                  overwrite=args.overwrite)
        atomic_write_json(p["items"], items)
    elif os.path.isfile(p["items"]):
        items = load_json(p["items"])
    else:
        print("找不到 papers.json 或 items.json", file=sys.stderr)
        return 1
    report = run_fetch(items, p["pdfs"], p["download_report"],
                       overwrite=args.overwrite, workers=args.workers)
    failed = [entry for entry in report
              if entry.get("status") not in ("basic_valid", "caj_manual_only")]
    return 1 if failed else 0


def cmd_register(args):
    p = task_paths(args.task_dir)
    argv = [
        "--papers", p["papers"],
        "--output-dir", p["pdfs"],
        "--report", p["download_report"],
    ]
    for item in args.file:
        argv += ["--file", item]
    if args.scan_dir:
        argv += ["--scan-dir", args.scan_dir]
    if args.auto_register:
        argv.append("--auto-register")
    if args.dedupe_dir:
        argv += ["--dedupe-dir", args.dedupe_dir]
    if args.apply:
        argv.append("--apply")
    if args.replace:
        argv.append("--replace")
    return register_main(argv)


def cmd_audit(args):
    p = task_paths(args.task_dir)
    try:
        run_audit(
            p["papers"], p["download_report"], p["text_dir"], p["pdf_audit"],
            force=args.force, engine=args.engine,
            with_reading_pack=(not args.no_reading_pack),
        )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


def cmd_read(args):
    p = task_paths(args.task_dir)
    if args.locate:
        return locate_quote_in_text(p["text_dir"], args.paper_id, args.locate)
    if args.pages:
        return show_pages(p["text_dir"], args.paper_id, args.pages)
    if args.search:
        return search_pages(p["text_dir"], args.paper_id, args.search,
                            window=args.window, max_hits=args.max_hits)
    # 默认刷新并打印该篇速读包路径与内容
    build_reading_pack(p["text_dir"], only=args.paper_id)
    skim_path = os.path.join(p["text_dir"], "skim_%s.txt" % args.paper_id)
    if os.path.isfile(skim_path):
        with open(skim_path, encoding="utf-8") as handle:
            print(handle.read())
        return 0
    print("找不到 %s 的阅读件" % args.paper_id, file=sys.stderr)
    return 1


def cmd_validate(args):
    p = task_paths(args.task_dir)
    if args.skeleton:
        return run_batch(
            p["analysis_dir"], p["text_dir"],
            skeleton_dir=p["reviews_dir"],
            paper=args.paper,
            min_quote_len=args.min_quote_len,
        )
    return run_batch(
        p["analysis_dir"], p["text_dir"],
        reviews_dir=p["reviews_dir"],
        output_dir=p["verified_dir"],
        paper=args.paper,
        min_quote_len=args.min_quote_len,
    )


def cmd_build(args):
    p = task_paths(args.task_dir)
    os.makedirs(p["deliverables"], exist_ok=True)
    code, included, excluded = run_build_matrix(
        p["papers"], p["verified_dir"], p["pdf_audit"],
        p["matrix"], p["matrix_audit"],
    )
    if code != 0:
        return code
    run_build_deliverables(
        p["papers"], p["pdf_audit"], p["verified_dir"], p["deliverables"],
        precomputed=(included, excluded),
    )
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_prof = sub.add_parser("profile", help="查看/保存本机用户档案（语言偏好、机构入口、首选库；不存密码）")
    p_prof.add_argument("--show", action="store_true")
    p_prof.add_argument("--set-lang", choices=sorted(LANGUAGE_PREFERENCES))
    p_prof.add_argument("--institution")
    p_prof.add_argument("--portal", help="机构图书馆/VPN/CARSI 入口 URL")
    p_prof.add_argument("--dbs", help="首选数据库，逗号分隔，如 CNKI,Wanfang,VIP")
    p_prof.add_argument("--no-alt-formats", action="store_true", help="只接受 PDF")
    p_prof.add_argument("--allow-alt-formats", action="store_true")
    p_prof.set_defaults(func=cmd_profile)

    p_init = sub.add_parser("init", help="初始化三分离任务目录与 task_spec.json")
    p_init.add_argument("task_dir")
    p_init.add_argument("--topic", default="")
    p_init.add_argument("--jurisdiction", default="")
    p_init.add_argument("--law-as-of", default="")
    p_init.add_argument("--date-range", default="")
    p_init.add_argument("--target-count", type=int, default=20)
    p_init.add_argument("--deep-read-count", type=int, default=6)
    p_init.add_argument("--lang", choices=sorted(LANGUAGE_PREFERENCES), help="覆盖档案中的语言偏好")
    p_init.add_argument("--institution")
    p_init.add_argument("--portal")
    p_init.add_argument("--dbs")
    p_init.add_argument("--auth-confirmed", action="store_true", help="标记用户已完成机构库登录")
    p_init.set_defaults(func=cmd_init)

    p_search = sub.add_parser("search", help="结构化检索 OpenAlex/Crossref 并自动记日志")
    p_search.add_argument("task_dir")
    p_search.add_argument("--query", required=True)
    p_search.add_argument("--source", choices=("openalex", "crossref", "both"), default="both")
    p_search.add_argument("--title-only", action="store_true")
    p_search.add_argument("--limit", type=int, default=20)
    p_search.add_argument("--year-from", type=int)
    p_search.set_defaults(func=cmd_search)

    p_status = sub.add_parser("status", help="一屏查看五关卡进度与下一步动作（省 Token）")
    p_status.add_argument("task_dir")
    p_status.set_defaults(func=cmd_status)

    p_meta = sub.add_parser("check-meta", help="校验 papers.json 契约，可选批量 DOI 核验")
    p_meta.add_argument("task_dir")
    p_meta.add_argument("--verify-doi", action="store_true")
    p_meta.set_defaults(func=cmd_check_meta)

    p_fetch = sub.add_parser("fetch", help="并发增量下载公开 PDF（三级回退）")
    p_fetch.add_argument("task_dir")
    p_fetch.add_argument("--items", help="显式指定 items.json（默认自动从 papers.json 筛选 oa_url）")
    p_fetch.add_argument("--overwrite", action="store_true")
    p_fetch.add_argument("--workers", type=int, default=4)
    p_fetch.set_defaults(func=cmd_fetch)

    p_reg = sub.add_parser("register", help="登记本地/浏览器下载的 PDF/HTML/MD/TXT/DOCX/CAJ，支持扫漏与去重")
    p_reg.add_argument("task_dir")
    p_reg.add_argument("--file", action="append", default=[])
    p_reg.add_argument("--scan-dir")
    p_reg.add_argument("--auto-register", action="store_true")
    p_reg.add_argument("--dedupe-dir")
    p_reg.add_argument("--apply", action="store_true")
    p_reg.add_argument("--replace", action="store_true", help="显式允许替换同名不同内容的目标文件")
    p_reg.set_defaults(func=cmd_register)

    p_audit = sub.add_parser("audit", help="增量身份审计＋文本提取＋自动刷新阅读件")
    p_audit.add_argument("task_dir")
    p_audit.add_argument("--force", action="store_true")
    p_audit.add_argument("--engine", choices=("auto", "pymupdf", "pypdf"), default="auto")
    p_audit.add_argument("--no-reading-pack", action="store_true")
    p_audit.set_defaults(func=cmd_audit)

    p_read = sub.add_parser("read", help="查看速读包，或按页码/关键词/引文精准切片读取")
    p_read.add_argument("task_dir")
    p_read.add_argument("paper_id")
    p_read.add_argument("--pages")
    p_read.add_argument("--search")
    p_read.add_argument("--locate")
    p_read.add_argument("--window", type=int, default=240)
    p_read.add_argument("--max-hits", type=int, default=15)
    p_read.set_defaults(func=cmd_read)

    p_card = sub.add_parser("init-card", help="按审计记录预填证据卡骨架（自动写 SHA-256）")
    p_card.add_argument("task_dir")
    p_card.add_argument("paper_id")
    p_card.add_argument("--claims", type=int, default=4)
    p_card.add_argument("--force", action="store_true")
    p_card.add_argument("--refresh-hash", action="store_true", help="已有卡片时仅刷新哈希")
    p_card.set_defaults(func=cmd_init_card)

    p_val = sub.add_parser("validate", help="批量预检生成复核模板/上下文包，或验收受验证据卡")
    p_val.add_argument("task_dir")
    p_val.add_argument("--paper")
    p_val.add_argument("--skeleton", action="store_true")
    p_val.add_argument("--min-quote-len", type=int, default=DEFAULT_MIN_QUOTE_LEN)
    p_val.set_defaults(func=cmd_validate)

    p_build = sub.add_parser("build", help="同源一次生成矩阵＋排序清单＋摘要＋阅读指南")
    p_build.add_argument("task_dir")
    p_build.set_defaults(func=cmd_build)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
