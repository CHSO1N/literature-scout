# Changelog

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