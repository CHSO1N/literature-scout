# Literature Scout

> 选题驱动的学术文献检索 · 题录核验 · 全文下载 · 分层精读 · 页码证据矩阵。
> 一条"五关卡"低幻觉管线：每一关独立验收，后一步不能补救前一步。

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Version](https://img.shields.io/badge/version-2.2.0-blue)
![Python](https://img.shields.io/badge/python-3.9%2B-green)

面向法律、人文社科及交叉学科的文献调研场景：输入一个选题，输出**可追溯、可复核、不编造**的文献清单、逐篇摘要与综述矩阵。适合开题报告、文献综述、论文写作前的证据打底。

## 为什么需要它

通用 AI 做文献综述最常见的失败不是"写得不好"，而是**幻觉**：编造不存在的论文、补造卷期页码、把摘要当全文、把"没检索到"写成"学界尚无研究"。本 skill 用五道独立关卡把这些失败模式逐一堵死：

1. **metadata_verified** — 论文真实存在，核心题录经权威源核对；未知字段留空，不猜。
2. **basic_pdf_valid** — 下载文件是未截断、可识别的 PDF（不代表内容正确）。
3. **identity_verified** — PDF 首页标题/作者/DOI 与目标论文匹配；扫描件走人工视觉复核。
4. **claims_verified** — 每条结论绑定逐字引文＋页码，并经独立上下文语义复核。
5. **matrix_included** — 矩阵只聚合已核验证据；综合观察段受脚本硬校验，引用漂移即拒写。

## 目录契约（交付三分离）

任务目录只设三个文件夹，用户只需看前两个：

```text
文献检索_<选题>_<YYYYMMDD>/
├── 01_交付成果/          # 阅读指南 / 文献排序清单 / 文献摘要 / 文献综述矩阵
├── 02_全文PDF/           # Rxx_第一作者年份_短标题.pdf
└── 03_工作底稿/          # 台账、审计、逐页文本、证据卡、复核记录（不交付）
```

清单为分组表格（相关度★＋可参考性 A–E＋深读/速读层级），摘要为统一信息卡，星级含空星统一呈现；过程文件一律进底稿，不散落根目录。

## 安装

将本仓库放入你的 Agent skills 目录（或 clone 后复制）：

```bash
git clone https://github.com/CHSO1N/literature-scout.git <你的skills目录>/literature-scout
python3 -m venv .venv-litscout && .venv-litscout/bin/pip install -r <你的skills目录>/literature-scout/requirements.txt
```

依赖仅 `pypdf`（PDF 解析与逐页文本提取）。浏览器下载环节依赖运行环境已启用的 browser skill；机构登录由用户一次性接管完成，**不索取、不存储密码，不绕过付费墙**。

## 快速开始

在任务根目录执行（scripts 以 skill 绝对路径调用）：

```bash
# 1 下载（公开全文优先；机构库集中登录一次）
python3 scripts/fetch_pdfs.py 03_工作底稿/items.json 02_全文PDF 03_工作底稿/download_report.json
# 2 身份审计＋逐页文本（重跑非破坏，保护人工视觉转录）
python3 scripts/audit_pdf.py --papers 03_工作底稿/papers.json \
  --download-report 03_工作底稿/download_report.json \
  --output-dir 03_工作底稿/text --report-output 03_工作底稿/text/pdf_audit.json
# 3 阅读包：速读 skim / 精读 dump / 标题索引 index / 引文定位 --locate
python3 scripts/reading_pack.py --text-dir 03_工作底稿/text
# 4 证据卡校验＋隔离复核模板
python3 scripts/validate_evidence.py 03_工作底稿/analysis/R01.analysis.json \
  03_工作底稿/text/R01.pages.json --skeleton 03_工作底稿/reviews/R01.review.json
# 5 矩阵与交付件（脚本生成，单一事实源）
python3 scripts/build_matrix.py 03_工作底稿/papers.json 03_工作底稿/verified \
  03_工作底稿/text/pdf_audit.json 01_交付成果/文献综述矩阵.md --audit 03_工作底稿/matrix_audit.json
python3 scripts/build_deliverables.py --papers 03_工作底稿/papers.json \
  --audit 03_工作底稿/text/pdf_audit.json --verified-dir 03_工作底稿/verified --out-dir 01_交付成果
```

完整工作流、输入约定与铁律见 [SKILL.md](SKILL.md)。

## 仓库结构

| 路径 | 内容 |
|---|---|
| `SKILL.md` | 主技能文件：五关卡、目录契约、运行约定、工作流 1–8、铁律 |
| `references/sources.md` | 检索源、机构权限、集中登录、多渠道 fallback 阶梯、扫漏去重 |
| `references/ranking.md` | 相关度/可参考性双维评分、分层阅读与交付格式 |
| `references/evidence.md` | 证据卡结构、独立复核、矩阵准入与聚合规则 |
| `references/cnki_download.md` | 知网真 PDF 获取、限流与风控隔离实战协议 |
| `scripts/fetch_pdfs.py` | 下载器：完整 UA、截断检测、失败回退 curl |
| `scripts/register_pdf.py` | 浏览器/用户已有文件登记入同一管线 |
| `scripts/audit_pdf.py` | 身份审计＋逐页文本；重跑非破坏 |
| `scripts/reading_pack.py` | skim/dump/index 阅读件与引文定位 |
| `scripts/validate_evidence.py` | 引文页码校验、哈希校验、隔离复核模板 |
| `scripts/build_matrix.py` | 仅从已核验证据生成矩阵；综合观察硬校验 |
| `scripts/build_deliverables.py` | 清单/摘要/阅读指南确定性生成 |
| `scripts/pipeline_common.py` | 规范化、哈希、原子写等公共函数 |

## 设计铁律（摘要）

- 工具返回只证明有检索记录，不证明题录正确；未知字段留空。
- 文件头与大小不证明论文身份；身份未匹配不得称"已下载目标论文"。
- 进入矩阵的事实必须绑定 `paper_id`＋`claim_id`＋逐字引文＋页码。
- 作者观点、被引观点、AI 推断分区标记；单篇不推共识，"没检索到"≠"学界尚无"。
- 校验失败标待核并隔离，禁止为报告完整而放宽规则。
- 引文保持原文字形，繁简不互转。

## 版本

见 [CHANGELOG.md](CHANGELOG.md)。当前 v2.2.0。

## License

[MIT](LICENSE) © 2026 CHSO1N