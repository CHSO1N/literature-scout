---
name: literature-scout
description: 选题驱动的文献检索、真实题录核验、全文获取（机构权限先行，PDF 优先、可读版兜底）与身份校验、五星排序、分层精读、证据卡及低幻觉文献综述矩阵。用户要求检索/下载论文、找参考文献、按相关度排序、逐篇总结关键信息、分析对选题的价值、生成有页码证据的文献矩阵或综述材料时使用。触发词：文献检索、找论文、下载论文、参考文献、开题文献、文献综述、论文精读、文献矩阵、literature review、find papers、citation matrix。
---

# Literature Scout (v4.0)

确认偏好与权限 → 零转抄获取真实题录 → **先呈文献清单请用户确认增删与下载范围** → 分级流式取核心全文 → 多核审计＋FTS5 索引 → Dossier 预召回＋Quote-First 自动锚定建卡＋并行物理隔离复核 → 同源生成交付四件。

## 五道独立关卡（后一步不能补救前一步）

1. `metadata_verified`：核心题录（标题、第一作者、年份、出处、类型）经权威源或批量导出文件核实，且 `verification_sources` 非空；DOI 并发核验比对题名、作者与年份，冲突即失败；未知字段留空。
2. `basic_valid`：未截断、可识别的全文文件（magic bytes 优先嗅探，兼容无后缀 PDF 及 HTML/MD/TXT/DOCX 可读版）；不代表内容正确。
3. `identity_verified`：可解析，且标题＋作者或 DOI 与目标论文匹配（支持 `alt_title`/`alt_authors` 双语匹配）；扫描/乱码走人工首页复核与 `visual_manual` 转录。
4. `claims_verified`：每条结论绑定逐字引文（单条 ≥4 字符且整条合并 ≥8 字符，支持相邻跨页 `pdf_page_end`）＋独立上下文语义复核 `supported`；`printed_page` 须与实际页码标签一致，未知填 `null`。
5. `matrix_included`：矩阵、清单、摘要、指南同源仅聚合受验卡；`build` 重算当前全文与源证据卡哈希，过期卡自动隔离。综合观察优先写 `03_工作底稿/synthesis.json` 逐条绑定 claim；旧 Markdown 逐句硬校验（违例退出码 2 拒写）。

未通过时保留现状并写明原因，禁止猜测补全或放宽标准。`Rxx` 是稳定编号，调星不改编号与文件名。

## 按需参考手册（渐进式读取，不要一次全读）

- 检索中外文库、批量导出导入、机构登录、语言配比、获取阶梯与内容扫漏 → [references/sources.md](references/sources.md)
- 通过浏览器从知网/万方/维普批量导出题录与高效取 PDF → [references/cnki_download.md](references/cnki_download.md)
- 评分、排序或填写 `papers.json` 字段 → [references/ranking.md](references/ranking.md)
- Dossier 预召回、Quote-First 自动锚定、并行隔离复核与综合观察 → [references/evidence.md](references/evidence.md)

## 运行约定与目录契约（三分离）

- **统一 CLI**：`<skill根>/scripts/litscout.py`（懒加载冷启动 ~25ms），优先用技能根目录 `.venv-litscout/bin/python`（默认含 `pymupdf`＋`pypdf`）；虚拟环境不存在时，先跑 `bash <skill根>/install.sh --in-place`。
- **断点续跑**：回到已有任务目录**先跑 `status`**（一屏摘要，替代读大 JSON），只补未完成关卡。
- **轻量模式**：用户只给本地文件/URL 求精读时，跳过检索与登录。

```text
文献检索_<选题>_<YYYYMMDD>/
├── 01_交付成果/   # 阅读指南 / 文献排序清单 / 文献摘要 / 文献综述矩阵（.md）
├── 02_全文文献/   # Rxx_第一作者年份_短标题.pdf|html|md|txt|docx|caj（旧任务 02_全文PDF/ 自动兼容）
└── 03_工作底稿/   # task_spec / papers / imports/ / search_log.jsonl / download_report / text/(corpus.sqlite, dossiers/) / analysis/ reviews/ verified/
```

## 统一 CLI 速查

```bash
PY=<skill根>/.venv-litscout/bin/python; CLI=<skill根>/scripts/litscout.py
$PY $CLI profile     [--set-lang zh_priority --institution 某大学 --portal URL --dbs CNKI,Wanfang]
$PY $CLI init        <dir> --topic "选题" [--lang balanced] [--auth-confirmed]
$PY $CLI status      <dir>                                    # 续跑状态面板（先跑此项）
$PY $CLI preview     <dir>                                    # 三档待确认清单（下载前必呈用户）
$PY $CLI stats       <dir>                                    # 百篇级全景统计与 RQ 覆盖度
$PY $CLI import-bib  <dir> export.ris [cnki.txt ...]          # 零转抄秒导 RIS/RefWorks/CNKI/万方/NoteExpress/BibTeX/CSV
$PY $CLI search      <dir> --query "..." [--source both] [--save]  # 并发检索 OpenAlex/Crossref（含额度熔断）
$PY $CLI check-meta  <dir> [--verify-doi] [--workers 16]      # 契约校验＋16并发 DOI 核验
$PY $CLI fetch       <dir> [--resolve-oa] [--workers 8]       # OA 级联解析＋并发增量下载
$PY $CLI register    <dir> [--file R01=...] [--scan-dir ~/Downloads --content-match --auto-register] [--dedupe-dir ~/Downloads --apply]
$PY $CLI audit       <dir> [--force] [--workers 8]            # 8核 pymupdf 并行审计＋SQLite FTS5 单源索引
$PY $CLI dossier     <dir> [R01 ...] [--all]                  # 编译 <6KB BM25 高密精读包（1-shot 建卡）
$PY $CLI query       <dir> "关键词" [--paper R01] [--top-k 15] # 跨全库毫秒级 FTS5 全文查证
$PY $CLI read        <dir> R01 [--pages 5-8 | --search 词 | --locate 引文]
$PY $CLI commit-card <dir> --input card.json                  # Quote-First 1ms 自动锚定页码/印刷页码/双哈希＋复核包
$PY $CLI init-card   <dir> R01 [--claims 4]                   # 传统骨架模式（向后兼容）
$PY $CLI validate    <dir> [--skeleton] [--paper R01]         # 预检/验收复核，生成 verified/
$PY $CLI snowball    <dir> [--mode local|api|both]            # 引文雪球（中文参考文献共被引挖掘＋OpenAlex 引文网）
$PY $CLI build       <dir>                                    # 同源生成矩阵＋清单＋摘要＋指南
```

## 高效标准工作流（清单先行确认 · 尊重首选库 · 防 `O(T²)` 膨胀）

0. **开工前确认**：跑 `profile` 查看本机档案；无档案先问清语言偏好（默认 `zh_priority`）、机构入口与首选库并保存。需订阅库时先确认机构登录并 `init <dir> --auth-confirmed`。
   - **人机验证协作纪律**：AI 禁止自动解决或绕过任何滑块/拼图/验证码。若**首选数据库（如知网）**触发安全验证，**不得擅自静默放弃或私自切去其他库**，必须暂停并明确提示用户在浏览器协助过一次验证（或顺手完成检索/登录以减少后续弹窗），仅在用户明确同意切换时才改走万方/维普等备选库。
1. **四维检索计划、零转抄核验与“清单先行”确认门禁**：
   - **先定检索计划（写入 `task_spec.json` 的 `search_plan`）**：围绕任意选题构建四维检索矩阵——**轴 A（精确核心词）＋ 轴 B（上位制度/学理词，专抓顶刊）＋ 轴 C（原典/实务/比较视角词）＋ 轴 D（引文雪球补奠基经典）**；在数据库侧执行**两层质量漏斗**（核心期刊 CSSCI/北大核心/SSCI ＋ 辑刊 ＋ 博士论文优先，仅在轴 A 放开全库补漏），显式写明纳入/排除标准。
   - **零转抄入库**：中文首选库优先批量导出题录（RefWorks/RIS/NoteExpress/CNKI）并用 `import-bib` 毫秒级入库；外文/DOI 用并发 `search --save`＋`check-meta --verify-doi`。法学选题注明 `jurisdiction`、`law_as_of` 与 `research_questions`。
   - **目标规模与综合打分**：常规确保 **20–25 篇**高质量强相关台账（严守 **离题 $R \le 1$ 硬门禁淘汰不凑数**；若冷门选题确难凑足 20 篇，必须在 `search_plan.shortfall_note` 如实说明检索边界与原因）。综合星级由**相关度 $R$ 与权威度 $A$ 几何加权（$S = R^{0.62} A^{0.38}$）**确定，杜绝低质短文仅凭标题直白压过顶刊。
   - **强制确认节点（下载前暂停询问）**：跑 `litscout.py preview <dir>` 生成三档待确认文献清单（第一档核心骨架推荐优先下载 / 第二档直接切题补充 / 第三档全景背景对照，透明展示综合星级、综合分与 $R/A$ 明细）呈报用户，明确询问：
     1. 清单是否满意，是否需要增删篇目或调整相关度/权威度？
     2. **是否进入下一步全文下载**，以及确认优先下载哪几篇核心全文？
     **未经用户确认，不得擅自大批量下载全文。**
2. **用户确认后分级流式获取全文（核心快车道）**：
   - **不要被外围文献阻塞**：用户确认下载范围后，先用 `fetch --resolve-oa` 并发补全并下载公开 PDF；订阅库优先集中获取用户确认的核心精读篇（首选页面“批量下载”或由用户勾选一键下载）。
   - 全部落盘文件用 `register --scan-dir <下载目录> --content-match --auto-register` 一键按 magic bytes＋PDF 首页内容自动归位（原生兼容万方无后缀 `pdf`），交付前 `--dedupe-dir --apply`。
3. **多核审计、FTS5 索引与引文雪球**：
   - 跑 `audit`（多核 `pymupdf` 并行提取＋自动写入 `corpus.sqlite` FTS5 索引）。`review` 项人工核对首页写 `manual_identity_review.json` 后重跑。
   - 可跑 `snowball --mode both`（对中文全文自动挖掘高频共被引《文献》，对外文查 OpenAlex 引文网），秒级补漏标题未含关键词的领域奠基经典。
4. **Dossier 预召回 ＋ Quote-First 自动锚定 ＋ DAG 并行隔离复核**：
   - 跑 `dossier` 为全部 ★★★★☆+ 核心文献编译 `< 6KB` 高密阅读切片包（含大纲、摘要、BM25 命中的 RQ 论证段与结论）。
   - **并行扇出优先（跨平台兼容）**：
     - 若宿主支持并发 subagents 或 `run_workflow`：对 N 篇核心文献**并行启动短上下文精读 worker**（每 worker 只读 1 篇 `dossier_Rxx.md`，1-shot 输出极简 `{claim, claim_type, quotes}` 并调用 `commit-card` 1ms 自动锚定 `pdf_page`/`printed_page`/双哈希并产出 `Rxx.review_pack.md`）；随后**并行启动 N 个全新干净上下文的隔离复核 worker**（**仅传入** `Rxx.review_pack.md` 与 `Rxx.review.json`，严禁传入精读推理）回填判决。
     - 若宿主不支持并发 subagent：降级为按篇短上下文 1-shot `dossier → commit-card`，并另开干净会话复核或向用户明示局限。
   - 跑 `validate` 批量验收生成 `verified/`。
5. **同源构建与一次性交付**：
   - 撰写 `03_工作底稿/synthesis.json`（每条绑定受验 `claim_id`，可结合 `stats` 与 `query` 量化 RQ 覆盖度与观点冲突），跑 `build` 一次产出四件交付物，交付 `01_交付成果/`＋`02_全文文献/`。**禁止手改交付 Markdown**。

## 不可逾越铁律

- **不猜不编**：未知卷期页码/收录级别留空或标“待核实”；内置核心期刊参考表仅作辅助提示，跨期收录须核实；不虚构引文、共识或研究空白（默认写“本次检索范围和样本内尚未发现”）。
- **身份先于内容**：未过 `identity_verified` 不得称已获取目标论文；同名标题必须核对作者；乱码/扫描件未经 `visual_manual` 转录不得入矩阵。
- **格式不冒充**：可读版引用一律标“格式＋非原版分页-段N”，提醒正式引用前核对原刊页码；CAJ 永远不冒充 PDF。
- **证据硬绑定**：进入矩阵的文献事实必绑 `paper_id` + `claim_id` + 逐字引文 + 页码/段号；校验失败隔离留痕，禁止手改状态放行。
- **合规获取**：只用用户本人的合法权限，不绕过付费墙，不索取或存储密码/Cookie，不绕过验证码/滑块，控制请求节奏。
- **字形保真**：引文保持原文字形，繁简不互转。
