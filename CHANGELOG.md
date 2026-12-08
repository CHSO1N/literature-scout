# Changelog

## v4.0.0 (2026-12-08)

### 架构级 100× 性能与能力重构（零牺牲防幻觉铁律、完全向后兼容）
- **零转抄批量题录导入（`import-bib`）**：新增 `scripts/bib_importer.py`，纯标准库原生解析知网/万方/维普/NoteExpress/EndNote/Zotero 导出的 RIS、RefWorks、CNKI/万方 `.txt`、NoteExpress、BibTeX、CSV/TSV 与 JSON，自动去重、补全缺失字段、归档原始文件并以文件 SHA-256 写入 `verification_sources`，附带版本化内置核心期刊参考表（v2024.1）。彻底消灭视觉浏览器多轮点击与 LLM 抄写。
- **Magic-Bytes 嗅探与内容指纹扫漏**：`pipeline_common.sniff_file_format` 优先按文件头识别 `%PDF-`/`CAJ`/`DOCX`/`HTML`，原生兼容万方等平台落盘的无扩展名真 PDF；`register --scan-dir --content-match` 对 `pdf`/`download.pdf` 等无语义文件名自动读取前 2 页匹配台账（严防同名不同作者误认），支持一键批量下载归位。
- **多核原生 PDF 提取与 SQLite FTS5 单源索引**：默认推荐安装 `pymupdf`（消除 `fitz` 弃用告警，统一页码标签语义与 `pypdf` 一致）；`audit_pdf.py` 启用 `ProcessPoolExecutor` 跨文件并行提取并自动同步至 `03_工作底稿/text/corpus.sqlite`（FTS5 中英双语 2/3-gram 倒排索引 + 预计算 `norm_text`）；`title_score` 引入 3-gram 粗筛，`_extract_quote_context` 引入单遍 CJK 快速偏移映射（`normalize_with_offsets`）。
- **Evidence Dossier 预召回 ＋ Quote-First 自动锚定（`dossier` / `commit-card`）**：新增 `scripts/corpus_index.py`，按 `task_spec.json` 研究问题 BM25 编译 `<6KB` 高密阅读包；`commit-card` 让精读代理只需输出 `{claim, claim_type, quotes}`，程序 1ms 自动反填 `pdf_page`、`pdf_page_end`、`printed_page`、双 SHA-256 并自动生成隔离复核包，未逐字命中时返回全篇最接近原文片段供 1 步修正。
- **并发网络引擎、熔断器与 OA 级联**：`litscout.py` 全子命令懒加载（冷启动 127ms → ~25ms）；`search` 多源并发＋OpenAlex 额度熔断器＋`--save` 直写；`check-meta --verify-doi` 16 线程并发核验（优先 urllib 免每请求 fork curl）；`fetch --resolve-oa` 并发查询 Unpaywall/OpenAlex 自动补全免费合法全文链接。
- **百篇级科研情报能力（`snowball` / `query` / `stats`）**：新增本地共被引挖掘（自动跨中文全文提取高频共引《文献》发现缺失经典）与 OpenAlex 双向引文网滚雪球；新增毫秒级跨篇 FTS5 查证 `query` 与百篇全景统计 `stats`。
- **四维检索计划协议、综合星级模型与清单先行确认门禁**：`init` 自动在 `task_spec.json` 预置四轴 `search_plan`（精确核心词 / 上位顶刊词 / 原典比较词 / 引文雪球）、两层质量漏斗与常规 **20–25 篇**规模目标（离题 $R\le 1$ 硬门禁淘汰不凑数，确难凑足须写 `shortfall_note`）。引入**相关性×权威性几何加权综合评分**（`pipeline_common.compute_priority`：$S = R^{0.62} A^{0.38}$，支持 `A+/A/C/B/D/B-/E` 七档权威度），杜绝普及短文压过顶刊；新增 `litscout.py preview` 三档待确认清单视图，确立“先呈清单确认再下载”与“首选库遇验证暂停提示用户、绝不擅自切库”纪律。
- **并行工作流规范**：`SKILL.md` 与 `references/` 升级为“分级流式核心快车道 ＋ N 路并行短上下文 1-shot 精读 ＋ N 路并行物理隔离复核”范式（跨平台兼容）。

## v3.1.0 (2026-12-07)

### 数据安全与证据新鲜度
- 登记同名不同内容文件时默认分配新路径，不再静默覆盖；仅显式 `--replace` 允许替换，临时复制文件使用唯一名称。登记失败时保留原有有效记录。
- 下载路径分配同时避开登记记录与磁盘现存文件。
- 受验证据卡新增 `analysis_sha256`；Build 强制核对源 analysis、当前全文 SHA-256 与文本哈希。源卡删除/修改或全文替换后，旧 verified 卡自动隔离；`status` 区分 fresh 与 stale/孤立卡。

### 题录与页码硬校验
- 新增共享题录契约，贯通 `check-meta / fetch / register / audit / build`；`metadata_verified` 必须具有非空 `verification_sources`，并校验 ID、字段类型、星级、版本引用与循环。
- `check-meta --verify-doi` 实际比对 Crossref 题名、作者和年份（兼容线上优先年份）；冲突返回 1，请求失败返回 2。非法星级改为可读错误而非异常崩溃。
- PyMuPDF/pypdf 提取 PDF page labels；证据 `printed_page` 必须与实际页码标签一致，未知仍为 `null`。页码标签纳入文本哈希，提取格式升级后旧原生缓存自动重建，人工视觉转录仍受保护。

### 交付一致性与工程验收
- 身份或当前文件失效的人工摘要不再残留交付件，原文按内容哈希归档至 `03_工作底稿/manual_summaries/archive/`。
- 综合观察新增 `03_工作底稿/synthesis.json` 逐条绑定模式；`consensus` 至少两篇文献、`gap` 强制检索范围。旧 Markdown 兼容保留，但每个句子/条目均须含合法 claim。
- 下载报告存在失败项时 CLI 返回非 0；非 PDF 的 skim/locate 统一显示“非原版分页-段N”。
- 回归测试覆盖不覆盖、全文/源卡漂移、DOI 冲突、非法字段、印刷页码、失效摘要归档、结构化综合观察和 CLI 退出码。

### 打包与分发
- 新增 `install.sh`：一键克隆/更新仓库并在技能目录内创建 `.venv-litscout`、安装依赖；支持 `--in-place` 与 `LITSCOUT_SKILL_DIR` 指定技能目录。
- README 补充 git clone、ZIP 下载、技能目录放置、依赖安装、验证、更新与卸载说明。

## v3.0.0 (2026-12-07)

### 防幻觉与正确性修复（P0）
- **综合观察中文正则边界修复**：`build_matrix.py` 将 `\bR\d+-C\d+\b` 改为 ASCII 负向断言，彻底堵住紧邻汉字时漏检幻觉编号（如 `与R99相反`）的漏洞。
- **四件交付物 100% 同源**：`build_deliverables.py` 改为直接复用 `build_matrix.build()` 的严格重验结果，统一 `identity_status + file_status` 判定、补齐免费全文计数、过滤 `rejected` 与非首选版本，并全面改用原子写防止中断丢失人工速读段。
- **版本去重字段生效**：统一 `is_non_preferred_version()`，正式支持 `version_of`（同时兼容旧 `duplicate_of` / `is_preferred_version`）。
- **防同名不同作者误取**：`audit_pdf.py` 在 `expected_authors` 非空时要求标题匹配同时满足作者或 DOI 匹配，不再仅凭精确标题放行；`build_matrix.py` 拦截未转录的 `garbled/no_text` 文本层。
- **下载增量合并与健壮性**：`fetch_pdfs.py` 按 `paper_id` 合并写入 `download_report.json`（绝不覆盖 `register_pdf.py` 历史记录），修复 `unique_path` 撞名死循环，并将缺 `%%EOF` 截断归为可恢复异常以触发 `curl` 回退。
- **复核预检与退出码**：`validate_evidence.py --skeleton` 在引文错页/定位失败或引文过短（<8 字符）时拒写模板并返回非 0；`register_pdf.py` 修正退出码返回。

### Token 节省与执行效率升级（P1）
- **`SKILL.md` 瘦身 ~65%**：按渐进式披露清除与 `references/` 的 2–3 遍重复，显著降低多轮上下文常驻开销；同步删除 `ranking.md` 过时手写模板。
- **统一 CLI `scripts/litscout.py`**：新增 `init / status / check-meta / fetch / register / audit / read / validate / build` 一站式入口；`status` 用 ~20 行面板替代续跑时读取大 JSON。
- **`reading_pack.py` 重构**：收紧中英文标题正则（排除 `32.5%` 小数与参考文献噪声）、智能定位学位论文摘要页与结论页（跳过封面/致谢），新增 `--pages` 与 `--search` 精准切片读取及跨页 `--locate`。
- **批量校验与隔离复核上下文包**：`validate_evidence.py` 支持 `--batch` 目录模式，取消 `--skeleton` 向 stdout 倾倒大 JSON，并自动生成含引文前后 ±350 字原文的 `Rxx.review_pack.md` 防断章取义；支持相邻跨页引文 `pdf_page_end`。
- **提速与自动化**：`audit_pdf.py` 增加 `native` 文本增量缓存与可选 `pymupdf` 优先引擎；`fetch_pdfs.py` 支持跨域名并发与按域限流及 `--from-papers`；`register_pdf.py` 新增 `--scan-dir` 扫漏与 `--dedupe-dir` 安全去重。

### 学术实战工作流与多格式闭环升级
- **本机用户档案与权限先行（Auth-First）**：新增 `~/.literature-scout/profile.json`（`litscout.py profile`，支持 `LITSCOUT_PROFILE` 覆盖，自动剥离任何密码/Token/Cookie 键名），默认语言偏好 `zh_priority`（中文核心优先＋外文权威补充，可切 `zh_only / balanced / en_priority`）；开工前先确认机构入口并一次登录，实现“先拿权限、一次交付”。
- **多格式可读全文兜底与 CAJ 备读隔离**：新任务全文目录升级为 `02_全文文献/`（自动向后兼容旧 `02_全文PDF/`）。真 PDF 优先；PDF 不可得时支持纯标准库解析 HTML / MD / TXT / DOCX 并切分虚拟段落（矩阵与摘要强制明标 `非原版分页-段N`）；`.caj` 文件登记为 `caj_manual_only` 并在交付件单独暴露供 CAJViewer 人工阅读，绝不冒充 PDF 或混入自动矩阵。
- **实战 9 项精进**：
  1. `litscout.py search` 结构化检索 OpenAlex + Crossref（支持 `OPENALEX_API_KEY` 与共享额度耗尽自动降级 Crossref），自动落 `search_log.jsonl`，根治摘要式网页搜索张冠李戴；
  2. `litscout.py init-card` 从 `pdf_audit.json` 自动带入双 SHA-256 生成证据卡骨架，消除手抄 64 位哈希报错；
  3. `fetch_pdfs.py` 仅同域附加 `Referer` 并新增纯净 `curl` 第三级回退，修复 DSpace/ScholarWorks 跨站 Referer 与伪装 UA 触发的 403；`basic_pdf_check` 先判 HTML/CAJ 头再判最小体积；
  4. `audit_pdf.py` / `register_pdf.py` 支持 `alt_title` 与 `alt_authors` 双语标题作者核验；
  5. `reading_pack.py` 与 `validate_evidence.py` 自动折叠日文/中文古籍竖排 PDF 单字换行，同页 `--search` 重叠窗口自动合并，派生阅读件体积与 Token 消耗下降约 50%–85%；
  6. `validate_evidence.py --skeleton` 改为增量保留未改动 claim 的既有复核结论，仅重审新增/修改项；引文采用单条 ≥4 且整条合并 ≥8 字符双阈值；
  7. `build_deliverables.py` 对未获取全文篇目自动由题录字段生成结构化 `abstract_only` 信息卡，彻底消除空洞的“待撰写”；
  8. `litscout.py status` 区分 `oa 未尝试` 与 `oa 已失败`，不再对已失败链接死循环推荐 `fetch`。

### 架构精简、可移植性与测试（P2）
- 公共函数与常量收敛至 `pipeline_common.py`，消除 3 处重复定义；去除文档中特定私有宿主工具硬编码，提升跨 Agent 平台可移植性。
- 新增零外部网络依赖的自动化回归测试套件 `tests/test_pipeline.py`。

## v2.2.0 (2026-12-07)

- `build_matrix.py` 新增综合观察硬校验：非占位段必须绑定已核验 claim；claim ID 须属本次矩阵收录集合；裸 Rxx 须属台账；违例退出码 2 拒写矩阵与审计，原文件不动。
- `main()` 改为 `SystemExit(main())`，退出码真正生效。
- SKILL.md 第 7 步与 references/evidence.md 第 5 节同步写明该闸门。

## v2.1.0 (2026-12-07)

- 新增轻量模式（仅给定本地 PDF/URL 时跳过检索与多源下载）。
- 新增断点续跑协议与运行约定（cwd、scripts 绝对路径、venv 统一名）。
- 清单表格新增可参考性级别与阅读层级列；阅读指南同步。
- 效率上限：候选/台账/检索轮次/claim 数量上限；精读按索引跳页。
- 交付验收闭环：调星/增删/重排走台账＋重跑脚本，不手改交付 md。
- 铁律补充：引文保持原文字形，繁简不互转。

## v2.0.0 (2026-12-07)

- 目录契约三分离：01_交付成果 / 02_全文PDF / 03_工作底稿；交付四件含自动《阅读指南》。
- 多渠道 fallback 阶梯＋风控隔离转用户接管下载＋链接错配防御＋下载目录扫漏去重。
- 审计重跑非破坏：visual_manual 文本复用＋哈希原子回写；乱码字体标 garbled 转 review。
- 新增 reading_pack.py（skim/dump/index/--locate，控制符清洗仅派生件）。
- 新增 build_deliverables.py（表格清单/摘要/指南脚本生成，保留人工段落并规范化链接与首行）。
- validate_evidence 错页全篇定位提示＋--skeleton 隔离复核模板。
- fetch_pdfs 完整 Chrome UA、Content-Length 截断检测、401/403/429/5xx 回退 curl。
- 星级统一含空星；知网 helper 修正 tab.getAttribute＋限流隔离规则。

## v1.0.0 (2026-12-06)

- 初版五关卡管线：检索核验、下载、身份审计、分层阅读与证据卡、独立复核与矩阵生成。
