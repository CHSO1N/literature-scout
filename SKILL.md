---
name: literature-scout
description: 选题驱动的文献检索、真实题录核验、全文获取（机构权限先行，PDF 优先、可读版兜底）与身份校验、五星排序、分层精读、证据卡及低幻觉文献综述矩阵。用户要求检索/下载论文、找参考文献、按相关度排序、逐篇总结关键信息、分析对选题的价值、生成有页码证据的文献矩阵或综述材料时使用。触发词：文献检索、找论文、下载论文、参考文献、开题文献、文献综述、论文精读、文献矩阵、literature review、find papers、citation matrix。
---

# Literature Scout

确认偏好与权限 → 核验真实文献 → 获取全文并确认身份 → 分层精读 → 页码证据卡＋隔离复核 → 同源生成交付四件，**一次性交付**。

## 五道独立关卡（后一步不能补救前一步）

1. `metadata_verified`：核心题录（标题、第一作者、年份、出处、类型）经权威源核实，且 `verification_sources` 非空；DOI 核验比对题名、作者与年份，冲突即失败；未知字段留空。
2. `basic_valid`：未截断、可识别的全文文件（PDF，或 HTML/MD/TXT/DOCX 可读版）；不代表内容正确。
3. `identity_verified`：可解析，且标题＋作者或 DOI 与目标论文匹配（支持 `alt_title`/`alt_authors` 双语匹配）；扫描/乱码走人工首页复核与 `visual_manual` 转录。
4. `claims_verified`：每条结论绑定逐字引文（单条 ≥4 字符且整条合并 ≥8 字符，支持相邻跨页 `pdf_page_end`）＋独立上下文语义复核 `supported`；`printed_page` 须与实际页码标签一致，未知填 `null`。
5. `matrix_included`：矩阵、清单、摘要、指南同源仅聚合受验卡；`build` 重算当前全文与源证据卡哈希，过期卡自动隔离。综合观察优先写 `03_工作底稿/synthesis.json` 逐条绑定 claim；旧 Markdown 逐句硬校验（违例退出码 2 拒写）。

未通过时保留现状并写明原因，禁止猜测补全或放宽标准。`Rxx` 是稳定编号，调星不改编号与文件名。

## 按需参考手册（渐进式读取，不要一次全读）

- 检索中外文库、机构登录、语言配比、获取阶梯与扫漏去重 → [references/sources.md](references/sources.md)
- 通过浏览器从知网获取 PDF / CAJ / 在线阅读版 → [references/cnki_download.md](references/cnki_download.md)
- 评分、排序或填写 `papers.json` 字段 → [references/ranking.md](references/ranking.md)
- 撰写证据卡、隔离复核、可读版段号或综合观察段 → [references/evidence.md](references/evidence.md)

## 运行约定与目录契约（三分离）

- **统一 CLI**：`<skill根>/scripts/litscout.py`，优先用技能根目录 `.venv-litscout/bin/python`（含 `pypdf`，可选 `pymupdf`）；虚拟环境不存在时，先跑 `python3 -m venv <skill根>/.venv-litscout && <skill根>/.venv-litscout/bin/pip install -r <skill根>/requirements.txt`。
- **断点续跑**：回到已有任务目录**先跑 `status`**（一屏摘要，替代读大 JSON），只补未完成关卡。
- **轻量模式**：用户只给本地文件/URL 求精读时，跳过检索与登录。

```text
文献检索_<选题>_<YYYYMMDD>/
├── 01_交付成果/   # 阅读指南 / 文献排序清单 / 文献摘要 / 文献综述矩阵（.md）
├── 02_全文文献/   # Rxx_第一作者年份_短标题.pdf|html|md|txt|docx|caj（旧任务的 02_全文PDF/ 自动兼容）
└── 03_工作底稿/   # task_spec / papers / search_log.jsonl / download_report / text/ analysis/ reviews/ verified/
```

## 统一 CLI 速查

```bash
PY=<skill根>/.venv-litscout/bin/python; CLI=<skill根>/scripts/litscout.py
$PY $CLI profile    [--set-lang zh_priority --institution 某大学 --portal URL --dbs CNKI,万方]  # 本机档案（不存密码）
$PY $CLI init       <dir> --topic "选题" [--lang balanced] [--auth-confirmed]  # 建目录；task_spec 自动带入档案设置
$PY $CLI status     <dir>                                    # 续跑状态面板（先跑此项）
$PY $CLI search     <dir> --query "..." [--source both] [--title-only]  # OpenAlex/Crossref 结构化检索，自动记日志
$PY $CLI check-meta <dir> [--verify-doi]                     # 校验 papers.json 契约（可选 Crossref 核 DOI）
$PY $CLI fetch      <dir>                                    # oa_url 并发增量下载（三级回退，不覆盖已有登记）
$PY $CLI register   <dir> --file R01=/path/a.pdf             # 登记 PDF/HTML/MD/TXT/DOCX/CAJ；同名不同内容默认不覆盖，--replace 才替换；--scan-dir 扫漏；--dedupe-dir --apply
$PY $CLI audit      <dir> [--force]                          # 增量身份审计＋文本提取＋刷新阅读件
$PY $CLI read       <dir> R01 [--pages 5-8 | --search 词 | --locate 引文]  # 速读包或精准切片
$PY $CLI init-card  <dir> R01 [--claims 4]                   # 预填证据卡骨架（自动写 SHA-256，勿手抄）
$PY $CLI validate   <dir> --skeleton [--paper R01]           # 预检＋增量复核模板与上下文包
$PY $CLI validate   <dir> [--paper R01]                      # 验收复核，生成 verified/
$PY $CLI build      <dir>                                    # 同源生成矩阵＋清单＋摘要＋指南
```

## 标准工作流

0. **开工前确认（一次问清，之后不打断）**：跑 `profile` 查看本机档案。
   - 有档案：用一句话复述“语言偏好／机构入口／首选库”请用户确认。无档案或换了用户：先问这三项（语言默认 `zh_priority`，可选 `zh_only`/`balanced`/`en_priority`），用 `profile` 保存。
   - **权限先行**：选题需要知网/万方/维普等订阅库时，**检索前**请用户经本人图书馆入口（VPN/WebVPN/CARSI/IP）在浏览器登录一次；登录完成后用 `init <dir> --auth-confirmed` 标记 `auth_confirmed: true`。用户无权限时如实记录，改走公开渠道。绝不索要或保存密码。
1. **立项与检索**：`init` 建目录。按语言偏好配比检索（中文库靠已登录的浏览器检索；外文与 DOI 用 `search`），近 5 年优先兼顾经典，目标约 20 篇。法学选题须在 `task_spec.json` 注明 `jurisdiction` 与 `law_as_of`。作者/题名只认结构化记录或数据库页面，禁止用摘要式网页搜索补全。题录核验后写 `papers.json`（`metadata_verified` 必须填 `verification_sources`）并跑 `check-meta`；DOI 项用 `--verify-doi` 比对，冲突或请求失败不得放行。规模上限：初筛 ≤60、台账 ≤目标×1.5、扩展 ≤3 轮饱和即停。
2. **一次性获取全文**：`fetch` 下公开全文；其余篇目趁登录有效集中经机构库下载，按 [sources.md](references/sources.md) 阶梯换渠道。**PDF 优先**；拿不到 PDF 时保存 HTML 全文页 / DOCX / TXT 等可读版（`allow_alt_formats=false` 时跳过）；只有 CAJ 时登记为 `caj_manual_only` 供用户用 CAJViewer 阅读。全部用 `register` 登记，`--scan-dir` 扫漏，交付前 `--dedupe-dir --apply`。
3. **身份审计与阅读件**：运行 `audit`。`review` 项人工看首页，把结论写入 `text/manual_identity_review.json` 后重跑。
4. **分层阅读与证据卡**：
   - 全部文献先读 `text/skim_Rxx.txt`，不要整读 `dump`。
   - 仅 ★★★★☆+ 或用户点名文献做 `targeted_fulltext` 证据卡（每篇 3–8 条 claim）：先 `init-card`，再用 `read --search/--pages` 切片、`--locate` 确认页码或段号。
   - 客观转述、他人观点（`others_view`）与 AI 推断分开，引文保持原文字形。
5. **隔离语义复核与验收**：`validate --skeleton`（错页直接拦截；已复核且未改动的 claim 自动保留结论，只为新增/改动项生成上下文）。向独立复核者**只提供** `reviews/Rxx.review_pack.md` 与 `Rxx.review.json`，不传撰写者推理（优先派发无共享上下文的独立 subagent；若宿主不支持 subagent，须另开干净会话或向用户明示复核局限）。填回后 `validate` 生成 `verified/`。
6. **同源构建与交付**：`build` 一次产出四件交付物（未深读篇目由题录字段自动成卡，不留“待撰写”）。综合观察写入 `synthesis.json` 的 `observations`，每条用 `based_on_claims` 绑定；旧 Markdown 段仍可保留，但每个句子/条目都须含合法 claim。Build 会重算当前全文和源证据卡哈希，变化即隔离并要求重跑 `audit/validate`。最后一次性交付 `01_交付成果/`＋`02_全文文献/`，简报真实数量、建议先读及仍需用户手动获取的篇目。用户调星/增删只改 `papers.json`/证据卡后重跑 `validate/build`，**禁止手改交付 Markdown**。

## 不可逾越铁律

- **不猜不编**：未知卷期页码/收录级别留空或标“待核实”；不虚构 CSSCI/SCI、DOI、引文、共识或研究空白（默认写“本次检索范围和样本内尚未发现”）。
- **身份先于内容**：未过 `identity_verified` 不得称已获取目标论文；同名标题必须核对作者；乱码/扫描件未经 `visual_manual` 转录不得入矩阵。
- **格式不冒充**：可读版引用一律标“格式＋非原版分页-段N”，提醒正式引用前核对原刊页码；CAJ 永远不冒充 PDF。
- **证据硬绑定**：进入矩阵的文献事实必绑 `paper_id` + `claim_id` + 逐字引文 + 页码/段号；校验失败隔离留痕，禁止手改状态放行。
- **合规获取**：只用用户本人的合法权限，不绕过付费墙，不索取或存储密码/Cookie，控制请求节奏。
- **字形保真**：引文保持原文字形，繁简不互转。
