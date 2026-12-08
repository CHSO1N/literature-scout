#!/usr/bin/env python3
"""Literature Scout v4.0 统一 CLI 门面（懒加载冷启动、零转抄批量导入、并发 API、FTS5 索引与 Quote-First 自动锚定）。

子命令:
    litscout.py profile     [--show] [--set-lang zh_priority] [--institution ...] [--portal URL] [--dbs CNKI,Wanfang]
    litscout.py init        <task_dir> --topic "选题" [--lang ...] [--auth-confirmed]
    litscout.py status      <task_dir>
    litscout.py stats       <task_dir>                                         # 百篇级全景统计与 RQ 覆盖度
    litscout.py search      <task_dir> --query "..." [--source openalex|crossref|both] [--title-only] [--limit 20] [--save]
    litscout.py import-bib  <task_dir> <files...> [--no-authority] [--stars 3] [--dry-run]
    litscout.py check-meta  <task_dir> [--verify-doi] [--workers 16]
    litscout.py fetch       <task_dir> [--items ...] [--resolve-oa] [--overwrite] [--workers 8]
    litscout.py register    <task_dir> [--file R01=...] [--scan-dir ...] [--content-match] [--auto-register] [--dedupe-dir ...]
    litscout.py audit       <task_dir> [--force] [--engine auto|pymupdf|pypdf] [--workers N] [--no-reading-pack]
    litscout.py read        <task_dir> <paper_id> [--pages ... | --search ... | --locate ...]
    litscout.py dossier     <task_dir> [R01 ...] [--all] [--max-chars 5500]    # BM25 高密精读切片包
    litscout.py query       <task_dir> "<keywords>" [--paper R01] [--top-k 15] # 跨篇毫秒级 FTS5 查证
    litscout.py init-card   <task_dir> <paper_id> [--claims 4] [--force]
    litscout.py commit-card <task_dir> --input <json_or_-> [--no-skeleton]     # Quote-First 自动锚定页码/哈希
    litscout.py validate    <task_dir> [--paper R01] [--skeleton] [--min-quote-len 4]
    litscout.py snowball    <task_dir> [--mode local|api|both] [--paper R01] [--min-freq 2] [--limit 30]
    litscout.py build       <task_dir>
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

from pipeline_common import (
    LANGUAGE_PREFERENCES,
    atomic_write_json,
    audit_map,
    compute_priority,
    is_non_preferred_version,
    json_sha256,
    load_json,
    load_user_profile,
    natural_id_key,
    normalize_doi,
    normalize_text,
    paper_map,
    paper_sort_key,
    priority_tier,
    relevance_of,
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

API_UA = "LiteratureScout/4.0 (+https://github.com/CHSO1N/literature-scout)"
_OPENALEX_CIRCUIT_OPEN = False


# 懒加载薄封装（既保留 25ms 级冷启动，又兼容单元测试对 litscout.run_fetch 的 patch）
def run_fetch(*args, **kwargs):
    from fetch_pdfs import run_fetch as _run_fetch
    return _run_fetch(*args, **kwargs)


def _is_verified_pdf(audit):
    return (bool(audit)
            and audit.get("identity_status") == "verified"
            and audit.get("file_status") == "valid")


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
            "target_range": "20-25",
            "deep_read_count": args.deep_read_count,
            "search_plan": {
                "axis_a_core_terms": [],
                "axis_b_high_authority_terms": [],
                "axis_c_primary_or_comparative_terms": [],
                "axis_d_snowball": True,
                "quality_funnel": "核心期刊(CSSCI/北大核心/SSCI)+辑刊+博士论文优先，轴A放开全库补漏",
                "inclusion_criteria": ["与核心研究问题直接相关或提供关键机理/史料/方法支撑(R>=2)"],
                "exclusion_criteria": ["离题(R<=1)绝不凑数", "排除1-2页无规范注释普及短评"],
                "shortfall_note": "",
            },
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
    dossier_ids = {os.path.basename(x)[8:-3]
                   for x in glob.glob(os.path.join(p["dossiers_dir"], "dossier_*.md"))}
    has_fts = os.path.isfile(p["corpus_db"])

    active = [x for x in papers.values()
              if x.get("metadata_status") != "rejected" and not is_non_preferred_version(x)]
    meta_ok = [x for x in active if x.get("metadata_status") == "metadata_verified"]
    dl_ok = [x for x in meta_ok if dl_by_id.get(x["paper_id"], {}).get("status") == "basic_valid"]
    id_ok = [x for x in meta_ok if _is_verified_pdf(audits.get(x["paper_id"]))]
    id_review = [x["paper_id"] for x in meta_ok
                 if audits.get(x["paper_id"], {}).get("identity_status") == "review"]
    high_star = [x["paper_id"] for x in sorted(id_ok, key=paper_sort_key)
                 if compute_priority(x)[1] >= 4]
    need_deep = [pid for pid in high_star if pid not in fresh_verified_ids]
    dl_ok_ids = {d["paper_id"] for d in dl_ok}
    caj_ids = [x["paper_id"] for x in meta_ok
               if dl_by_id.get(x["paper_id"], {}).get("status") == "caj_manual_only"]
    pending_oa = [x["paper_id"] for x in meta_ok
                  if x.get("oa_url") and x["paper_id"] not in dl_ok_ids and x["paper_id"] not in caj_ids]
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
    print("- 阅读件与索引: skim %d 篇 ｜ dossier %d 篇 ｜ FTS5 索引 %s"
          % (len(skim_ids), len(dossier_ids), "就绪" if has_fts else "未建"))
    print("- 关卡4 证据复核: analysis %d ｜ reviews %d ｜ verified %d（stale/孤立 %d）"
          % (len(analysis_ids), len(review_ids), len(fresh_verified_ids), len(stale_verified_ids)))
    deliverables_exist = [name for name in ("阅读指南.md", "文献排序清单.md", "文献摘要.md", "文献综述矩阵.md")
                          if os.path.isfile(os.path.join(p["deliverables"], name))]
    print("- 关卡5 交付产物: %d/4（%s）" % (len(deliverables_exist), "、".join(deliverables_exist) or "未生成"))

    print("## 建议下一步")
    if not papers:
        print("1. 批量导入题录 (`litscout.py import-bib`) 或检索 (`litscout.py search`) 生成 papers.json")
    elif untried_oa:
        print("1. 运行 `litscout.py fetch %s` 下载 %d 篇公开 PDF（%s）"
              % (args.task_dir, len(untried_oa), ",".join(untried_oa[:8])))
    elif len(dl_ok) > len(id_ok) + len(id_review):
        print("1. 运行 `litscout.py audit %s` 完成多核身份审计与 FTS5 索引" % args.task_dir)
    elif id_review:
        print("1. 人工核对首页并将结论写入 text/manual_identity_review.json：%s" % ",".join(id_review))
    elif need_review:
        print("1. 对未受验卡执行隔离复核与校验（%s）：`litscout.py validate %s`"
              % (",".join(need_review), args.task_dir))
    elif need_deep:
        print("1. 为 ★★★★+ 核心文献生成 Dossier 并用 commit-card 自动锚定建卡（%s）"
              % ",".join(need_deep))
    else:
        print("1. 运行 `litscout.py build %s` 生成/刷新全部 4 份交付件" % args.task_dir)
    blocked = failed_oa + no_access
    if blocked:
        high_blocked = [pid for pid in sorted(blocked, key=natural_id_key)
                        if compute_priority(papers.get(pid) or {})[1] >= 4]
        if high_blocked:
            print("2. 优先获取 ★★★★+ 核心待补全文（%d 篇）：%s（可批量下载后 `--scan-dir --content-match --auto-register`）"
                  % (len(high_blocked), ",".join(high_blocked[:12])))
        else:
            print("2. 以下 %d 篇待机构/浏览器获取：%s"
                  % (len(blocked), ",".join(sorted(blocked, key=natural_id_key)[:12])))
    return 0


def cmd_stats(args):
    """百篇级台账全景分析：年代分布、核心刊分布、高频作者、权威度与研究问题覆盖度。"""
    p = task_paths(args.task_dir)
    if not os.path.isfile(p["papers"]):
        print("缺少 %s" % p["papers"], file=sys.stderr)
        return 1
    topic, papers = paper_map(load_json(p["papers"]))
    active = [x for x in papers.values()
              if x.get("metadata_status") != "rejected" and not is_non_preferred_version(x)]
    audits = audit_map(load_json(p["pdf_audit"])) if os.path.isfile(p["pdf_audit"]) else {}
    spec = load_json(p["task_spec"]) if os.path.isfile(p["task_spec"]) else {}

    years = Counter(int(x["year"]) for x in active if isinstance(x.get("year"), int))
    recent_5y = sum(cnt for y, cnt in years.items() if y >= date.today().year - 5)
    levels = Counter(str(x.get("authority_level") or "未标") for x in active)
    stars = Counter(compute_priority(x)[1] for x in active)
    venues = Counter(str(x.get("venue") or "未知") for x in active)
    authors = Counter(a for x in active for a in (x.get("authors") or []) if a)
    dtypes = Counter(str(x.get("document_type") or "unknown") for x in active)
    verified_full = sum(1 for x in active if _is_verified_pdf(audits.get(x["paper_id"])))

    print("# 全景统计：%s（有效 %d 篇，已核验全文 %d 篇）" % (topic or spec.get("topic") or "", len(active), verified_full))
    print("- 近 5 年文献：%d 篇（%.1f%%）；年代跨度：%s–%s" % (
        recent_5y, (recent_5y / len(active) * 100) if active else 0.0,
        min(years) if years else "?", max(years) if years else "?"))
    print("- 相关度分布：" + " ｜ ".join("%d★:%d" % (s, stars[s]) for s in sorted(stars, reverse=True)))
    print("- 权威度分布：" + " ｜ ".join("%s:%d" % (k, levels[k]) for k in sorted(levels)))
    print("- 文献类型：" + " ｜ ".join("%s:%d" % (k, v) for k, v in dtypes.most_common()))
    print("- 高频出处 Top 8：" + "；".join("%s(%d)" % (v, c) for v, c in venues.most_common(8)))
    print("- 高频作者 Top 8：" + "；".join("%s(%d)" % (a, c) for a, c in authors.most_common(8)))

    rqs = spec.get("research_questions") or []
    if rqs and os.path.isfile(p["corpus_db"]):
        from corpus_index import query_corpus
        print("- 已入库全文对研究问题（RQ）的 BM25 命中覆盖：")
        for idx, rq in enumerate(rqs, 1):
            hits = query_corpus(p["text_dir"], rq, top_k=50, db_path=p["corpus_db"])
            hit_papers = sorted({h["paper_id"] for h in hits}, key=natural_id_key)
            print("  RQ%d（%d 篇命中：%s）：%s" % (
                idx, len(hit_papers), ",".join(hit_papers[:8]) or "无", rq[:55]))
    return 0


def _http_get_json(url, timeout=18, extra_headers=None):
    """优先标准库 urllib（免每请求 fork curl 进程），TLS/网络异常时回退系统 curl。"""
    headers = {"User-Agent": API_UA, "Accept": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    errors = []
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
            parsed = json.loads(body)
            if isinstance(parsed, dict) and (parsed.get("error") or parsed.get("message")):
                return parsed
        except Exception:
            pass
        errors.append("urllib HTTP %d: %s" % (exc.code, body[:200] or exc.reason))
    except Exception as exc:  # noqa: BLE001
        errors.append("urllib: %s" % exc)

    if shutil.which("curl"):
        cmd = [
            "curl", "-sS", "-L",
            "--connect-timeout", "8",
            "--max-time", str(timeout),
            "--retry", "1",
            "--retry-delay", "1",
        ]
        for k, v in headers.items():
            cmd.extend(["-H", "%s: %s" % (k, v)])
        cmd.append(url)
        try:
            out = subprocess.run(cmd, capture_output=True, check=True, timeout=timeout + 8)
            return json.loads(out.stdout.decode("utf-8"))
        except (subprocess.SubprocessError, ValueError, OSError) as exc:
            errors.append("curl: %s" % exc)
    raise RuntimeError("；".join(errors))


def _openalex_headers():
    headers = {}
    api_key = os.environ.get("OPENALEX_API_KEY")
    if api_key:
        headers["Authorization"] = "Bearer " + api_key.strip()
    return headers


def _search_openalex(query, limit, title_only, year_from=None):
    global _OPENALEX_CIRCUIT_OPEN
    if _OPENALEX_CIRCUIT_OPEN and not os.environ.get("OPENALEX_API_KEY"):
        raise RuntimeError("OpenAlex 本会话已触发额度熔断（未配置 OPENALEX_API_KEY），已 0ms 跳过")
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
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
    data = _http_get_json(url, extra_headers=_openalex_headers())
    if not isinstance(data, dict) or data.get("error"):
        err_msg = str(data.get("message") or data.get("error") if isinstance(data, dict) else "响应格式异常")
        if "budget" in err_msg.lower() or "insufficient" in err_msg.lower():
            _OPENALEX_CIRCUIT_OPEN = True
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
    """并发结构化检索 OpenAlex/Crossref：自动落 search_log.jsonl，支持 --save 直写候选台账。"""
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

    def _run_one(src):
        fn = _search_openalex if src == "openalex" else _search_crossref
        return src, fn(args.query, args.limit, args.title_only, args.year_from)

    with open(p["search_log"], "a", encoding="utf-8") as log:
        with ThreadPoolExecutor(max_workers=len(sources)) as pool:
            futs = {pool.submit(_run_one, s): s for s in sources}
            for fut in as_completed(futs):
                src = futs[fut]
                try:
                    _, (url, rows) = fut.result()
                except RuntimeError as exc:
                    failures += 1
                    print("[%s 检索失败] %s" % (src, exc), file=sys.stderr)
                    log.write(json.dumps({"date": date.today().isoformat(), "source": src,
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
    if getattr(args, "save", False) and seen:
        from bib_importer import import_bib_files
        tmp_json = os.path.join(p["work"], "_last_search_import.json")
        atomic_write_json(tmp_json, list(seen.values()))
        res = import_bib_files(p, [tmp_json], auto_authority=True, default_stars=3)
        os.unlink(tmp_json)
        print("已自动合并写入 papers.json：新增 %d，补全 %d，跳过 %d（总台账 %d）"
              % (res["added"], res["enriched"], res["skipped"], res["total_papers"]))
    print("提示：作者/题名以本表与原始记录为准；中文核心文献建议经知网/万方批量导出题录后用 `import-bib` 秒级导入。")
    return 2 if failures == len(sources) else 0


def cmd_import_bib(args):
    """零转抄批量导入 RIS/RefWorks/CNKI/万方/NoteExpress/BibTeX/CSV/JSON 题录文件。"""
    from bib_importer import import_bib_files
    p = task_paths(args.task_dir)
    os.makedirs(p["work"], exist_ok=True)
    res = import_bib_files(
        p, args.files,
        auto_authority=(not args.no_authority),
        default_stars=args.stars,
        dry_run=args.dry_run,
    )
    tag = "（dry-run 未落盘）" if res["dry_run"] else ""
    print("批量题录导入完成%s：新增 %d 篇 ｜ 补全 %d 篇 ｜ 重复跳过 %d 篇 ｜ 台账总计 %d 篇"
          % (tag, res["added"], res["enriched"], res["skipped"], res["total_papers"]))
    for f in res["files"]:
        print("  - %s [%s]: 解析 %d → +%d 新增 / ~%d 补全 / =%d 跳过"
              % (f["file"], f["format"], f["parsed"], f["added"], f["enriched"], f["skipped"]))
    return 0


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
    if not _is_verified_pdf(audit):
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
    print("提示：也可直接使用 `litscout.py commit-card`（Quote-First 自动定位页码、印刷页码、双哈希并生成复核包）。")
    return 0


def cmd_commit_card(args):
    """Quote-First 自动锚定建卡：输入极简 claim+quotes JSON，1ms 自动定位页码/跨页/印刷页码/双哈希并产出复核包。"""
    from corpus_index import ground_and_commit_card
    p = task_paths(args.task_dir)
    if args.input == "-":
        payload = json.loads(sys.stdin.read())
    else:
        payload = load_json(args.input)
    res = ground_and_commit_card(
        p, payload,
        auto_skeleton=(not args.no_skeleton),
        min_quote_len=args.min_quote_len,
    )
    if not res["ok"]:
        print("commit-card 锚定/预检失败（%s）：" % res["paper_id"], file=sys.stderr)
        for err in res.get("errors") or []:
            msg = "  - %s: %s" % (err.get("claim_id", ""), err.get("error", ""))
            cm = err.get("closest_match")
            if cm:
                msg += " | 最接近原文 p.%s (sim=%.2f): %s" % (
                    cm["pdf_page"], cm["similarity"], cm["closest_excerpt"][:120])
            print(msg, file=sys.stderr)
        return 1
    print("commit-card 成功（%s）：%d 条 claim 自动锚定 → %s%s" % (
        res["paper_id"], res["claims_grounded"],
        os.path.relpath(res["analysis_path"], p["root"]),
        (" ｜ 复核包 " + os.path.relpath(res["review_pack_path"], p["root"])) if res.get("review_pack_path") else "",
    ))
    return 0


def cmd_preview(args):
    """清单先行确认视图：按综合分（相关度×权威度）输出三档待确认清单，并检查 20–25 篇目标规模。"""
    p = task_paths(args.task_dir)
    if not os.path.isfile(p["papers"]):
        print("缺少 %s" % p["papers"], file=sys.stderr)
        return 1
    topic, papers = paper_map(load_json(p["papers"]))
    spec = load_json(p["task_spec"]) if os.path.isfile(p["task_spec"]) else {}
    audits = audit_map(load_json(p["pdf_audit"])) if os.path.isfile(p["pdf_audit"]) else {}

    active = [x for x in papers.values()
              if x.get("metadata_status") != "rejected"
              and not is_non_preferred_version(x)
              and relevance_of(x) > 1]
    off_topic = [x for x in papers.values()
                 if x.get("metadata_status") != "rejected"
                 and not is_non_preferred_version(x)
                 and relevance_of(x) <= 1]

    tiers = {"core_deep": [], "direct_supplement": [], "background": []}
    for x in sorted(active, key=paper_sort_key):
        tiers.setdefault(priority_tier(x), []).append(x)

    print("# 待确认文献清单：%s（有效 %d 篇｜常规目标 20–25 篇）" % (
        topic or spec.get("topic") or "", len(active)))
    if len(active) < 20:
        note = ((spec.get("search_plan") or {}).get("shortfall_note")
                or spec.get("shortfall_note") or "").strip()
        print("> 提示：当前有效强相关篇数（%d）低于 20 篇；离题文献绝不凑数。%s" % (
            len(active), ("原因说明：" + note) if note else "若确难凑足，请在 task_spec.json 填写 shortfall_note 说明检索边界。"))
    if off_topic:
        print("> 已自动排除离题候选（R<=1）：%s" % ",".join(x["paper_id"] for x in off_topic))

    labels = [
        ("core_deep", "第一档｜推荐优先下载精读（核心骨架，A+/A/C 核心与高分切题）"),
        ("direct_supplement", "第二档｜直接切题补充（按需下载对照）"),
        ("background", "第三档｜全景背景与纵深对照（保留题录摘要即可）"),
    ]
    for key, heading in labels:
        rows = tiers.get(key) or []
        print("\n## %s（%d 篇）" % (heading, len(rows)))
        if not rows:
            print("（无）")
            continue
        print("| 编号 | 综合星级 | 综合分 | 相关/权威 | 标题 | 作者（年份） | 出处 | 全文状态 |")
        print("|---|---|---:|---|---|---|---|---|")
        for x in rows:
            sc, ps = compute_priority(x)
            st_icon = "✅已核验" if _is_verified_pdf(audits.get(x["paper_id"])) else ("🔗有OA" if x.get("oa_url") else "待下载")
            authors = "、".join(x.get("authors") or []) or "待核"
            print("| %s | %s | %.2f | R%d / %s | %s | %s（%s） | %s | %s |" % (
                x["paper_id"], "★" * ps + "☆" * (5 - ps), sc, relevance_of(x),
                x.get("authority_level") or "待核", str(x.get("title") or "").replace("|", "／"),
                authors, x.get("year") or "?", str(x.get("venue") or "").replace("|", "／"), st_icon,
            ))
    print("\n请用户确认：1) 是否增删或调整星级/权威度；2) 确认要进入下一步下载的篇目范围。")
    return 0


def cmd_dossier(args):
    """编译单篇或全部 ★★★★+ 已核验文献的紧凑 BM25 Evidence Dossier（<6KB，支持 1-shot 建卡）。"""
    from corpus_index import build_dossier
    p = task_paths(args.task_dir)
    targets = list(args.paper_ids or [])
    if args.all or not targets:
        if not os.path.isfile(p["pdf_audit"]):
            print("缺少 pdf_audit.json，请先运行 audit", file=sys.stderr)
            return 1
        audits = audit_map(load_json(p["pdf_audit"]))
        _, papers = paper_map(load_json(p["papers"])) if os.path.isfile(p["papers"]) else ("", {})
        targets = [
            pid for pid, a in sorted(audits.items(), key=lambda kv: natural_id_key(kv[0]))
            if _is_verified_pdf(a) and (args.all or compute_priority(papers.get(pid) or {})[1] >= 4)
        ]
    if not targets:
        print("没有符合条件的已核验文献可生成 Dossier。", file=sys.stderr)
        return 1
    for pid in targets:
        out_path, size = build_dossier(p, pid, max_chars=args.max_chars)
        print("%-8s → %s（%d 字符）" % (pid, os.path.relpath(out_path, p["root"]), size))
    return 0


def cmd_query(args):
    """跨全库（最高 200+ 篇）毫秒级 FTS5 BM25 全文检索，返回带页码的逐字原文上下文。"""
    from corpus_index import query_corpus
    p = task_paths(args.task_dir)
    hits = query_corpus(
        p["text_dir"], args.query,
        paper_id=args.paper, top_k=args.top_k, window=args.window,
        db_path=p["corpus_db"],
    )
    if not hits:
        print("未在已审计全文索引中检出匹配项：%s" % args.query)
        return 1
    print("FTS5 全文检索「%s」：命中 %d 段" % (args.query, len(hits)))
    for i, h in enumerate(hits, 1):
        print("%2d. [%s | %s | score=%.2f] %s" % (i, h["paper_id"], h["location"], h["score"], h["snippet"]))
    return 0


def _fetch_crossref_doi(doi):
    url = "https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="")
    data = _http_get_json(url)
    msg = data.get("message") if isinstance(data, dict) else {}
    return url, (msg if isinstance(msg, dict) else {})


def _crossref_metadata_mismatches(paper, msg):
    """比对 Crossref 核心题录；任一冲突都必须显式处理，不能只写日志。"""
    from audit_pdf import author_match, title_score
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
        doi_jobs = []
        for pid in sorted(papers, key=natural_id_key):
            doi = normalize_doi(papers[pid].get("doi"))
            if doi:
                doi_jobs.append((pid, doi))

        workers = max(1, min(int(getattr(args, "workers", 16) or 16), len(doi_jobs) or 1))

        def _check_one(job):
            pid, doi = job
            url, msg = _fetch_crossref_doi(doi)
            mismatches = _crossref_metadata_mismatches(papers[pid], msg)
            cr_title = (msg.get("title") or [""])[0]
            cr_year = ((msg.get("published-print") or msg.get("published-online")
                        or msg.get("issued") or {}).get("date-parts") or [[None]])[0][0]
            container = (msg.get("container-title") or [""])[0]
            return pid, doi, url, cr_title, cr_year, container, mismatches

        checked = 0
        results_by_pid = {}
        if workers == 1 or len(doi_jobs) <= 1:
            for job in doi_jobs:
                pid, doi = job
                try:
                    results_by_pid[pid] = ("ok", _check_one(job))
                except Exception as exc:
                    results_by_pid[pid] = ("err", (pid, doi, exc))
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                fut_map = {pool.submit(_check_one, job): job for job in doi_jobs}
                for fut in as_completed(fut_map):
                    pid, doi = fut_map[fut]
                    try:
                        results_by_pid[pid] = ("ok", fut.result())
                    except Exception as exc:
                        results_by_pid[pid] = ("err", (pid, doi, exc))

        with open(p["search_log"], "a", encoding="utf-8") as log:
            for pid, _ in doi_jobs:
                status, payload = results_by_pid[pid]
                if status == "err":
                    _, doi, exc = payload
                    fetch_failures += 1
                    print("[DOI失败] %s (%s): %s" % (pid, doi, exc), file=sys.stderr)
                    continue
                _, doi, url, cr_title, cr_year, container, mismatches = payload
                log.write(json.dumps({
                    "date": date.today().isoformat(), "source": "crossref_doi_check",
                    "paper_id": pid, "url": url, "title": cr_title, "year": cr_year,
                    "container": container, "mismatches": mismatches,
                }, ensure_ascii=False) + "\n")
                checked += 1
                if mismatches:
                    verification_issues.extend("%s: %s" % (pid, issue) for issue in mismatches)
                    print("[DOI冲突] %s: %s" % (pid, "；".join(mismatches)), file=sys.stderr)
                else:
                    print("[DOI核验] %s: 核心题录一致 Crossref=(%s, %s)" % (pid, cr_year, cr_title[:60]))
        print("Crossref DOI 并发核验完成 %d 篇；冲突 %d 项；请求失败 %d 篇。原始响应已追加至 %s"
              % (checked, len(verification_issues), fetch_failures, p["search_log"]))
    if fetch_failures:
        return 2
    return 1 if issues or verification_issues else 0


def _resolve_oa_for_papers(papers_data, workers=8):
    """OA 级联解析：对带 DOI 但缺 oa_url 的篇目并发查询 Unpaywall / OpenAlex 免费合法 PDF 地址。"""
    _, papers = paper_map(papers_data)
    mailto = os.environ.get("LITSCOUT_MAILTO") or "literature-scout@example.org"
    targets = [
        (pid, normalize_doi(paper.get("doi")))
        for pid, paper in sorted(papers.items(), key=lambda kv: natural_id_key(kv[0]))
        if paper.get("metadata_status") == "metadata_verified"
        and not is_non_preferred_version(paper)
        and not (paper.get("oa_url") or "").strip()
        and normalize_doi(paper.get("doi"))
    ]
    if not targets:
        return 0

    def _lookup(job):
        pid, doi = job
        try:
            url = "https://api.unpaywall.org/v2/%s?email=%s" % (
                urllib.parse.quote(doi, safe=""), urllib.parse.quote(mailto, safe=""))
            data = _http_get_json(url, timeout=12)
            best = data.get("best_oa_location") or {}
            oa = best.get("url_for_pdf") or best.get("url") or ""
            if oa:
                return pid, oa
        except Exception:
            pass
        if not _OPENALEX_CIRCUIT_OPEN or os.environ.get("OPENALEX_API_KEY"):
            try:
                oa_url = "https://api.openalex.org/works/https://doi.org/%s?select=open_access,best_oa_location" % (
                    urllib.parse.quote(doi, safe=""))
                data = _http_get_json(oa_url, timeout=12, extra_headers=_openalex_headers())
                best = data.get("best_oa_location") or {}
                oa = best.get("pdf_url") or (data.get("open_access") or {}).get("oa_url") or ""
                if oa:
                    return pid, oa
            except Exception:
                pass
        return pid, ""

    found = 0
    with ThreadPoolExecutor(max_workers=min(workers, len(targets))) as pool:
        for pid, oa in pool.map(_lookup, targets):
            if oa:
                papers[pid]["oa_url"] = oa
                found += 1
    return found


def cmd_fetch(args):
    from fetch_pdfs import items_from_papers
    p = task_paths(args.task_dir)
    if args.items:
        items = load_json(args.items)
    elif os.path.isfile(p["papers"]):
        papers_data = load_json(p["papers"])
        if getattr(args, "resolve_oa", False):
            added_oa = _resolve_oa_for_papers(papers_data, workers=max(4, int(args.workers or 4)))
            if added_oa:
                atomic_write_json(p["papers"], papers_data)
                print("OA 级联解析新增 %d 条合法免费全文链接。" % added_oa)
        existing = load_json(p["download_report"]) if os.path.isfile(p["download_report"]) else []
        existing_by_id = {str(e.get("paper_id")): e for e in existing if e.get("paper_id")}
        items = items_from_papers(papers_data, existing_by_id, overwrite=args.overwrite)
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
    from register_pdf import main as register_main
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
    if getattr(args, "content_match", False):
        argv.append("--content-match")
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
    from audit_pdf import run_audit
    p = task_paths(args.task_dir)
    try:
        run_audit(
            p["papers"], p["download_report"], p["text_dir"], p["pdf_audit"],
            force=args.force, engine=args.engine,
            with_reading_pack=(not args.no_reading_pack),
            workers=getattr(args, "workers", None),
        )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


def cmd_read(args):
    from reading_pack import build as build_reading_pack
    from reading_pack import locate as locate_quote_in_text
    from reading_pack import search_pages, show_pages
    p = task_paths(args.task_dir)
    if args.locate:
        return locate_quote_in_text(p["text_dir"], args.paper_id, args.locate)
    if args.pages:
        return show_pages(p["text_dir"], args.paper_id, args.pages)
    if args.search:
        return search_pages(p["text_dir"], args.paper_id, args.search,
                            window=args.window, max_hits=args.max_hits)
    build_reading_pack(p["text_dir"], only=args.paper_id)
    skim_path = os.path.join(p["text_dir"], "skim_%s.txt" % args.paper_id)
    if os.path.isfile(skim_path):
        with open(skim_path, encoding="utf-8") as handle:
            print(handle.read())
        return 0
    print("找不到 %s 的阅读件" % args.paper_id, file=sys.stderr)
    return 1


def cmd_validate(args):
    from validate_evidence import run_batch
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


def _api_snowball(papers, seed_ids, limit=30):
    """基于 OpenAlex referenced_works / cited_by 的双向引文图谱滚雪球（适用于带 DOI 文献）。"""
    global _OPENALEX_CIRCUIT_OPEN
    if _OPENALEX_CIRCUIT_OPEN and not os.environ.get("OPENALEX_API_KEY"):
        return {"error": "OpenAlex 额度熔断，跳过 API 引文图谱扩展", "candidates": []}
    seed_dois = [normalize_doi(papers[pid].get("doi")) for pid in seed_ids if pid in papers and papers[pid].get("doi")]
    if not seed_dois:
        return {"error": "种子篇目不含 DOI，无法调用外部引文图谱 API", "candidates": []}
    doi_filter = "|".join("https://doi.org/" + d for d in seed_dois[:25])
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode({
        "filter": "doi:" + doi_filter,
        "per-page": "50",
        "select": "id,doi,display_name,referenced_works,cited_by_api_url",
    })
    try:
        data = _http_get_json(url, extra_headers=_openalex_headers())
        if data.get("error"):
            if "budget" in str(data.get("message", "")).lower():
                _OPENALEX_CIRCUIT_OPEN = True
            return {"error": str(data.get("message") or data.get("error")), "candidates": []}
    except Exception as exc:
        return {"error": str(exc), "candidates": []}

    ref_counter = Counter()
    seed_oa_ids = set()
    for w in data.get("results") or []:
        wid = w.get("id")
        if wid:
            seed_oa_ids.add(wid)
        for ref_id in (w.get("referenced_works") or []):
            ref_counter[ref_id] += 1

    top_ref_ids = [rid.rsplit("/", 1)[-1] for rid, _ in ref_counter.most_common(min(limit, 50))
                   if rid not in seed_oa_ids]
    if not top_ref_ids:
        return {"candidates": []}
    meta_url = "https://api.openalex.org/works?" + urllib.parse.urlencode({
        "filter": "openalex:" + "|".join(top_ref_ids),
        "per-page": "50",
        "select": "id,doi,display_name,publication_year,authorships,primary_location,cited_by_count,open_access",
    })
    try:
        meta = _http_get_json(meta_url, extra_headers=_openalex_headers())
    except Exception as exc:
        return {"error": str(exc), "candidates": []}

    known_dois = {normalize_doi(p.get("doi")) for p in papers.values() if p.get("doi")}
    cands = []
    for w in meta.get("results") or []:
        doi = normalize_doi(w.get("doi"))
        cands.append({
            "title": w.get("display_name") or "",
            "year": w.get("publication_year"),
            "authors": [(a.get("author") or {}).get("display_name") for a in (w.get("authorships") or [])[:3]],
            "venue": ((w.get("primary_location") or {}).get("source") or {}).get("display_name") or "",
            "doi": doi or None,
            "oa_url": (w.get("open_access") or {}).get("oa_url") or None,
            "co_citation_count": ref_counter.get(w.get("id"), 1),
            "cited_by_count": w.get("cited_by_count") or 0,
            "in_ledger": bool(doi and doi in known_dois),
        })
    cands.sort(key=lambda c: (-c["co_citation_count"], -c["cited_by_count"]))
    return {"candidates": cands[:limit]}


def cmd_snowball(args):
    """引文图谱滚雪球：local 挖掘中文/多语种全文共被引《文献》；api 扩展带 DOI 文献 OpenAlex 引文网。"""
    from corpus_index import mine_local_references
    p = task_paths(args.task_dir)
    report = {"mode": args.mode}
    if args.mode in ("local", "both"):
        local_res = mine_local_references(p, min_freq=args.min_freq, top_k=args.limit)
        report["local_cocitation"] = local_res
        print("# 本地共被引挖掘（扫描 %d 篇全文；阈值 ≥%d 篇共引）" % (
            local_res["scanned_papers"], local_res["min_freq"]))
        for i, c in enumerate(local_res["candidates"][:20], 1):
            mark = " [已在台账]" if c["in_ledger"] else " [缺失候选]"
            print("%2d. 《%s》｜被 %d 篇引用（%s）%s" % (
                i, c["title"], c["citation_freq"], ",".join(c["cited_by_papers"]), mark))
    if args.mode in ("api", "both") and os.path.isfile(p["papers"]):
        _, papers = paper_map(load_json(p["papers"]))
        seeds = [args.paper] if args.paper else [
            pid for pid, x in sorted(papers.items(), key=lambda kv: paper_sort_key(kv[1]))
            if compute_priority(x)[1] >= 4
        ][:15]
        api_res = _api_snowball(papers, seeds, limit=args.limit)
        report["api_snowball"] = api_res
        if api_res.get("error"):
            print("[API 引文扩展提示] %s" % api_res["error"], file=sys.stderr)
        elif api_res.get("candidates"):
            print("\n# OpenAlex 双向引文共被引候选（Top %d）" % len(api_res["candidates"]))
            for i, c in enumerate(api_res["candidates"][:15], 1):
                mark = " [已在台账]" if c["in_ledger"] else ""
                print("%2d. [%s] %s｜%s（共引=%d, 总被引=%d）%s" % (
                    i, c.get("year") or "?", "、".join(c["authors"][:2]), c["title"][:55],
                    c["co_citation_count"], c["cited_by_count"], mark))
    atomic_write_json(p["snowball_report"], report)
    print("引文滚雪球报告已写入：%s" % os.path.relpath(p["snowball_report"], p["root"]))
    return 0


def cmd_build(args):
    from build_deliverables import run_build_deliverables
    from build_matrix import run_build_matrix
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
    p_init.add_argument("--target-count", type=int, default=22)
    p_init.add_argument("--deep-read-count", type=int, default=6)
    p_init.add_argument("--lang", choices=sorted(LANGUAGE_PREFERENCES), help="覆盖档案中的语言偏好")
    p_init.add_argument("--institution")
    p_init.add_argument("--portal")
    p_init.add_argument("--dbs")
    p_init.add_argument("--auth-confirmed", action="store_true", help="标记用户已完成机构库登录")
    p_init.set_defaults(func=cmd_init)

    p_search = sub.add_parser("search", help="并发结构化检索 OpenAlex/Crossref 并自动记日志")
    p_search.add_argument("task_dir")
    p_search.add_argument("--query", required=True)
    p_search.add_argument("--source", choices=("openalex", "crossref", "both"), default="both")
    p_search.add_argument("--title-only", action="store_true")
    p_search.add_argument("--limit", type=int, default=20)
    p_search.add_argument("--year-from", type=int)
    p_search.add_argument("--save", action="store_true", help="自动合并去重写入 papers.json")
    p_search.set_defaults(func=cmd_search)

    p_imp = sub.add_parser("import-bib", help="零转抄批量导入 RIS/RefWorks/CNKI/万方/NoteExpress/BibTeX/CSV/JSON")
    p_imp.add_argument("task_dir")
    p_imp.add_argument("files", nargs="+", help="导出的题录文件路径（可多个）")
    p_imp.add_argument("--no-authority", action="store_true", help="跳过内置核心期刊参考表预标")
    p_imp.add_argument("--stars", type=int, default=3, choices=(1, 2, 3, 4, 5), help="新导入条目默认相关度星级")
    p_imp.add_argument("--dry-run", action="store_true", help="仅预览解析与去重结果，不写盘")
    p_imp.set_defaults(func=cmd_import_bib)

    p_status = sub.add_parser("status", help="一屏查看五关卡进度与下一步动作（省 Token）")
    p_status.add_argument("task_dir")
    p_status.set_defaults(func=cmd_status)

    p_stats = sub.add_parser("stats", help="百篇级台账全景统计（年代/期刊/作者/权威度/RQ 覆盖）")
    p_stats.add_argument("task_dir")
    p_stats.set_defaults(func=cmd_stats)

    p_prev = sub.add_parser("preview", help="清单先行确认视图：按综合分（相关度×权威度）输出三档待确认清单")
    p_prev.add_argument("task_dir")
    p_prev.set_defaults(func=cmd_preview)

    p_meta = sub.add_parser("check-meta", help="校验 papers.json 契约，可选高并发批量 DOI 核验")
    p_meta.add_argument("task_dir")
    p_meta.add_argument("--verify-doi", action="store_true")
    p_meta.add_argument("--workers", type=int, default=16, help="DOI 并发核验线程数（默认 16）")
    p_meta.set_defaults(func=cmd_check_meta)

    p_fetch = sub.add_parser("fetch", help="并发增量下载公开 PDF（三级回退 + 可选 OA 级联解析）")
    p_fetch.add_argument("task_dir")
    p_fetch.add_argument("--items", help="显式指定 items.json（默认自动从 papers.json 筛选 oa_url）")
    p_fetch.add_argument("--resolve-oa", action="store_true", help="下载前通过 Unpaywall/OpenAlex 自动补全免费 OA 链接")
    p_fetch.add_argument("--overwrite", action="store_true")
    p_fetch.add_argument("--workers", type=int, default=8)
    p_fetch.set_defaults(func=cmd_fetch)

    p_reg = sub.add_parser("register", help="登记本地/浏览器下载全文（支持 magic bytes 无后缀嗅探与首页内容扫漏）")
    p_reg.add_argument("task_dir")
    p_reg.add_argument("--file", action="append", default=[])
    p_reg.add_argument("--scan-dir")
    p_reg.add_argument("--content-match", action="store_true", help="对未命中文件名的 PDF 自动读前 2 页内容匹配台账")
    p_reg.add_argument("--auto-register", action="store_true")
    p_reg.add_argument("--dedupe-dir")
    p_reg.add_argument("--apply", action="store_true")
    p_reg.add_argument("--replace", action="store_true", help="显式允许替换同名不同内容的目标文件")
    p_reg.set_defaults(func=cmd_register)

    p_audit = sub.add_parser("audit", help="多核并行增量身份审计＋文本提取＋SQLite FTS5 索引＋刷新阅读件")
    p_audit.add_argument("task_dir")
    p_audit.add_argument("--force", action="store_true")
    p_audit.add_argument("--engine", choices=("auto", "pymupdf", "pypdf"), default="auto")
    p_audit.add_argument("--workers", type=int, default=None, help="并行进程数（默认自动取 CPU 核心数，上限 8）")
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

    p_dos = sub.add_parser("dossier", help="编译基于研究问题 BM25 预召回的 Evidence Dossier（<6KB，1-shot 建卡）")
    p_dos.add_argument("task_dir")
    p_dos.add_argument("paper_ids", nargs="*", help="指定篇目编号（省略则默认生成全部 ★★★★+ 已核验篇目）")
    p_dos.add_argument("--all", action="store_true", help="为全部已核验篇目生成 Dossier")
    p_dos.add_argument("--max-chars", type=int, default=5500)
    p_dos.set_defaults(func=cmd_dossier)

    p_q = sub.add_parser("query", help="跨全库毫秒级 FTS5 BM25 全文检索（支持中英文）")
    p_q.add_argument("task_dir")
    p_q.add_argument("query")
    p_q.add_argument("--paper", help="限定单篇 paper_id")
    p_q.add_argument("--top-k", type=int, default=15)
    p_q.add_argument("--window", type=int, default=220)
    p_q.set_defaults(func=cmd_query)

    p_card = sub.add_parser("init-card", help="按审计记录预填证据卡骨架（自动写 SHA-256）")
    p_card.add_argument("task_dir")
    p_card.add_argument("paper_id")
    p_card.add_argument("--claims", type=int, default=4)
    p_card.add_argument("--force", action="store_true")
    p_card.add_argument("--refresh-hash", action="store_true", help="已有卡片时仅刷新哈希")
    p_card.set_defaults(func=cmd_init_card)

    p_commit = sub.add_parser("commit-card", help="Quote-First 自动锚定建卡（1ms 自动反填页码/印刷页码/双哈希＋复核包）")
    p_commit.add_argument("task_dir")
    p_commit.add_argument("--input", required=True, help="极简证据卡 JSON 文件路径，或 '-' 从 stdin 读取")
    p_commit.add_argument("--no-skeleton", action="store_true", help="仅写入 analysis JSON，不自动生成隔离复核包")
    p_commit.add_argument("--min-quote-len", type=int, default=4)
    p_commit.set_defaults(func=cmd_commit_card)

    p_val = sub.add_parser("validate", help="批量预检生成复核模板/上下文包，或验收受验证据卡")
    p_val.add_argument("task_dir")
    p_val.add_argument("--paper")
    p_val.add_argument("--skeleton", action="store_true")
    p_val.add_argument("--min-quote-len", type=int, default=4)
    p_val.set_defaults(func=cmd_validate)

    p_snow = sub.add_parser("snowball", help="引文图谱滚雪球（local 中文/多语种共被引挖掘 + api OpenAlex 双向引文扩展）")
    p_snow.add_argument("task_dir")
    p_snow.add_argument("--mode", choices=("local", "api", "both"), default="both")
    p_snow.add_argument("--paper", help="限定单篇种子（仅 api 模式）")
    p_snow.add_argument("--min-freq", type=int, default=2, help="local 模式最低共被引篇数（默认 2）")
    p_snow.add_argument("--limit", type=int, default=30)
    p_snow.set_defaults(func=cmd_snowball)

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
