# Literature Scout

> 选题驱动的学术文献检索 · 题录核验 · 全文下载 · 分层精读 · 页码证据矩阵。
> 一条“五关卡”低幻觉管线：每一关独立验收，后一步不能补救前一步。

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Version](https://img.shields.io/badge/version-4.0.0-blue)
![Python](https://img.shields.io/badge/python-3.9%2B-green)

面向法律、人文社科及交叉学科的文献调研场景：输入一个选题，输出**可追溯、可复核、不编造**的文献清单、逐篇摘要与综述矩阵。

## 五道独立关卡

1. **metadata_verified** — 论文真实存在，核心题录经权威源核对并记录 `verification_sources`；DOI 自动比对题名、第一作者、年份；未知字段留空。
2. **basic_valid** — 下载文件是未截断、可识别的全文（PDF 首选，缺 PDF 时支持 HTML/MD/TXT/DOCX 可读版；CAJ 单独归入人工备读）。
3. **identity_verified** — 正文首页标题＋作者（支持双语 `alt_title`/`alt_authors`）或 DOI 与目标论文匹配，严防同名不同作者误取；扫描/乱码走人工复核与视觉转录。
4. **claims_verified** — 每条结论绑定逐字引文（单条 ≥4 且合并 ≥8 字符、支持相邻跨页）＋带 ±350 字原文上下文的增量独立语义复核；印刷页码与 PDF page labels 一致才可填写。
5. **matrix_included** — 矩阵、排序清单、摘要、阅读指南同源生成（可读版显式标注 `非原版分页-段N`）；Build 重算全文与源证据卡哈希，综合观察逐条绑定 claim，漂移或失效即拒写/隔离。

## 快速下载

### 方式一：一键脚本（推荐，已安装 git）

```bash
curl -fsSL https://raw.githubusercontent.com/CHSO1N/literature-scout/main/install.sh | bash
```

脚本会自动完成：克隆/更新仓库 → 在技能目录内创建独立虚拟环境 → 安装 `requirements.txt` 依赖。

也可以指定安装到哪个技能目录：

```bash
bash install.sh <你的技能父目录>
```

### 方式二：git clone

```bash
# <skills目录> 是 Agent 加载技能的 .user_skills 目录（见下一节“技能目录放哪”）
git clone https://github.com/CHSO1N/literature-scout.git <skills目录>/literature-scout
cd <skills目录>/literature-scout
bash install.sh --in-place
```

### 方式三：下载 ZIP（不需要 git）

1. 打开 https://github.com/CHSO1N/literature-scout/archive/refs/heads/main.zip 下载。
2. 解压后把文件夹**改名为 `literature-scout`**，放入你的 `.user_skills/` 技能目录。
3. 在该目录执行：

```bash
bash install.sh --in-place
```

## 技能目录放哪

技能文件夹必须放在 Agent 可发现的 `.user_skills/` 目录下，文件夹名固定为 `literature-scout`：

- **macOS Doubao 客户端默认**：`~/Library/Application Support/Doubao/Default/.doubao/agent_mode/workspace/.user_skills/literature-scout`
- **其他环境**：通过环境变量指定父目录：

```bash
export LITSCOUT_SKILL_DIR="/path/to/.user_skills"
bash install.sh
```

## 安装依赖

`install.sh` 已自动完成以下步骤；如需手动安装：

```bash
cd <skills目录>/literature-scout
python3 -m venv .venv-litscout
.venv-litscout/bin/pip install -r requirements.txt
# 可选（推荐，对中文知网/多栏 PDF 提取质量更佳，减少乱码视觉转录）：
.venv-litscout/bin/pip install pymupdf
```

运行环境要求：Python 3.9+；`git` 与 `curl` 仅下载时需要；运行时联网仅用于 OpenAlex / Crossref 检索与 DOI 核验。

## 验证安装

```bash
# 查看 CLI 帮助，确认依赖可导入
<skills目录>/literature-scout/.venv-litscout/bin/python \
  <skills目录>/literature-scout/scripts/litscout.py --help

# 运行零外部网络依赖的回归测试
cd <skills目录>/literature-scout
.venv-litscout/bin/python -m unittest discover -s tests -v
```

## 快速开始（统一 CLI）

```bash
PY=<skills目录>/literature-scout/.venv-litscout/bin/python
CLI=<skills目录>/literature-scout/scripts/litscout.py

# 0 配置本机可复用用户档案（语言偏好默认中文优先、机构图书馆入口；绝不存密码）
$PY $CLI profile --set-lang zh_priority --institution "某大学" --portal "https://lib.example.edu.cn" --dbs "CNKI,Wanfang"
# 1 初始化三分离目录（01_交付成果 / 02_全文文献 / 03_工作底稿，自动兼容旧 02_全文PDF）
$PY $CLI init 文献检索_示例选题_20261207 --topic "示例选题"
# 2 断点续跑先看一屏状态面板（~20 行，省 10k+ tokens）
$PY $CLI status 文献检索_示例选题_20261207
# 3 零转抄批量导入知网/万方/维普/Zotero 题录（RIS/RefWorks/NoteExpress/BibTeX/CSV）或并发检索外文库
$PY $CLI import-bib 文献检索_示例选题_20261208 export.ris cnki.txt
$PY $CLI search 文献检索_示例选题_20261208 --query "keywords" --limit 15 --save
$PY $CLI check-meta 文献检索_示例选题_20261208 --verify-doi --workers 16
$PY $CLI preview 文献检索_示例选题_20261208      # 三档待确认清单（综合星级＝相关度×权威度）
$PY $CLI stats 文献检索_示例选题_20261208
# 4 OA 级联解析＋并发下载公开 PDF；批量下载全文自动按 magic bytes＋首页内容归位登记
$PY $CLI fetch 文献检索_示例选题_20261208 --resolve-oa --workers 8
$PY $CLI register 文献检索_示例选题_20261208 --scan-dir ~/Downloads --content-match --auto-register
$PY $CLI register 文献检索_示例选题_20261208 --dedupe-dir ~/Downloads --apply
# 5 多核 pymupdf 并行审计＋SQLite FTS5 单源索引＋引文雪球补漏经典
$PY $CLI audit 文献检索_示例选题_20261208
$PY $CLI snowball 文献检索_示例选题_20261208 --mode both
# 6 BM25 预召回高密精读包（<6KB）＋跨全库毫秒级 FTS5 查证＋Quote-First 1ms 自动锚定建卡
$PY $CLI dossier 文献检索_示例选题_20261208
$PY $CLI query 文献检索_示例选题_20261208 "关键术语"
$PY $CLI commit-card 文献检索_示例选题_20261208 --input card.json
# 7 独立物理隔离复核后批量验收，同源一次生成四件交付物
$PY $CLI validate 文献检索_示例选题_20261208
$PY $CLI build 文献检索_示例选题_20261208
```

> 原有 8 个独立脚本完整保留向后兼容；详细工作流与铁律见技能内 `SKILL.md` 与 `references/`。

## 仓库结构

| 路径 | 内容 |
|---|---|
| `SKILL.md` | 精简主技能文件（渐进式披露、五关卡、统一 CLI 与铁律） |
| `references/` | 按需参考手册：`sources.md`、`cnki_download.md`、`ranking.md`、`evidence.md` |
| `scripts/litscout.py` | 统一 CLI 门面（懒加载 ~25ms 冷启动；`profile/init/status/stats/import-bib/search/check-meta/fetch/register/audit/read/dossier/query/init-card/commit-card/validate/snowball/build`） |
| `scripts/bib_importer.py` | 零转抄批量题录导入器（RIS/RefWorks/CNKI/万方/NoteExpress/BibTeX/CSV/JSON）与版本化内置核心期刊参考表 |
| `scripts/corpus_index.py` | 纯标准库 SQLite FTS5 单源证据索引、BM25 Evidence Dossier 预召回、Quote-First 1ms 自动锚定与中文参考文献共被引挖掘 |
| `scripts/pipeline_common.py` | 共享确定性基础层（用户档案、原子写、PDF/多格式解析、竖排折叠、哈希、目录契约） |
| `scripts/fetch_pdfs.py` | 跨域名并发＋增量合并下载器（`urllib` → `curl` 浏览器头 → `curl` 纯净无跨站 Referer 三级回退） |
| `scripts/register_pdf.py` | 多格式全文（PDF/HTML/MD/TXT/DOCX/CAJ）登记、下载目录扫漏与 SHA-256 安全去重 |
| `scripts/audit_pdf.py` | 双引擎（PyMuPDF/pypdf）＋纯标准库多格式增量身份审计、双语防同名误取、重跑非破坏 |
| `scripts/reading_pack.py` | 智能摘要/结论速读包、竖排单字换行折叠、重叠窗口合并检索与跨页定位 |
| `scripts/validate_evidence.py` | 批量预检、双阈值引文校验、跨页引文与增量 ±350 字隔离复核上下文包 |
| `scripts/build_matrix.py` | 同源矩阵构建、可读版非原版分页明标与综合观察硬校验（中文边界安全） |
| `scripts/build_deliverables.py` | 与矩阵 100% 同源的排序清单、零空占位摘要、CAJ 备读分组与阅读指南生成 |
| `tests/test_pipeline.py` | 零外部网络依赖的自动化回归测试套件 |
| `install.sh` | 一键克隆/更新与虚拟环境依赖安装脚本 |

## 更新与卸载

更新：

```bash
cd <skills目录>/literature-scout
git pull --ff-only
.venv-litscout/bin/pip install -r requirements.txt
```

卸载：删除 `literature-scout/` 文件夹即可；用户档案（语言偏好、机构入口）保存在 Agent 配置目录，与技能代码分离。

## 版本与许可

见 [CHANGELOG.md](CHANGELOG.md)（当前 v4.0.0）与 [LICENSE](LICENSE)（MIT © 2026 CHSO1N）。
