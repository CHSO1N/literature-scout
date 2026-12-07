---
name: literature-scout
description: 选题驱动的文献检索、真实题录核验、PDF 下载与身份校验、五星排序、分层精读、证据卡及低幻觉文献综述矩阵。用户要求检索/下载论文、找参考文献、按相关度排序、逐篇总结关键信息、分析对选题的价值、生成有页码证据的文献矩阵或综述材料时使用。触发词：文献检索、找论文、下载论文、参考文献、开题文献、文献综述、论文精读、文献矩阵。
version: 2.2.0
---

# Literature Scout

输入选题 → 检索并核验真实文献 → 下载且确认 PDF 身份 → 分层阅读 → 生成带页码证据的分析 → 仅从已核验证据生成矩阵。

## 快速开始

1. 进入任务根目录（无则建 `文献检索_<选题>_<YYYYMMDD>/` 三分离目录，见目录契约）。
2. 检索＋核验 → `papers.json`；下载 → `02_全文PDF/`；`audit_pdf.py` → 身份 verified。
3. `reading_pack.py` → 速读/精读 → `analysis/` 证据卡 → `--skeleton` 隔离复核 → `validate_evidence.py` → `verified/`。
4. `build_matrix.py` ＋ `build_deliverables.py` → `01_交付成果/` 四件（指南/清单/摘要/矩阵）。

已有任务目录时**先断点续跑**（见运行约定），不重做已完成关卡。

## 核心原则

五道关卡彼此独立，后一步不能补救前一步：

1. `metadata_verified`：论文确实存在，核心题录字段已核对。
2. `basic_pdf_valid`：下载文件是未截断、可识别的 PDF；不代表内容正确。
3. `identity_verified`：PDF 可解析，且标题、作者或 DOI 与目标论文匹配。
4. `claims_verified`：结论有原文引文和页码，且独立语义复核通过。
5. `matrix_included`：矩阵条目全部由已核验证据生成。

未通过时保留现状并写明原因，禁止猜测、补全或降级验收标准。`Rxx` 是稳定编号，不是会随调星变化的动态名次；编号、PDF 文件名、证据卡必须始终一致。

## 运行约定

- **cwd 与脚本路径**：所有命令在任务根目录执行；`scripts/…` 一律以本 skill 的绝对路径调用（如 `<skill根>/scripts/audit_pdf.py`），不依赖相对 scripts。
- **venv**：统一用 agent workspace 下 `.venv-litscout`（含 pypdf）；缺失才建，不污染系统 Python。
- **断点续跑**：回到已有任务目录先读 `03_工作底稿/papers.json`＋`text/pdf_audit.json`＋`verified/`，判定五关卡各自完成度；只补未完成关卡，不重复检索/下载/提取/复核未变化的卡。
- **轻量模式**：用户仅给定本地 PDF/URL 求总结或精读时，跳过检索与多源下载，直接 `register_pdf.py`/`audit_pdf.py`＋阅读＋证据卡；目录仍三分离，`search_log.jsonl` 可省但须保留材料来源 URL。
- **繁简与字形**：引文保持原文字形（繁/简不互转）；规范化只处理空白、控制符、全角与连字符换行，不做繁简转换或语义改写。

## 目录契约（大众友好，三分离）

任务根目录只设三个文件夹，用户只需看前两个；过程文件一律进底稿，不散落根目录：

```text
文献检索_<选题>_<YYYYMMDD>/
├── 01_交付成果/               # 用户阅读入口
│   ├── 阅读指南.md            # 结构/阅读顺序/编号与状态说明（脚本生成）
│   ├── 文献排序清单.md         # 分组表格＋建议先读＋验收记录
│   ├── 文献摘要.md            # 逐篇信息卡
│   └── 文献综述矩阵.md         # 横向比较＋综合观察（推断）
├── 02_全文PDF/                # 全部 PDF 集中于此
│   └── Rxx_第一作者年份_短标题.pdf
└── 03_工作底稿/               # 非交付过程留痕
    ├── task_spec.json / papers.json / items.json / search_log.jsonl
    ├── download_report.json / matrix_audit.json
    ├── text/                  # pages.json、pdf_audit.json、dump/skim/index、manual_identity_review.json
    ├── analysis/  reviews/  verified/
```

- 命名：PDF 用 `Rxx_第一作者年份_短标题`，不嵌星级；交付 md 用中文全名；底稿内部沿用脚本约定文件名。
- 美观易读：清单用 Markdown 表格分组，露出相关度★＋可参考性级别＋阅读层级；摘要用统一信息卡；星级统一"★★★★☆"含空星；交付件相对链接指向 `../02_全文PDF/`。
- 迁移/重跑：移动目录后重跑 audit 刷新绝对路径，再重跑 build_deliverables（链接按 out-dir 相对计算）。

## 效率与节省（实测固化）

- 独立工具调用尽量同一轮并发（多文件 Read、多卡校验用单条循环命令），减少 round-trip。
- 规模上限：初筛候选≤60、台账≤目标数×1.5、检索扩展≤3 轮饱和即停；每篇核心 claim 3–8 条，超出合并。
- 速读优先：先读 `text/skim_Rxx.txt` 决定是否需要精读；仅 ★★★★ 以上或用户点名才 `targeted_fulltext`；精读按 `index_Rxx.json` 跳相关页，不整读 dump。
- 清单/摘要/矩阵/指南一律脚本生成（或脚本＋保留人工段落），不整篇手写，避免与台账漂移和重复 token。
- 引文页码拿不准用 `reading_pack.py --locate` 或校验器错页提示定位，不靠行偏移猜页。
- 复核模板用 `--skeleton` 一键生成，隔离复核者只填 result/note，不手写哈希脚本。
- 知网/机构通道设批次上限与停顿；触发风控即停批记待获取，不逐篇打断用户。

## 输入

默认中英文都查、近 5 年优先并保留经典文献、目标约 20 篇；仅当选题缺失或有根本歧义时问一次。深度价值分析还需要核心问题或暂定提纲；用户未提供时可从选题推导 2–3 个子问题，但必须标为假设。

`03_工作底稿/task_spec.json` 至少记录 `topic`、`research_questions`、`jurisdiction`、`law_as_of`、`date_range`、`target_count`、`deep_read_count`。法学文献不得忽略法域和法律时间基准；论文观点不自动等于现行法。

## 工作流

### 1. 检索并保留原始记录

按 [references/sources.md](references/sources.md) 检索。保存每次查询与原始工具响应中的相关字段到 `03_工作底稿/search_log.jsonl`，不得只留模型改写后的题录。高分候选增加参考文献追溯与被引检索；不得为凑数量纳入弱相关项。

采用两段式筛选：先按题录/摘要初筛，再对高分候选阅读核验。连续两轮检索新增核心候选很少且各子问题均有核心文献时可停止扩展，但只能称"达到本次检索饱和"，不得声称穷尽文献。

### 2. 核验题录、处理版本并排序

按 [references/ranking.md](references/ranking.md) 给相关度和可参考性分别评分，并写入 `03_工作底稿/papers.json`。

- DOI 文献优先通过 DOI 解析、Crossref、出版社或期刊官网核对；无 DOI 中文文献用正式数据库或期刊官网核对。
- 标题、第一作者、年份、出处、文献类型未核实前，不得标 `metadata_verified`；卷期页码未知就留空。
- 聚合平台和搜索摘要可用于发现，不天然等于最终权威题录。
- DOI 相同通常视为同一版本；标题近似但 DOI 不同时检查预印本、会议版、扩展期刊版，以 `version_of` 关联，正式引用优先正式发表版，矩阵不得重复计数。
- 期刊级别、收录情况核不实就写"待核实"；硕士论文不得写成权威期刊。

### 3. 下载：公开全文优先，集中登录一次

先处理公开 PDF；仅盘点剩余目标文献实际需要的机构库。机构库探测、用户一次性接管和复探按 sources.md 执行。个别下载失败先记录并继续，不逐篇打断；最后汇总失败项。

把已核验题录中的 `paper_id`、`name`、`url`、`expected_title`、`expected_authors`、`expected_doi`、`document_type` 写入 `03_工作底稿/items.json`；防盗链站点另加 `referer`/`headers`。`name` 使用 `Rxx_第一作者年份_短标题`。运行：

```bash
python3 scripts/fetch_pdfs.py 03_工作底稿/items.json 02_全文PDF 03_工作底稿/download_report.json
```

下载器默认完整 Chrome UA，检测 Content-Length 与实际字节不符即判截断并自动回退系统 curl；401/403/429/5xx 亦回退 curl 一次（不关证书验证）。`basic_valid` 仅表示通过基础文件检查。浏览器或用户已有文件不得手工改状态，必须用 `scripts/register_pdf.py` 登记并合并到同一 `download_report.json`：

```bash
python3 scripts/register_pdf.py --papers 03_工作底稿/papers.json \
  --output-dir 02_全文PDF --report 03_工作底稿/download_report.json \
  --file Rxx=/path/to/downloaded.pdf
```

只有脚本校验通过的记录才能进入下一步；不得把旧文件、HTML、CAJ、截断文件或超限文件算成功。知网结果页"下载"是 CAJ，须走文章页"PDF下载"按钮取真 PDF；辑刊/学位论文按 `CCJD`/`CDMD` 路由，检索用纯标题或短词。同名标题与泛词匹配会误取他人文章，下载前精确匹配并核对作者，误取立即删错文件重下（见 [references/cnki_download.md](references/cnki_download.md)）。控制节奏，不绕过付费墙，不索取或保存密码。

**多渠道 fallback（不得单库失败即收尾）**：按 sources.md 阶梯换渠道——公开全文（主办机构官网过刊附件/作者主页/IR 开放页）→ 知网↔万方↔维普互备 → 授予单位 IR → 出版社/辑刊平台 → 文献传递 → 冷却重试；每渠道尝试与结果写入 `access_note` 与 `search_log.jsonl`。内置浏览器对触发下载的点击/导航持续风控隔离、或新 tab 丢机构身份时，停 agent 代点、新开 tab 交用户接管登录＋下载，落盘后登记审计；接管仍无落盘才标待获取。数据库 URL/ID 须核对作者＋年份＋授予单位防错配。

**下载目录扫漏与去重**：浏览器下载落本机下载目录，register 只复制不移动；每轮下载后全量扫描下载目录补登记"匹配台账但漏登记"的 PDF，交付前删除与 `02_全文PDF/` 哈希一致的重复原件；身份不明/他选题文件不擅删、如实报告。

### 4. 审计 PDF 身份并提取一次文本

优先使用已有 `.venv-litscout`；缺失时在 agent workspace 建 venv 安装 pypdf。运行：

```bash
python3 scripts/audit_pdf.py \
  --papers 03_工作底稿/papers.json \
  --download-report 03_工作底稿/download_report.json \
  --output-dir 03_工作底稿/text \
  --report-output 03_工作底稿/text/pdf_audit.json
```

脚本检查文件大小、文件尾、可解析性、页数、SHA-256，并比对首页区域的标题、作者和 DOI，输出带 `pdf_page` 的逐页文本。结果分 `verified / review / failed`：

- 只有 `verified` 可作为身份已核验论文。
- `review` 必须打开 PDF 首页与题录人工核对；扫描版或乱码不得因自动匹配失败而直接判假，也不得强行通过。
- `failed` 不进入内容分析。
- 页数过少、疑似摘要/目次/补充材料、提取质量差时，即使能解析也不得冒充全文。

印刷页码无法可靠自动识别时保留 `printed_page: null`；代理阅读页眉页脚后补录，不得编造。后续摘要、证据卡、复核和矩阵复用 `text/Rxx.pages.json`，不重复提取 PDF。

**重跑非破坏**：审计可安全重跑。已标记 `text_source=visual_manual` 且 `pdf_sha256` 一致的逐页文本会被复用、不覆盖（保护乱码/扫描件的人工视觉转录），并自动回写 `text_sha256`/`pdf_sha256`/`page_count` 字段；`text/manual_identity_review.json` 中 `result=identity_confirmed` 且哈希一致的人工首页复核结论会自动回灌为 `verified`。文本层疑似乱码字体时标 `extraction_quality=garbled` 并转 `review`，不得误判 `good`。乱码/扫描件身份可经首页视觉复核确认，但进入矩阵前仍须视觉转录补齐可读文本（`text_source=visual_manual`）。

### 5. 分层阅读与逐篇总结

先运行 `python3 scripts/reading_pack.py --text-dir 03_工作底稿/text` 生成阅读件：`skim_Rxx.txt`（首页＋标题索引＋末页）供速读，`dump_Rxx.txt`（清洗控制字符后的全文）供精读，`index_Rxx.json` 供按标题跳页。控制字符已在派生阅读件清洗，避免 Read/Grep 判 binary；`pages.json` 原文与哈希不变。

按 [references/ranking.md](references/ranking.md) 生成速读摘要；按 [references/evidence.md](references/evidence.md) 为核心文献生成证据卡（`03_工作底稿/analysis/`）。

- `abstract_only`：仅用于初筛，不生成全文局限、研究空白或核心矩阵结论。
- `structured_skim`：摘要＋引言＋结论＋相关章节，可生成速读摘要；读 skim 包即可，不必读全 dump。
- `targeted_fulltext`：全文处理并精读相关章节，核心矩阵默认只用这一级。
- 全部文献做速读；仅 ★★★★ 以上或用户点名文献做深度证据卡，避免无差别精读。
- 客观转述与"对选题的价值"分开；作者观点、他人观点、AI 推断分开；转述不得冒充直接引语。
- 未知引用字段留空，不为了凑齐 GB/T 7714 或法学期刊格式而猜页码、卷期。

### 6. 独立语义复核

每个核心 claim 必须有原文引文、`pdf_page` 和稳定 `claim_id`。在新的独立上下文中，只向复核者提供"待核结论＋对应原文片段＋基本题录"，禁止凭记忆补充背景。

一键生成隔离复核模板（哈希预填，复核者只填 result/note）：

```bash
python3 scripts/validate_evidence.py \
  03_工作底稿/analysis/Rxx.analysis.json 03_工作底稿/text/Rxx.pages.json \
  --skeleton 03_工作底稿/reviews/Rxx.review.json
```

复核结果只能是 `supported / contradicted / insufficient / unclear`，写入 `reviews/Rxx.review.json`，并记录 `claim_sha256` 和 `review_mode: isolated`。结论修改后哈希会变化，必须重新复核。引文错页时校验器会全篇搜索并提示实际页码；也可用 `reading_pack.py --text-dir 03_工作底稿/text --paper Rxx --locate "引文"` 定位。

运行自动校验（多卡可单条循环命令并发完成）：

```bash
python3 scripts/validate_evidence.py \
  03_工作底稿/analysis/Rxx.analysis.json 03_工作底稿/text/Rxx.pages.json \
  --reviews 03_工作底稿/reviews/Rxx.review.json \
  --output 03_工作底稿/verified/Rxx.analysis.json
```

脚本验证引文是否出现在对应页、证据与复核哈希是否一致、推断是否引用有效 claim。任何失败项都标为未通过并隔离，禁止手工把状态改成通过。

### 7. 生成矩阵与交付件

```bash
python3 scripts/build_matrix.py \
  03_工作底稿/papers.json 03_工作底稿/verified 03_工作底稿/text/pdf_audit.json \
  01_交付成果/文献综述矩阵.md --audit 03_工作底稿/matrix_audit.json
python3 scripts/build_deliverables.py \
  --papers 03_工作底稿/papers.json --audit 03_工作底稿/text/pdf_audit.json \
  --verified-dir 03_工作底稿/verified --out-dir 01_交付成果
```

矩阵只聚合通过校验的证据卡，并交叉检查 PDF 身份与文本哈希。生成阶段不得新增文献事实。按 evidence.md 的规则处理共识、分歧和样本缺口：

- 单篇文献不能推出学界共识；简单重复引用同一来源不算独立支持。
- 只有问题、法域、时间和概念具有可比性时才标分歧。
- 默认写"本次检索范围和样本内尚未发现"，不得写"学界尚无研究"。
- 对用户的启发和创新建议必须标为 AI 推断，与文献事实分栏，并绑定 claim ID。

`build_deliverables.py` 确定性生成《文献排序清单》（分组表格，含级别与阅读层级）、《文献摘要》（深读卡自动取自受验卡、速读卡保留人工段落并规范化首行与链接）、《阅读指南》。排序清单、摘要和矩阵均从同一台账/证据卡更新；交付前核对编号、数量、星级、下载状态，禁止分别维护互相矛盾的状态。重跑 `build_matrix.py` 会保留已撰写的"综合观察（推断）"段，不被模板占位符覆盖，并硬校验该段引用：claim ID 必须属于本次矩阵收录集合、裸 Rxx 必须存在于台账、非占位段必须绑定至少一个 claim；违例退出码 2 拒写矩阵与审计，原文件不动。

### 8. 交付与验收闭环

只交付 `01_交付成果/` 四件（指南＋清单＋摘要＋矩阵）；正文简报检索范围、真实下载与身份核验数量、未核验/未下载数量、建议先读文献及目录位置。矩阵无已核验条目时如实交付空矩阵和原因，不用未核验内容填充。`02_全文PDF/` 供用户按需查原文；`03_工作底稿/` 不主动交付、仅供复核追溯。

交付后主动邀请用户验收：调星、增删文献、重排、指定精读篇目。用户改口径时修改 `papers.json`/证据卡后重跑 `build_matrix.py`＋`build_deliverables.py`，**不手改交付 md**，保证单一事实源。

## 铁律

- 工具返回只证明有检索记录，不证明题录完全正确；核心字段必须核验，未知字段留空。
- PDF 文件头与大小不证明论文身份；身份未匹配前不得称"已下载目标论文"。
- 任何进入矩阵的文献事实必须绑定 `paper_id`、`claim_id`、原文引文和页码；无证据不进入。
- 作者观点、被引观点和 AI 推断分别标记，禁止混写。
- 摘要未提供的信息不得根据常识补全；阅读覆盖不足时降低结论等级。
- 自动校验失败时标为待核并隔离，禁止为了让报告完整而放宽规则。
- 不绕过付费墙；不虚构 CSSCI/SCI、DOI、卷期页码、引文、共识或研究空白。
- 同名标题、泛词匹配可能误取他人文章；下载前精确匹配并核对作者，误取文件删除重下，不得登记入台账。
- 交付目录只放用户需读的四件；过程文件一律进 `03_工作底稿/`，不得散落根目录或混入交付目录。
- 引文保持原文字形，繁简不互转；不得为匹配方便而改写原文。