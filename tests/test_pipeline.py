#!/usr/bin/env python3
"""Literature Scout v3.1 零外部网络依赖回归测试套件。"""
import argparse
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import audit_pdf
import build_deliverables
import build_matrix
import fetch_pdfs
import litscout
import pipeline_common as pc
import reading_pack
import register_pdf
import validate_evidence

try:
    import pypdf  # noqa: F401
    _HAS_PDF_BACKEND = True
except ImportError:
    try:
        import fitz  # noqa: F401
        _HAS_PDF_BACKEND = True
    except ImportError:
        _HAS_PDF_BACKEND = False


def make_minimal_pdf(path, page_texts, pad_bytes=12000):
    """生成最小合法、可被 pypdf 真实解析的纯 ASCII 多页 PDF（含 padding 满足 ≥10KB）。"""
    objects = []

    def add_obj(body_bytes):
        objects.append(body_bytes)
        return len(objects)

    catalog_id = add_obj(b"")  # placeholder 1
    pages_id = add_obj(b"")    # placeholder 2
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    page_ids = []
    for text in page_texts:
        safe = (text or "").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        lines = safe.splitlines() or [""]
        commands = ["BT", "/F1 12 Tf", "50 750 Td"]
        for idx, line in enumerate(lines):
            if idx > 0:
                commands.append("0 -16 Td")
            commands.append("(%s) Tj" % line)
        commands.append("ET")
        stream = "\n".join(commands).encode("latin-1", errors="replace")
        content_id = add_obj(
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream)
        )
        pid = add_obj(
            b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
            % (pages_id, font_id, content_id)
        )
        page_ids.append(pid)

    kids = b" ".join(b"%d 0 R" % pid for pid in page_ids)
    objects[catalog_id - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id
    objects[pages_id - 1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(page_ids))

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    if pad_bytes:
        buf.write(b"%" + b"A" * pad_bytes + b"\n")
    offsets = [0]
    for idx, body in enumerate(objects, 1):
        offsets.append(buf.tell())
        buf.write(b"%d 0 obj\n" % idx)
        buf.write(body)
        buf.write(b"\nendobj\n")
    xref_pos = buf.tell()
    buf.write(b"xref\n0 %d\n" % (len(objects) + 1))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(b"%010d 00000 n \n" % off)
    buf.write(
        b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, catalog_id, xref_pos)
    )
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(buf.getvalue())
    return path


class TestLiteratureScoutV3(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_synthesis_cjk_adjacent_boundary(self):
        """P0-1: 紧邻中文字符的幻觉编号必须被拦住，合法编号应放行。"""
        included = [{"paper": {"paper_id": "R01"}, "claims": [{"claim_id": "R01-C01"}]}]
        papers = {"R01": {"paper_id": "R01"}}

        # 合法紧邻中文应通过
        ok_md = "## 综合观察（推断）\n\n参见R01-C01的论述可知制度演变。\n\n## 未进入矩阵的记录\n"
        build_matrix.validate_synthesis(ok_md, included, papers)

        # 紧邻中文的幻觉裸编号 R99 必须报错
        bad_paper = "## 综合观察（推断）\n\n参见R01-C01，但与R99相反。\n\n## 未进入矩阵的记录\n"
        with self.assertRaises(ValueError) as ctx1:
            build_matrix.validate_synthesis(bad_paper, included, papers)
        self.assertIn("R99", str(ctx1.exception))

        # 紧邻中文的未收录 claim 必须报错
        bad_claim = "## 综合观察（推断）\n\n参见R01-C99的论述。\n\n## 未进入矩阵的记录\n"
        with self.assertRaises(ValueError) as ctx2:
            build_matrix.validate_synthesis(bad_claim, included, papers)
        self.assertIn("R01-C99", str(ctx2.exception))

    def test_basic_pdf_check_transient_vs_permanent(self):
        """P0-5c: 缺 %%EOF 抛 TransientDownloadError 允许重试；HTML 抛 PermanentPdfError。"""
        html_path = os.path.join(self.root, "fake.pdf")
        with open(html_path, "wb") as h:
            h.write(b"<!doctype html><html><body>Login</body></html>" + b"x" * 12000)
        with self.assertRaises(pc.PermanentPdfError):
            pc.basic_pdf_check(html_path)

        trunc_path = os.path.join(self.root, "trunc.pdf")
        make_minimal_pdf(trunc_path, ["Hello world"])
        with open(trunc_path, "rb") as h:
            raw = h.read().replace(b"%%EOF", b"XXXXX")
        with open(trunc_path, "wb") as h:
            h.write(raw)
        with self.assertRaises(pc.TransientDownloadError):
            pc.basic_pdf_check(trunc_path)

    def test_fetch_merges_report_and_unique_path_no_loop(self):
        """P0-5a/5b: fetch 不覆盖已有 register 记录；unique_path 撞名不死循环。"""
        used = set()
        paths = [fetch_pdfs.unique_path(self.root, "dup.pdf", "R01", used) for _ in range(5)]
        self.assertEqual(len(set(paths)), 5)

        outdir = os.path.join(self.root, "pdfs")
        os.makedirs(outdir, exist_ok=True)
        existing_pdf = make_minimal_pdf(os.path.join(outdir, "R01_existing.pdf"), ["Existing"])
        report_path = os.path.join(self.root, "download_report.json")
        pc.atomic_write_json(report_path, [{
            "paper_id": "R01",
            "status": "basic_valid",
            "path": existing_pdf,
            "sha256": pc.file_sha256(existing_pdf),
        }])
        # 空下载队列运行 fetch，必须保留 R01
        with redirect_stdout(io.StringIO()):
            report = fetch_pdfs.run_fetch([], outdir, report_path)
        self.assertEqual([r["paper_id"] for r in report], ["R01"])
        self.assertEqual(report[0]["status"], "basic_valid")

    @unittest.skipUnless(_HAS_PDF_BACKEND, "requires pypdf or pymupdf")
    def test_same_title_different_author_falls_to_review(self):
        """P0-4: 同名不同作者 PDF 即使标题 100% 匹配，也必须落 review。"""
        pdf_path = make_minimal_pdf(
            os.path.join(self.root, "paper.pdf"),
            ["Criminal Procedure Reform in Ancient China\nBy Author Bob\nPage 1 body text.",
             "Second page content for article check."],
        )
        text_dir = os.path.join(self.root, "text")
        os.makedirs(text_dir, exist_ok=True)
        item = {"paper_id": "R01", "path": pdf_path}
        wrong_author_paper = {
            "paper_id": "R01",
            "title": "Criminal Procedure Reform in Ancient China",
            "authors": ["Alice"],
            "year": 2024,
            "venue": "Law Review",
            "document_type": "article",
            "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"],
        }
        res_wrong = audit_pdf.audit_one(item, wrong_author_paper, text_dir)
        self.assertEqual(res_wrong["identity_status"], "review")
        self.assertIn("同名", res_wrong["reason"])

        right_author_paper = dict(wrong_author_paper, authors=["Bob"])
        res_right = audit_pdf.audit_one(item, right_author_paper, text_dir)
        self.assertEqual(res_right["identity_status"], "verified")

    def test_reading_pack_filters_noise_and_picks_dissertation_sections(self):
        """P1-2: 排除小数/参考文献噪声，正确抽取学位论文摘要页与结论页，并支持切片/跨页定位。"""
        text_dir = os.path.join(self.root, "text")
        pages = [
            {"pdf_page": 1, "printed_page": None, "text": "吉林大学\n博士学位论文\n清代法律研究\n作者：张三"},
            {"pdf_page": 2, "printed_page": "I",
             "text": "摘 要\n本文系统考察清代存留养亲制度中老亲资格的伦理化限缩过程。" + "研究内容详述。" * 25},
            {"pdf_page": 3, "printed_page": "1",
             "text": "第一章 绪论\n一、选题缘起\n32.5%，扩大死刑的比例为 23.8%。\n1. 张三. 法律史[J]. 法学研究, 2020.\n跨越两页的开头段落：清代律例对老亲年龄"},
            {"pdf_page": 4, "printed_page": "2",
             "text": "与品行施加了双重约束，体现礼法合流趋势。"},
            {"pdf_page": 5, "printed_page": "140",
             "text": "结 论\n综上所述，清代老亲资格呈现出显著的伦理化限缩轨迹。" + "核心结论论证。" * 25},
            {"pdf_page": 6, "printed_page": "145",
             "text": "参考文献\n[1] 某文献\n"},
            {"pdf_page": 7, "printed_page": "147",
             "text": "致 谢\n感谢父母与导师七年来的悉心教导。" + "感谢内容。" * 20},
        ]
        pc.atomic_write_json(os.path.join(text_dir, "R09.pages.json"), {
            "paper_id": "R09",
            "pdf_sha256": "abc",
            "text_sha256": pc.pages_text_sha256(pages),
            "pages": pages,
        })
        with redirect_stdout(io.StringIO()):
            reading_pack.build(text_dir)

        heads = pc.load_json(os.path.join(text_dir, "index_R09.json"))
        head_texts = [h["heading"] for h in heads]
        self.assertIn("第一章 绪论", head_texts)
        self.assertIn("一、选题缘起", head_texts)
        self.assertFalse(any("32.5%" in h for h in head_texts))
        self.assertFalse(any("[J]" in h for h in head_texts))

        with open(os.path.join(text_dir, "skim_R09.txt"), encoding="utf-8") as h:
            skim = h.read()
        self.assertIn("伦理化限缩过程", skim)
        self.assertIn("伦理化限缩轨迹", skim)
        self.assertNotIn("感谢父母与导师", skim)

        # 测试跨页 locate
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = reading_pack.locate(text_dir, "R09", "清代律例对老亲年龄与品行施加了双重约束")
        self.assertEqual(code, 0)
        self.assertIn("pdf_page 3 | printed 1 → pdf_page 4 | printed 2", buf.getvalue())

        # 测试 --search 切片
        sbuf = io.StringIO()
        with redirect_stdout(sbuf):
            scode = reading_pack.search_pages(text_dir, "R09", "礼法合流")
        self.assertEqual(scode, 0)
        self.assertIn("pdf_page 4", sbuf.getvalue())

    def test_register_scan_and_dedupe(self):
        """P1: 扫漏识别未登记高置信 PDF，安全去重只删哈希一致副本。"""
        task_dir = os.path.join(self.root, "task")
        p = pc.task_paths(task_dir)
        os.makedirs(p["pdfs"], exist_ok=True)
        os.makedirs(p["work"], exist_ok=True)
        dl_dir = os.path.join(self.root, "Downloads")
        os.makedirs(dl_dir, exist_ok=True)

        pc.atomic_write_json(p["papers"], {
            "topic": "测试",
            "papers": [{
                "paper_id": "R01",
                "title": "Legal History Study",
                "authors": ["Zhang"],
                "year": 2024,
                "venue": "Journal",
                "document_type": "article",
                "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"],
            }],
        })
        src_pdf = make_minimal_pdf(
            os.path.join(dl_dir, "Legal History Study_Zhang.pdf"),
            ["Legal History Study by Zhang", "Page 2"],
        )
        other_pdf = make_minimal_pdf(
            os.path.join(dl_dir, "Unrelated_File.pdf"),
            ["Totally other file", "Page 2"],
        )
        with redirect_stdout(io.StringIO()):
            code = register_pdf.main([
                "--papers", p["papers"],
                "--output-dir", p["pdfs"],
                "--report", p["download_report"],
                "--scan-dir", dl_dir, "--auto-register",
            ])
        self.assertEqual(code, 0)
        report = pc.load_json(p["download_report"])
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0]["status"], "basic_valid")

        # dry-run 不删
        with redirect_stdout(io.StringIO()):
            register_pdf.main([
                "--papers", p["papers"],
                "--output-dir", p["pdfs"],
                "--report", p["download_report"],
                "--dedupe-dir", dl_dir,
            ])
        self.assertTrue(os.path.isfile(src_pdf))

        # --apply 只删哈希一致的副本，保留无关文件
        with redirect_stdout(io.StringIO()):
            register_pdf.main([
                "--papers", p["papers"],
                "--output-dir", p["pdfs"],
                "--report", p["download_report"],
                "--dedupe-dir", dl_dir, "--apply",
            ])
        self.assertFalse(os.path.isfile(src_pdf))
        self.assertTrue(os.path.isfile(other_pdf))

    @unittest.skipUnless(_HAS_PDF_BACKEND, "requires pypdf or pymupdf")
    def test_end_to_end_cli_pipeline_and_coherence(self):
        """端到端验收：init → check-meta → register → audit → validate(错页拒写/跨页通过/上下文包) → build(同源+version_of)。"""
        task_dir = os.path.join(self.root, "e2e_task")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["init", task_dir, "--topic", "端到端测试"]), 0)
        p = pc.task_paths(task_dir)

        # 创建两篇 PDF（R01 主版本；R02 为 R01 预印本 version_of；R03 0通过假卡测试同源过滤）
        raw_dir = os.path.join(self.root, "raw")
        pdf1 = make_minimal_pdf(
            os.path.join(raw_dir, "r01.pdf"),
            [
                "Empirical Analysis of Judicial Discretion\nAuthor: Alice Smith\nAbstract: We examine discretion.",
                "In section two, we demonstrate that judicial discretion narrows over time due to statutory rules.",
                "Across the boundary this exact sentence continues",
                "onto page four with clear empirical confirmation across provinces.",
            ],
        )
        pdf2 = make_minimal_pdf(
            os.path.join(raw_dir, "r02.pdf"),
            ["Empirical Analysis of Judicial Discretion\nAuthor: Alice Smith\nPreprint version.", "Page 2"],
        )
        pc.atomic_write_json(p["papers"], {
            "topic": "端到端测试",
            "papers": [
                {
                    "paper_id": "R01",
                    "title": "Empirical Analysis of Judicial Discretion",
                    "authors": ["Alice Smith"],
                    "year": 2024,
                    "venue": "Journal of Law",
                    "pages": "10-25",
                    "document_type": "article",
                    "doi": None,
                    "official_url": "https://example.org/r01",
                    "oa_url": None,
                    "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"],
                    "version_of": None,
                    "relevance_stars": 5,
                    "authority_level": "A",
                },
                {
                    "paper_id": "R02",
                    "title": "Empirical Analysis of Judicial Discretion (Preprint)",
                    "authors": ["Alice Smith"],
                    "year": 2023,
                    "venue": "SSRN",
                    "document_type": "preprint",
                    "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"],
                    "version_of": "R01",
                    "relevance_stars": 4,
                    "authority_level": "E",
                },
                {
                    "paper_id": "R03",
                    "title": "Open Access Pending Paper",
                    "authors": ["Carol Lee"],
                    "year": 2024,
                    "venue": "Open Law",
                    "document_type": "article",
                    "oa_url": "https://example.org/r03.pdf",
                    "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"],
                    "version_of": None,
                    "relevance_stars": 3,
                    "authority_level": "B",
                },
            ],
        })

        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["check-meta", task_dir]), 0)
            self.assertEqual(litscout.main([
                "register", task_dir,
                "--file", "R01=" + pdf1,
                "--file", "R02=" + pdf2,
            ]), 0)
            self.assertEqual(litscout.main(["audit", task_dir]), 0)

        audit = pc.audit_map(pc.load_json(p["pdf_audit"]))
        self.assertEqual(audit["R01"]["identity_status"], "verified")

        # 1) 写错页 + 短引文 analysis，validate --skeleton 必须拒绝生成模板
        bad_analysis = {
            "paper_id": "R01",
            "pdf_sha256": audit["R01"]["pdf_sha256"],
            "text_sha256": audit["R01"]["text_sha256"],
            "coverage": "targeted_fulltext",
            "claims": [{
                "claim_id": "R01-C01",
                "claim_type": "author_claim",
                "claim": "Bad page test",
                "evidence": [{"pdf_page": 1, "printed_page": None, "quote": "narrow"}],
            }],
            "topic_relevance": [],
            "limitations": [],
        }
        pc.atomic_write_json(os.path.join(p["analysis_dir"], "R01.analysis.json"), bad_analysis)
        err_buf = io.StringIO()
        with redirect_stderr(err_buf), redirect_stdout(io.StringIO()):
            bad_code = litscout.main(["validate", task_dir, "--skeleton"])
        self.assertEqual(bad_code, 1)
        self.assertFalse(os.path.isfile(os.path.join(p["reviews_dir"], "R01.review.json")))

        # 2) 改为正确单页 + 跨页引文，预检应通过并生成 review.json + review_pack.md
        good_analysis = {
            "paper_id": "R01",
            "pdf_sha256": audit["R01"]["pdf_sha256"],
            "text_sha256": audit["R01"]["text_sha256"],
            "coverage": "targeted_fulltext",
            "claims": [
                {
                    "claim_id": "R01-C01",
                    "claim_type": "author_claim",
                    "claim": "Judicial discretion narrows over time due to statutory rules.",
                    "evidence": [{
                        "pdf_page": 2,
                        "printed_page": "2",
                        "quote": "judicial discretion narrows over time due to statutory rules",
                    }],
                },
                {
                    "claim_id": "R01-C02",
                    "claim_type": "author_claim",
                    "claim": "Empirical confirmation spans provinces.",
                    "evidence": [{
                        "pdf_page": 3,
                        "pdf_page_end": 4,
                        "printed_page": "3-4",
                        "quote": "this exact sentence continues onto page four with clear empirical confirmation",
                    }],
                },
            ],
            "topic_relevance": [{
                "relation_type": "support",
                "content": "Direct empirical support for chapter 2.",
                "based_on_claims": ["R01-C01", "R01-C02"],
            }],
            "limitations": [{
                "content": "Single study sample.",
                "based_on_claims": ["R01-C01"],
            }],
        }
        pc.atomic_write_json(os.path.join(p["analysis_dir"], "R01.analysis.json"), good_analysis)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["validate", task_dir, "--skeleton"]), 0)

        rev_path = os.path.join(p["reviews_dir"], "R01.review.json")
        pack_path = os.path.join(p["reviews_dir"], "R01.review_pack.md")
        self.assertTrue(os.path.isfile(rev_path))
        self.assertTrue(os.path.isfile(pack_path))
        with open(pack_path, encoding="utf-8") as h:
            pack_text = h.read()
        self.assertIn("同页上下文", pack_text)
        self.assertIn("pdf_page 3 | printed 3 → pdf_page 4 | printed 4", pack_text)

        # 填回隔离复核结果并验收
        rev = pc.load_json(rev_path)
        for item in rev["reviews"]:
            item["result"] = "supported"
            item["note"] = "Verified against context window."
        pc.atomic_write_json(rev_path, rev)

        # 增量 --skeleton：修改 C02 后，C01 应保留 supported，仅 C02 重置为 null
        edited = pc.load_json(os.path.join(p["analysis_dir"], "R01.analysis.json"))
        edited["claims"][1]["claim"] = "Empirical confirmation spans multiple provinces."
        pc.atomic_write_json(os.path.join(p["analysis_dir"], "R01.analysis.json"), edited)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["validate", task_dir, "--skeleton"]), 0)
        rev_inc = pc.load_json(rev_path)
        by_cid = {r["claim_id"]: r for r in rev_inc["reviews"]}
        self.assertEqual(by_cid["R01-C01"]["result"], "supported")
        self.assertIsNone(by_cid["R01-C02"]["result"])
        by_cid["R01-C02"]["result"] = "supported"
        by_cid["R01-C02"]["note"] = "Re-verified after edit."
        pc.atomic_write_json(rev_path, rev_inc)

        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["validate", task_dir]), 0)

        # 故意在 verified/ 放一份非首选版本 R02 的假卡，验证 build_matrix 与 build_deliverables 同步排除
        pc.atomic_write_json(os.path.join(p["verified_dir"], "R02.analysis.json"), {
            "paper_id": "R02",
            "pdf_sha256": "stale",
            "text_sha256": "stale",
            "coverage": "targeted_fulltext",
            "core_matrix_eligible": True,
            "claims": [],
            "verification": {"claims_total": 0, "claims_passed": 0, "claims_failed": 0, "review_mode": "isolated"},
        })

        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["build", task_dir]), 0)

        matrix_audit = pc.load_json(p["matrix_audit"])
        self.assertEqual(matrix_audit["included_count"], 1)
        self.assertEqual(matrix_audit["excluded_count"], 1)

        with open(os.path.join(p["deliverables"], "文献排序清单.md"), encoding="utf-8") as h:
            list_md = h.read()
        self.assertIn(
            "台账有效 2 篇（另排除/非首选版本 1 篇）：✅ 身份已核验 1 ｜ 📄 CAJ 备读 0 ｜ 🔗 有免费全文未下载 1 ｜ ⛔ 待获取/待核 0",
            list_md,
        )
        self.assertIn("深读证据卡 1 篇", list_md)
        self.assertNotIn("| R02 ", list_md)

        with open(os.path.join(p["deliverables"], "文献摘要.md"), encoding="utf-8") as h:
            sum_md = h.read()
        self.assertNotIn("待撰写", sum_md)

        # status 命令正常运行
        sbuf = io.StringIO()
        with redirect_stdout(sbuf):
            self.assertEqual(litscout.main(["status", task_dir]), 0)
        self.assertIn("关卡5 交付产物: 4/4", sbuf.getvalue())

        # 结构化综合观察逐条绑定 claim，并与其他交付件一起生成。
        pc.atomic_write_json(p["synthesis"], {"observations": [{
            "observation_type": "comparison", "content": "结构化综合观察内容",
            "based_on_claims": ["R01-C01"], "scope": "本次样本",
        }]})
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["build", task_dir]), 0)
        with open(p["matrix"], encoding="utf-8") as h:
            self.assertIn("[comparison] 结构化综合观察内容（依据：R01-C01", h.read())
        self.assertEqual(pc.load_json(p["matrix_audit"])["synthesis_mode"], "structured")
        pc.atomic_write_json(p["synthesis"], {"observations": []})
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["build", task_dir]), 0)
        with open(p["matrix"], encoding="utf-8") as h:
            cleared_matrix = h.read()
        self.assertNotIn("结构化综合观察内容", cleared_matrix)
        self.assertIn(build_matrix.SYNTH_PLACEHOLDER, cleared_matrix)
        self.assertEqual(pc.load_json(p["matrix_audit"])["synthesis_observations"], 0)

    def test_profile_sanitizes_secrets_and_legacy_folder_compat(self):
        """用户档案剥离敏感字段、驱动 init 默认目录 02_全文文献/，且自动兼容旧 02_全文PDF/。"""
        prof_path = os.path.join(self.root, "profile.json")
        old_env = os.environ.get("LITSCOUT_PROFILE")
        os.environ["LITSCOUT_PROFILE"] = prof_path
        try:
            pc.save_user_profile({
                "language_preference": "zh_only",
                "institution_name": "测试大学",
                "library_portal_url": "https://lib.example.edu",
                "password": "secret",
                "session_cookie": "abc",
                "api_token": "xyz",
            })
            saved = pc.load_json(prof_path)
            self.assertNotIn("password", saved)
            self.assertNotIn("session_cookie", saved)
            self.assertNotIn("api_token", saved)

            new_task = os.path.join(self.root, "new_task")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(litscout.main(["init", new_task, "--topic", "档案继承测试"]), 0)
            p_new = pc.task_paths(new_task)
            self.assertEqual(os.path.basename(p_new["docs"]), "02_全文文献")
            spec = pc.load_json(p_new["task_spec"])
            self.assertEqual(spec["language_preference"], "zh_only")
            self.assertEqual(spec["institution_name"], "测试大学")

            legacy_task = os.path.join(self.root, "legacy_task")
            os.makedirs(os.path.join(legacy_task, "02_全文PDF"), exist_ok=True)
            self.assertEqual(os.path.basename(pc.task_paths(legacy_task)["docs"]), "02_全文PDF")
        finally:
            if old_env is None:
                os.environ.pop("LITSCOUT_PROFILE", None)
            else:
                os.environ["LITSCOUT_PROFILE"] = old_env

    def test_multiformat_html_docx_bilingual_and_caj_isolation(self):
        """HTML + DOCX 可读版（含双语匹配）可进矩阵并明标非原版分页；CAJ 严格隔离为人工备读。"""
        task_dir = os.path.join(self.root, "multi_task")
        with redirect_stdout(io.StringIO()):
            litscout.main(["init", task_dir, "--topic", "多格式测试"])
        p = pc.task_paths(task_dir)

        raw_dir = os.path.join(self.root, "raw_multi")
        os.makedirs(raw_dir, exist_ok=True)
        html_path = os.path.join(raw_dir, "r01.html")
        with open(html_path, "w", encoding="utf-8") as h:
            h.write(
                "<html><head><title>Suspicious Offenses and Redemption in Tang Law</title></head>"
                "<body><h1>Suspicious Offenses and Redemption in Tang Law</h1>"
                "<p>Author: Li Ming</p>"
                "<p>唐律疑罪从赎制度在证据不足与罪疑惟轻之间构建了精细的赎铜缓冲机制。" + ("详论。" * 60) + "</p>"
                "</body></html>"
            )

        docx_path = os.path.join(raw_dir, "r02.docx")
        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body>"
            "<w:p><w:r><w:t>清代秋审疑罪与留养改判研究</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>作者：王五</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>秋审矜疑案件在实务中往往转化为缓决或减等发落，与唐律赎铜异曲同工。" + ("史料分析。" * 50) + "</w:t></w:r></w:p>"
            "</w:body></w:document>"
        )
        with zipfile.ZipFile(docx_path, "w") as zf:
            zf.writestr("word/document.xml", doc_xml)

        caj_path = os.path.join(raw_dir, "r03.caj")
        with open(caj_path, "wb") as h:
            h.write(b"CAJ" + b"\x00" * 12000)

        pc.atomic_write_json(p["papers"], {
            "topic": "多格式测试",
            "papers": [
                {
                    "paper_id": "R01",
                    "title": "唐律疑罪从赎制度考论",
                    "alt_title": "Suspicious Offenses and Redemption in Tang Law",
                    "authors": ["李明"],
                    "alt_authors": ["Li Ming"],
                    "year": 2024,
                    "venue": "法制史研究",
                    "document_type": "article",
                    "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"],
                    "relevance_stars": 5,
                    "authority_level": "A",
                },
                {
                    "paper_id": "R02",
                    "title": "清代秋审疑罪与留养改判研究",
                    "authors": ["王五"],
                    "year": 2023,
                    "venue": "法学期刊",
                    "document_type": "article",
                    "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"],
                    "relevance_stars": 4,
                    "authority_level": "B",
                },
                {
                    "paper_id": "R03",
                    "title": "早期知网仅CAJ格式论文",
                    "authors": ["赵六"],
                    "year": 2001,
                    "venue": "古籍研究",
                    "document_type": "article",
                    "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"],
                    "relevance_stars": 4,
                    "authority_level": "B",
                },
            ],
        })

        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main([
                "register", task_dir,
                "--file", "R01=" + html_path,
                "--file", "R02=" + docx_path,
                "--file", "R03=" + caj_path,
            ]), 0)
            self.assertEqual(litscout.main(["audit", task_dir]), 0)

        audits = pc.audit_map(pc.load_json(p["pdf_audit"]))
        self.assertEqual(audits["R01"]["identity_status"], "verified")
        self.assertEqual(audits["R01"]["pagination_type"], "virtual_section")
        self.assertEqual(audits["R02"]["identity_status"], "verified")
        self.assertEqual(audits["R03"]["identity_status"], "manual_only_format")
        with open(os.path.join(p["text_dir"], "skim_R01.txt"), encoding="utf-8") as h:
            skim_html = h.read()
        self.assertIn("摘要/前段（HTML 非原版分页-段1）", skim_html)
        self.assertIn("标题索引（共", skim_html)
        self.assertIn("段号: 标题", skim_html)
        self.assertNotIn("pdf_page: 标题", skim_html)
        with redirect_stdout(io.StringIO()) as locate_buffer:
            self.assertEqual(reading_pack.locate(p["text_dir"], "R01", "唐律疑罪从赎制度"), 0)
        self.assertIn("HTML 非原版分页-段1", locate_buffer.getvalue())

        # CAJ 文件必须被 init-card 拒绝
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            self.assertNotEqual(litscout.main(["init-card", task_dir, "R03"]), 0)

        # R01 用 init-card 自动预填哈希并完成受验入矩阵
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["init-card", task_dir, "R01", "--claims", "1"]), 0)
        card = pc.load_json(os.path.join(p["analysis_dir"], "R01.analysis.json"))
        card["claims"][0]["claim"] = "唐律疑罪从赎在证据不足与罪疑惟轻间构建了赎铜缓冲机制。"
        card["claims"][0]["evidence"] = [{
            "pdf_page": 1,
            "printed_page": None,
            "quote": "在证据不足与罪疑惟轻之间构建了精细的赎铜缓冲机制",
        }]
        card["topic_relevance"][0]["content"] = "直接支撑核心论点。"
        card["limitations"][0]["content"] = "来源于网页全文版。"
        pc.atomic_write_json(os.path.join(p["analysis_dir"], "R01.analysis.json"), card)

        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["validate", task_dir, "--paper", "R01", "--skeleton"]), 0)
        rev_path = os.path.join(p["reviews_dir"], "R01.review.json")
        rev = pc.load_json(rev_path)
        rev["reviews"][0]["result"] = "supported"
        pc.atomic_write_json(rev_path, rev)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["validate", task_dir, "--paper", "R01"]), 0)
            self.assertEqual(litscout.main(["build", task_dir]), 0)

        with open(p["matrix"], encoding="utf-8") as h:
            matrix_md = h.read()
        self.assertIn("HTML 非原版分页-段1", matrix_md)
        self.assertNotIn("| R03 ", matrix_md)

        with open(os.path.join(p["deliverables"], "文献排序清单.md"), encoding="utf-8") as h:
            list_md = h.read()
        self.assertIn("CAJ 备读", list_md)
        self.assertIn("[HTML可读版]", list_md)
        self.assertIn("[CAJ备读]", list_md)

    def test_vertical_folding_search_merge_small_html_and_referer_guard(self):
        """竖排单字换行折叠、同页重叠窗口合并、小体积 HTML 报错优先于体积、跨站 Referer 过滤与失败状态分流。"""
        # 1) 小体积 HTML 拦截页应提示 HTML 而非“文件过小”
        tiny_html = os.path.join(self.root, "block.pdf")
        with open(tiny_html, "wb") as h:
            h.write(b"<html><body>403 Forbidden</body></html>")
        with self.assertRaises(pc.PermanentPdfError) as ctx:
            pc.basic_pdf_check(tiny_html)
        self.assertIn("HTML", str(ctx.exception))

        # 2) 竖排单字换行折叠与同页多次命中合并为单窗口
        vertical_chars = list("律令が定めた贖銅の制は特定の人身に對する恩典として科する換刑であつた。疑罪は贖をもつて論ず。")
        vertical_text = "\n".join(vertical_chars)
        folded = pc.format_readable_text(vertical_text)
        self.assertLess(len(folded.splitlines()), 5)
        self.assertIn("贖銅の制", folded)

        text_dir = os.path.join(self.root, "vtext")
        pages = [{"pdf_page": 1, "printed_page": None, "text": vertical_text}]
        pc.atomic_write_json(os.path.join(text_dir, "R16.pages.json"), {
            "paper_id": "R16",
            "pdf_sha256": "h1",
            "text_sha256": pc.pages_text_sha256(pages),
            "pages": pages,
        })
        sbuf = io.StringIO()
        with redirect_stdout(sbuf):
            self.assertEqual(reading_pack.search_pages(text_dir, "R16", "贖|疑罪", window=200), 0)
        hit_lines = [ln for ln in sbuf.getvalue().splitlines() if ln.startswith("[pdf_page 1]")]
        self.assertEqual(len(hit_lines), 1)

        # 3) items_from_papers 仅同域才带 Referer，跨域不带 Referer
        items = fetch_pdfs.items_from_papers({"papers": [
            {
                "paper_id": "R01",
                "title": "Cross Host",
                "authors": ["Johnson"],
                "year": 2007,
                "venue": "KU",
                "document_type": "article",
                "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"],
                "official_url": "http://hdl.handle.net/1808/5210",
                "oa_url": "https://kuscholarworks.ku.edu/bitstream/1808/5210/1/tang.pdf",
            },
            {
                "paper_id": "R02",
                "title": "Same Host",
                "authors": ["Johnson"],
                "year": 2008,
                "venue": "KU",
                "document_type": "article",
                "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"],
                "official_url": "https://kuscholarworks.ku.edu/handle/1808/5211",
                "oa_url": "https://kuscholarworks.ku.edu/bitstream/1808/5211/1/tang2.pdf",
            },
        ]})
        by_id = {it["paper_id"]: it for it in items}
        self.assertEqual(by_id["R01"].get("referer", ""), "")
        self.assertIn("kuscholarworks.ku.edu", by_id["R02"]["referer"])

    def test_register_no_clobber_and_explicit_replace(self):
        """同名不同内容默认分配新路径；只有显式 replace 才允许替换。"""
        paper = {"paper_id": "R01", "title": "Title", "authors": ["Alice"],
                 "year": 2024, "venue": "Journal", "document_type": "article",
                 "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"]}
        source = os.path.join(self.root, "source.html")
        with open(source, "w", encoding="utf-8") as h:
            h.write("<html><title>Title</title><body><p>Alice Title " + "正文" * 100 + "</p></body></html>")
        target = os.path.join(self.root, pc.canonical_doc_name(paper, ".html"))
        with open(target, "w", encoding="utf-8") as h:
            h.write("ORIGINAL-USER-FILE")

        entry = register_pdf.register_one(paper, source, self.root)
        self.assertEqual(entry["status"], "basic_valid")
        self.assertNotEqual(os.path.abspath(target), entry["path"])
        with open(target, encoding="utf-8") as h:
            self.assertEqual(h.read(), "ORIGINAL-USER-FILE")

        replaced = register_pdf.register_one(paper, source, self.root, replace=True)
        self.assertEqual(replaced["status"], "basic_valid")
        self.assertEqual(os.path.abspath(target), replaced["path"])
        with open(target, encoding="utf-8") as h:
            self.assertNotEqual(h.read(), "ORIGINAL-USER-FILE")

        # 下载路径分配也必须避开磁盘上未登记的同名文件。
        existing = os.path.join(self.root, "existing.pdf")
        with open(existing, "wb") as h:
            h.write(b"keep")
        allocated = fetch_pdfs.unique_path(self.root, "existing.pdf", "R02", set())
        self.assertNotEqual(existing, allocated)

    def test_build_rejects_changed_file_and_stale_source_card(self):
        """当前全文哈希和源 analysis 哈希任一变化，旧 verified 卡均不得进入矩阵。"""
        task_dir = os.path.join(self.root, "freshness")
        p = pc.task_paths(task_dir)
        for directory in (p["analysis_dir"], p["verified_dir"], p["text_dir"], p["pdfs"]):
            os.makedirs(directory, exist_ok=True)
        pdf_path = os.path.join(p["pdfs"], "R01.pdf")
        with open(pdf_path, "wb") as h:
            h.write(b"file-version-one")
        text_doc = {"paper_id": "R01", "pdf_sha256": pc.file_sha256(pdf_path),
                    "pages": [{"pdf_page": 1, "printed_page": None, "text": "abcdefgh"}]}
        text_doc["text_sha256"] = pc.pages_text_sha256(text_doc["pages"])
        text_path = os.path.join(p["text_dir"], "R01.pages.json")
        pc.atomic_write_json(text_path, text_doc)
        raw = {"paper_id": "R01", "pdf_sha256": text_doc["pdf_sha256"],
               "text_sha256": text_doc["text_sha256"], "coverage": "targeted_fulltext",
               "claims": [{"claim_id": "R01-C01", "claim_type": "author_claim", "claim": "测试结论",
                           "evidence": [{"pdf_page": 1, "printed_page": None, "quote": "abcdefgh"}]}],
               "topic_relevance": [], "limitations": []}
        review = {"paper_id": "R01", "review_mode": "isolated", "reviews": [{
            "claim_id": "R01-C01", "claim_sha256": pc.claim_sha256(raw["claims"][0]), "result": "supported"}]}
        verified, errors, _, precheck = validate_evidence.run_validation(raw, text_doc, review)
        self.assertFalse(errors)
        self.assertFalse(precheck)
        raw_path = os.path.join(p["analysis_dir"], "R01.analysis.json")
        pc.atomic_write_json(raw_path, raw)
        pc.atomic_write_json(os.path.join(p["verified_dir"], "R01.analysis.json"), verified)
        papers_data = {"papers": [{"paper_id": "R01", "title": "Title", "authors": ["Alice"],
                                   "year": 2024, "venue": "J", "document_type": "article",
                                   "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/metadata"]}]}
        audit_data = {"results": [{"paper_id": "R01", "pdf_path": pdf_path,
                                   "pdf_sha256": text_doc["pdf_sha256"], "text_sha256": text_doc["text_sha256"],
                                   "text_path": text_path, "identity_status": "verified",
                                   "file_status": "valid", "extraction_quality": "good"}]}

        _, included, excluded = build_matrix.build(papers_data, p["verified_dir"], audit_data)
        self.assertEqual(len(included), 1)
        with open(pdf_path, "wb") as h:
            h.write(b"file-version-two")
        _, included, excluded = build_matrix.build(papers_data, p["verified_dir"], audit_data)
        self.assertEqual(len(included), 0)
        self.assertIn("SHA-256", excluded[0]["reasons"][-1])

        with open(pdf_path, "wb") as h:
            h.write(b"file-version-one")
        raw["claims"][0]["claim"] = "源卡已编辑"
        pc.atomic_write_json(raw_path, raw)
        _, included, excluded = build_matrix.build(papers_data, p["verified_dir"], audit_data)
        self.assertEqual(len(included), 0)
        self.assertTrue(any("源证据卡已变化" in reason for reason in excluded[0]["reasons"]))


    def test_doi_mismatch_blocks_and_invalid_stars_are_reported(self):
        """DOI 核心题录冲突返回 1；非法星级不得使 CLI 崩溃。"""
        task_dir = os.path.join(self.root, "metadata_gate")
        litscout.main(["init", task_dir, "--topic", "元数据测试"])
        p = pc.task_paths(task_dir)
        paper = {"paper_id": "R01", "title": "Expected Title", "authors": ["Alice Smith"],
                 "year": 2024, "venue": "Journal", "document_type": "article",
                 "doi": "10.0000/test", "metadata_status": "metadata_verified",
                 "verification_sources": ["https://example.org/metadata"]}
        pc.atomic_write_json(p["papers"], {"papers": [paper]})
        wrong = {"title": ["Completely Different"], "issued": {"date-parts": [[1999]]},
                 "author": [{"given": "Bob", "family": "Jones"}]}
        with patch.object(litscout, "_fetch_crossref_doi", return_value=("https://example.org/doi", wrong)):
            self.assertEqual(litscout.cmd_check_meta(argparse.Namespace(task_dir=task_dir, verify_doi=True)), 1)
        right = {"title": ["Expected Title"], "published-online": {"date-parts": [[2024]]},
                 "author": [{"given": "Alice", "family": "Smith"}]}
        with patch.object(litscout, "_fetch_crossref_doi", return_value=("https://example.org/doi", right)):
            self.assertEqual(litscout.cmd_check_meta(argparse.Namespace(task_dir=task_dir, verify_doi=True)), 0)

        paper["doi"] = None
        paper["relevance_stars"] = "five"
        pc.atomic_write_json(p["papers"], {"papers": [paper]})
        self.assertEqual(litscout.cmd_check_meta(argparse.Namespace(task_dir=task_dir, verify_doi=False)), 1)
        paper["relevance_stars"] = 5
        paper["verification_sources"] = []
        pc.atomic_write_json(p["papers"], {"papers": [paper]})
        self.assertEqual(litscout.cmd_check_meta(argparse.Namespace(task_dir=task_dir, verify_doi=False)), 1)

    def test_printed_page_labels_are_checked(self):
        """印刷页码须与页标签一致；跨页范围接受常见连字符字形。"""
        text_doc = {"paper_id": "R01", "pdf_sha256": "h1", "pages": [
            {"pdf_page": 1, "printed_page": "ix", "text": "front matter"},
            {"pdf_page": 2, "printed_page": "10", "text": "abcdefgh"},
            {"pdf_page": 3, "printed_page": "11", "text": "ijklmnop"},
        ]}
        text_doc["text_sha256"] = pc.pages_text_sha256(text_doc["pages"])
        raw = {"paper_id": "R01", "pdf_sha256": "h1", "text_sha256": text_doc["text_sha256"],
               "coverage": "targeted_fulltext", "topic_relevance": [], "limitations": [],
               "claims": [{"claim_id": "R01-C01", "claim_type": "author_claim", "claim": "测试结论",
                           "evidence": [{"pdf_page": 2, "printed_page": "999", "quote": "abcdefgh"}]}]}
        claim = raw["claims"][0]
        review = {"paper_id": "R01", "review_mode": "isolated", "reviews": [
            {"claim_id": "R01-C01", "claim_sha256": pc.claim_sha256(claim), "result": "supported"}]}
        output, _, _, precheck = validate_evidence.run_validation(raw, text_doc, review)
        self.assertEqual(output["claims"][0]["verification_status"], "failed")
        self.assertTrue(precheck)

        claim["evidence"] = [{"pdf_page": 2, "pdf_page_end": 3, "printed_page": "10–11",
                              "quote": "abcdefghijklmnop"}]
        review["reviews"][0]["claim_sha256"] = pc.claim_sha256(claim)
        output, _, _, precheck = validate_evidence.run_validation(raw, text_doc, review)
        self.assertFalse(precheck)
        self.assertEqual(output["claims"][0]["verification_status"], "passed")


    def test_stale_manual_summary_is_archived_not_delivered(self):
        """身份失效后旧人工段不得残留交付件，且原文须在工作底稿归档。"""
        out_dir = os.path.join(self.root, "summary_task", "01_交付成果")
        os.makedirs(out_dir)
        summary_path = os.path.join(out_dir, "文献摘要.md")
        stale = "未经复核的旧事实与错误页码 PDF p.999"
        with open(summary_path, "w", encoding="utf-8") as h:
            h.write("# 文献摘要\n\n### R01 ｜ ★★★★★ ｜ Old\n- 客观转述：" + stale + "\n")
        papers = {"R01": {"paper_id": "R01", "title": "New Title", "authors": ["Alice"],
                          "year": 2024, "venue": "J", "document_type": "article",
                          "metadata_status": "metadata_verified",
                          "verification_sources": ["https://example.org/metadata"]}}
        audits = {"R01": {"paper_id": "R01", "identity_status": "review", "file_status": "valid"}}
        build_deliverables.build_summary(papers, audits, {}, out_dir)
        with open(summary_path, encoding="utf-8") as h:
            self.assertNotIn(stale, h.read())
        archive_dir = os.path.join(self.root, "summary_task", "03_工作底稿", "manual_summaries", "archive")
        archives = [os.path.join(archive_dir, name) for name in os.listdir(archive_dir)]
        self.assertEqual(len(archives), 1)
        with open(archives[0], encoding="utf-8") as h:
            self.assertIn(stale, h.read())

    def test_every_legacy_synthesis_sentence_requires_a_claim(self):
        """旧自由文本中任一句无 claim 都拒绝；结构化观察同样逐条校验。"""
        included = [{"paper": {"paper_id": "R01"}, "claims": [{"claim_id": "R01-C01"}]}]
        content = "## 综合观察（推断）\n\n参见R01-C01可支持甲命题。乙命题没有独立引文。\n"
        with self.assertRaises(ValueError):
            build_matrix.validate_synthesis(content, included, {"R01": {}})
        data = {"observations": [{"content": "结构化命题", "based_on_claims": ["R01-C01"],
                                  "observation_type": "comparison"}]}
        self.assertEqual(len(build_matrix.validate_synthesis_data(data, included)), 1)
        data["observations"][0]["based_on_claims"] = []
        with self.assertRaises(ValueError):
            build_matrix.validate_synthesis_data(data, included)


    def test_fetch_cli_returns_nonzero_for_failed_items(self):
        """下载报告存在失败项时，统一 CLI 不得返回成功。"""
        items_path = os.path.join(self.root, "items.json")
        pc.atomic_write_json(items_path, [])
        args = argparse.Namespace(task_dir=os.path.join(self.root, "fetch_task"), items=items_path,
                                  overwrite=False, workers=1)
        with patch.object(litscout, "run_fetch", return_value=[{"paper_id": "R01", "status": "failed"}]):
            self.assertEqual(litscout.cmd_fetch(args), 1)
        with patch.object(litscout, "run_fetch", return_value=[{"paper_id": "R01", "status": "basic_valid"}]):
            self.assertEqual(litscout.cmd_fetch(args), 0)

    def test_init_auth_confirmed_and_profile_fallback(self):
        """init --auth-confirmed 可直接创建/更新授权标记；profile 在沙箱无 $HOME 权限时回退工作区。"""
        task_dir = os.path.join(self.root, "auth_task")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["init", task_dir, "--topic", "授权测试"]), 0)
        p = pc.task_paths(task_dir)
        self.assertFalse(pc.load_json(p["task_spec"])["auth_confirmed"])

        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["init", task_dir, "--auth-confirmed"]), 0)
        self.assertTrue(pc.load_json(p["task_spec"])["auth_confirmed"])

        ws_dir = os.path.join(self.root, "sandbox_ws")
        os.makedirs(ws_dir, exist_ok=True)
        old_cwd = os.getcwd()
        old_env = os.environ.pop("LITSCOUT_PROFILE", None)
        try:
            os.chdir(ws_dir)
            real_write = pc.atomic_write_json

            def flaky_write(path, data):
                if ".literature-scout" in path and os.path.abspath(path) != pc._workspace_profile_path():
                    raise PermissionError("sandbox blocked home")
                return real_write(path, data)

            with patch.object(pc, "atomic_write_json", side_effect=flaky_write):
                saved = pc.save_user_profile({"language_preference": "balanced", "password": "secret"})
            self.assertEqual(saved, pc._workspace_profile_path())
            self.assertEqual(pc.default_profile_path(), pc._workspace_profile_path())
            loaded, exists, loaded_path = pc.load_user_profile()
            self.assertTrue(exists)
            self.assertEqual(loaded_path, pc._workspace_profile_path())
            self.assertEqual(loaded["language_preference"], "balanced")
            self.assertNotIn("password", loaded)
        finally:
            os.chdir(old_cwd)
            if old_env is not None:
                os.environ["LITSCOUT_PROFILE"] = old_env


class TestLiteratureScoutV4(unittest.TestCase):
    """v4.0 零转抄导入、魔数内容扫漏、FTS5 索引、Quote-First 自动锚定与对抗性防幻觉测试。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_import_bib_multiformat_dedup_enrich_and_authority(self):
        """P0: RIS + CNKI/RefWorks + BibTeX 零转抄导入、去重补全、SHA-256 溯源与核心刊字典。"""
        task_dir = os.path.join(self.root, "imp_task")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["init", task_dir, "--topic", "唐律疏议疑罪从赎"]), 0)

        ris_path = os.path.join(self.root, "wanfang.ris")
        with open(ris_path, "w", encoding="utf-8") as h:
            h.write(
                "TY  - JOUR\n"
                "TI  - 中国古代社会疑罪处理初探\n"
                "AU  - 金钟\n"
                "PY  - 2015\n"
                "JO  - 江苏社会科学\n"
                "SP  - 155\n"
                "EP  - 163\n"
                "DO  - 10.3969/j.issn.1003-8671.2015.06.022\n"
                "AB  - 封建社会的主干为罪疑从有惟轻。\n"
                "ER  -\n"
            )
        cnki_path = os.path.join(self.root, "cnki.txt")
        with open(cnki_path, "w", encoding="utf-8") as h:
            h.write(
                "RT Journal Article\n"
                "T1 中国古代社会疑罪处理初探\n"
                "A1 金钟\n"
                "YR 2015\n"
                "JF 江苏社会科学\n"
                "LK https://example.org/cnki/r01\n\n"
                "RT Dissertation\n"
                "T1 唐代刑法原则考论\n"
                "A1 冯红\n"
                "YR 2010\n"
                "PB 河北大学\n"
                "AB 以唐律疏议为中心讨论刑法原则。\n"
            )
        bib_path = os.path.join(self.root, "extra.bib")
        with open(bib_path, "w", encoding="utf-8") as h:
            h.write(
                "@article{zhang2025,\n"
                "  title={中古时期的财产刑},\n"
                "  author={张春海},\n"
                "  year={2025},\n"
                "  journal={北京大学学报（哲学社会科学版）},\n"
                "  pages={100--115}\n"
                "}\n"
            )

        with redirect_stdout(io.StringIO()):
            code = litscout.main(["import-bib", task_dir, ris_path, cnki_path, bib_path])
        self.assertEqual(code, 0)

        p = pc.task_paths(task_dir)
        _, papers = pc.paper_map(pc.load_json(p["papers"]))
        self.assertEqual(len(papers), 3)
        r01 = papers["R01"]
        self.assertEqual(r01["metadata_status"], "metadata_verified")
        self.assertEqual(r01["pages"], "155-163")
        self.assertEqual(r01["official_url"], "https://example.org/cnki/r01")
        self.assertEqual(r01["authority_level"], "A")
        self.assertTrue(any(s.startswith("import:wanfang.ris#sha256:") for s in r01["verification_sources"]))
        self.assertEqual(papers["R03"]["authority_level"], "A+")
        self.assertEqual(litscout.main(["check-meta", task_dir]), 0)

    @unittest.skipUnless(_HAS_PDF_BACKEND, "requires pypdf or pymupdf")
    def test_magic_bytes_extensionless_and_content_match_adversarial(self):
        """P0 对抗测试: 无后缀真 PDF 自动识别登记；伪装 HTML 拒收；通用名按首页内容匹配且防同名不同作者。"""
        task_dir = os.path.join(self.root, "magic_task")
        dl_dir = os.path.join(self.root, "downloads")
        os.makedirs(dl_dir)
        with redirect_stdout(io.StringIO()):
            litscout.main(["init", task_dir, "--topic", "魔数测试"])
        p = pc.task_paths(task_dir)
        pc.atomic_write_json(p["papers"], {
            "topic": "魔数测试",
            "papers": [{
                "paper_id": "R01",
                "title": "Tang Code Doubtful Crimes and Redemption",
                "authors": ["Alice Chen"],
                "year": 2024,
                "venue": "Journal of Legal History",
                "document_type": "article",
                "metadata_status": "metadata_verified",
                "verification_sources": ["https://example.org/r01"],
            }],
        })
        # 1) 无后缀伪装 HTML 必须被拒收
        fake_noext = os.path.join(dl_dir, "fake_login")
        with open(fake_noext, "wb") as h:
            h.write(b"<!doctype html><html><body>Please Login</body></html>" + b" " * 15000)
        self.assertEqual(pc.sniff_file_format(fake_noext), "html")

        # 2) 无后缀同标题不同作者 PDF（对抗样本）绝不能被内容扫漏自动归入 R01
        wrong_author = os.path.join(dl_dir, "pdf")
        make_minimal_pdf(wrong_author, [
            "Tang Code Doubtful Crimes and Redemption\nAuthor: Bob Wang\nPage 1 body.",
            "Page 2 body text.",
        ])
        self.assertEqual(pc.sniff_file_format(wrong_author), "pdf")
        with redirect_stdout(io.StringIO()):
            litscout.main(["register", task_dir, "--scan-dir", dl_dir, "--content-match", "--auto-register"])
        self.assertFalse(os.path.isfile(p["download_report"]))

        # 3) 放入真实作者的无后缀 PDF `pdf (1)` → 自动内容扫漏归位并补齐 .pdf 扩展名
        right_pdf = os.path.join(dl_dir, "pdf (1)")
        make_minimal_pdf(right_pdf, [
            "Tang Code Doubtful Crimes and Redemption\nAuthor: Alice Chen\nPage 1 body.",
            "Page 2 detailed discussion on redemption.",
        ])
        with redirect_stdout(io.StringIO()):
            code = litscout.main(["register", task_dir, "--scan-dir", dl_dir, "--content-match", "--auto-register"])
        self.assertEqual(code, 0)
        dl_rep = pc.load_json(p["download_report"])
        self.assertEqual(dl_rep[0]["status"], "basic_valid")
        self.assertTrue(dl_rep[0]["path"].endswith(".pdf"))

    @unittest.skipUnless(_HAS_PDF_BACKEND, "requires pypdf or pymupdf")
    def test_parallel_audit_fts5_dossier_commit_card_and_local_snowball(self):
        """P1+P2 全链路: 并行审计 → FTS5 查证 → Dossier 预召回 → Quote-First 自动锚定(含错字拦截) → 本地共被引挖掘 → stats。"""
        task_dir = os.path.join(self.root, "v4_e2e")
        with redirect_stdout(io.StringIO()):
            litscout.main(["init", task_dir, "--topic", "Tang Doubtful Crimes"])
        p = pc.task_paths(task_dir)
        spec = pc.load_json(p["task_spec"])
        spec["research_questions"] = ["How did Tang Code handle doubtful crimes through redemption?"]
        pc.atomic_write_json(p["task_spec"], spec)

        pdf1 = make_minimal_pdf(os.path.join(self.root, "a.pdf"), [
            "Tang Code Redemption Rules\nAuthor: Alice Chen\nAbstract: Doubtful crimes were resolved by copper redemption.",
            "Section 1 Analysis\nUnder Tang Code Article 25 doubtful crimes allow statutory copper redemption for fairness.",
            "References\nSee classic study and Tang Code commentary for historical comparison.",
        ])
        pdf2 = make_minimal_pdf(os.path.join(self.root, "b.pdf"), [
            "Judicial Proof in Tang Dynasty\nAuthor: David Lin\nAbstract: Proof standards interacted with redemption.",
            "Section 2 Findings\nLocal magistrates applied copper redemption when evidentiary chains remained incomplete.",
            "Conclusion\nRedemption mitigated wrongful executions in medieval Chinese criminal justice.",
        ])
        pc.atomic_write_json(p["papers"], {
            "topic": "Tang Doubtful Crimes",
            "papers": [
                {
                    "paper_id": "R01", "title": "Tang Code Redemption Rules", "authors": ["Alice Chen"],
                    "year": 2024, "venue": "Law Review", "document_type": "article",
                    "relevance_stars": 5, "authority_level": "A",
                    "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/1"],
                },
                {
                    "paper_id": "R02", "title": "Judicial Proof in Tang Dynasty", "authors": ["David Lin"],
                    "year": 2023, "venue": "History Review", "document_type": "article",
                    "relevance_stars": 4, "authority_level": "A",
                    "metadata_status": "metadata_verified", "verification_sources": ["https://example.org/2"],
                },
            ],
        })
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["register", task_dir, "--file", "R01=" + pdf1, "--file", "R02=" + pdf2]), 0)
            self.assertEqual(litscout.main(["audit", task_dir, "--workers", "2"]), 0)

        # 验证 FTS5 单源索引落盘与跨篇毫秒级检索
        self.assertTrue(os.path.isfile(p["corpus_db"]))
        qbuf = io.StringIO()
        with redirect_stdout(qbuf):
            self.assertEqual(litscout.main(["query", task_dir, "copper redemption"]), 0)
        self.assertIn("R01", qbuf.getvalue())
        self.assertIn("R02", qbuf.getvalue())

        # 验证 Dossier 编译
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["dossier", task_dir]), 0)
        self.assertTrue(os.path.isfile(os.path.join(p["dossiers_dir"], "dossier_R01.md")))

        # 对抗测试：篡改 1 词的 quote 必须被 commit-card 硬拦截并返回最接近片段提示
        bad_payload = os.path.join(self.root, "bad_card.json")
        pc.atomic_write_json(bad_payload, {
            "paper_id": "R01",
            "claims": [{
                "claim_type": "author_claim",
                "claim": "Tang Code allowed silver redemption.",
                "quotes": ["Under Tang Code Article 25 doubtful crimes allow statutory silver redemption"],
            }],
        })
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            self.assertEqual(litscout.main(["commit-card", task_dir, "--input", bad_payload]), 1)
        self.assertIn("最接近原文", err_buf.getvalue())

        # 正常 Quote-First 自动锚定（不传 pdf_page/printed_page/SHA-256）→ 自动落卡 + 生成隔离复核包
        good_payload = os.path.join(self.root, "good_card.json")
        pc.atomic_write_json(good_payload, {
            "paper_id": "R01",
            "claims": [{
                "claim_type": "author_claim",
                "claim": "Tang Code Article 25 permitted statutory copper redemption for doubtful crimes.",
                "quotes": ["Under Tang Code Article 25 doubtful crimes allow statutory copper redemption for fairness"],
            }],
            "topic_relevance": [{"relation_type": "support", "content": "Core statutory rule."}],
            "limitations": [{"content": "Focused on statutory text."}],
        })
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["commit-card", task_dir, "--input", good_payload]), 0)
        saved_card = pc.load_json(os.path.join(p["analysis_dir"], "R01.analysis.json"))
        self.assertEqual(saved_card["claims"][0]["evidence"][0]["pdf_page"], 2)
        self.assertEqual(saved_card["claims"][0]["evidence"][0]["printed_page"], "2")
        self.assertTrue(os.path.isfile(os.path.join(p["reviews_dir"], "R01.review_pack.md")))

        # 填回隔离复核 → validate → build
        rev_path = os.path.join(p["reviews_dir"], "R01.review.json")
        rev = pc.load_json(rev_path)
        rev["reviews"][0]["result"] = "supported"
        pc.atomic_write_json(rev_path, rev)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["validate", task_dir]), 0)
            self.assertEqual(litscout.main(["build", task_dir]), 0)
            self.assertEqual(litscout.main(["stats", task_dir]), 0)

        # 本地中文共被引挖掘测试（向 pages.json 注入共享引用书名）
        for pid in ("R01", "R02"):
            pp = os.path.join(p["text_dir"], "%s.pages.json" % pid)
            doc = pc.load_json(pp)
            doc["pages"][-1]["text"] += "\n参考文献：刘俊文《唐律疏议笺解》，戴建国《唐宋变革时期的法律与社会》。"
            doc["text_sha256"] = pc.pages_text_sha256(doc["pages"])
            pc.atomic_write_json(pp, doc)
        sbuf = io.StringIO()
        with redirect_stdout(sbuf):
            self.assertEqual(litscout.main(["snowball", task_dir, "--mode", "local", "--min-freq", "2"]), 0)
        self.assertIn("唐律疏议笺解", sbuf.getvalue())
        self.assertIn("唐宋变革时期的法律与社会", sbuf.getvalue())

    def test_composite_priority_scoring_and_preview_tiers(self):
        """综合评分(相关性×权威性几何加权)、R<=1 离题硬门禁、三档 preview 与不足20篇缺口说明。"""
        top_journal = {"paper_id": "R01", "relevance_score": 4, "authority_level": "A+", "year": 2025}
        pop_mag = {"paper_id": "R02", "relevance_score": 5, "authority_level": "B-", "year": 2023}
        phd_thesis = {"paper_id": "R03", "relevance_score": 4, "authority_level": "C", "year": 2010}
        off_topic_top = {"paper_id": "R04", "relevance_score": 1, "authority_level": "A+", "year": 2025}

        s_top, st_top = pc.compute_priority(top_journal)
        s_pop, st_pop = pc.compute_priority(pop_mag)
        s_phd, st_phd = pc.compute_priority(phd_thesis)
        s_off, st_off = pc.compute_priority(off_topic_top)

        self.assertGreater(s_top, s_pop)
        self.assertEqual(st_top, 5)
        self.assertEqual(st_pop, 3)
        self.assertEqual(st_phd, 4)
        self.assertEqual((s_off, st_off), (0.0, 1))
        self.assertEqual(pc.priority_tier(top_journal), "core_deep")
        self.assertEqual(pc.priority_tier(pop_mag), "direct_supplement")
        self.assertEqual(pc.priority_tier(off_topic_top), "off_topic")

        ordered = [p["paper_id"] for p in sorted([pop_mag, off_topic_top, phd_thesis, top_journal],
                                                 key=pc.paper_sort_key)]
        self.assertEqual(ordered, ["R01", "R03", "R02", "R04"])

        # 验证 init 预置 search_plan 与 preview 三档视图及 <20 篇缺口说明
        task_dir = os.path.join(self.root, "preview_task")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(litscout.main(["init", task_dir, "--topic", "冷门法制史测试"]), 0)
        p = pc.task_paths(task_dir)
        spec = pc.load_json(p["task_spec"])
        self.assertEqual(spec["target_range"], "20-25")
        self.assertIn("search_plan", spec)
        spec["search_plan"]["shortfall_note"] = "经四轴检索仅存 3 篇强相关文献，不凑离题文献。"
        pc.atomic_write_json(p["task_spec"], spec)

        pc.atomic_write_json(p["papers"], {
            "topic": "冷门法制史测试",
            "papers": [
                dict(top_journal, title="中古财产刑", authors=["张春海"], venue="北京大学学报",
                     document_type="article", metadata_status="metadata_verified", verification_sources=["src"]),
                dict(pop_mag, title="疑罪从赎考察", authors=["李雪林"], venue="法制博览",
                     document_type="article", metadata_status="metadata_verified", verification_sources=["src"]),
                dict(off_topic_top, title="无关顶刊", authors=["某甲"], venue="中国法学",
                     document_type="article", metadata_status="metadata_verified", verification_sources=["src"]),
            ],
        })
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(litscout.main(["preview", task_dir]), 0)
        out = buf.getvalue()
        self.assertIn("第一档｜推荐优先下载精读", out)
        self.assertIn("第二档｜直接切题补充", out)
        self.assertIn("已自动排除离题候选（R<=1）：R04", out)
        self.assertIn("经四轴检索仅存 3 篇强相关文献", out)


if __name__ == "__main__":
    unittest.main()
