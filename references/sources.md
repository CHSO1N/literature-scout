# 检索源、权限先行与多格式获取手册

## 1. 用户档案与权限先行（Auth-First）

开工第 0 步先跑 `litscout.py profile` 检查本机档案（默认 `~/.literature-scout/profile.json`，沙箱无 `$HOME` 写权限时自动回退工作区 `.literature-scout/profile.json`，亦支持 `LITSCOUT_PROFILE` 环境变量覆盖；**严禁存储密码、Cookie 或 Token**）：

- **已有档案**：用一句话向用户复述“语言偏好／机构名称与入口／首选数据库”，确认无变更即开跑。
- **首次使用或切换用户**：一次性询问三项并跑 `litscout.py profile --set-lang ... --institution ... --portal ... --dbs ...` 持久化，供后续任务复用。
- **权限先行闭环**：只要选题涉及知网（CNKI）、万方、维普或外文订阅库，**在正式检索与下载前**先请用户通过本人机构图书馆门户（校内 IP / VPN / WebVPN / CARSI）在浏览器完成一次登录，运行 `litscout.py init <dir> --auth-confirmed` 将 `auth_confirmed` 设为 `true`，随后一气呵成完成“检索 → 核验 → 全文获取 → 审计 → 精读复核 → 一次性交付”，避免最后只交付零星公开文献。用户明确无机构权限时如实记录并走公开渠道，绝不绕过付费墙。

## 2. 语言偏好配比（`language_preference`）

| 模式 | 适用场景 | 目标台账参考配比 |
|---|---|---|
| `zh_priority`（默认） | 中国法、本土制度史、中文人文社科选题 | 约 70%–85% 中文核心期刊/学位论文 + 15%–30% 高权威外文/东洋学经典 |
| `zh_only` | 纯本土实务或用户明确只要中文文献 | 100% 中文文献 |
| `balanced` | 比较法、交叉学科、理论对话选题 | 中外文献约各占 40%–60% |
| `en_priority` | 国际前沿、自然科学或以英文为主的领域 | 外文文献为主，中文仅保留必要权威代表作 |

## 3. 题录发现与权威核验分离

把“发现候选”与“核验题录”严格分开：摘要式网页搜索只用于找线索，**禁止**凭网页摘要补全作者或卷期（实测摘要搜索易把同刊同卷相邻文章的作者张冠李戴）。

- **结构化外文/DOI 检索**：优先运行 `litscout.py search <dir> --query "..." [--source both] [--title-only]`（自动调 OpenAlex + Crossref、去重并把原始响应写入 `03_工作底稿/search_log.jsonl`；若配置了免费 `OPENALEX_API_KEY` 环境变量则自动带入请求头，未配置遇共享额度耗尽时自动回退 Crossref）。
- **批量 DOI 核对**：写完 `papers.json` 后运行 `litscout.py check-meta <dir> --verify-doi`。脚本比对题名、作者与年份（兼容线上优先年份）；冲突返回 1、请求失败返回 2，不得只凭日志将论文标为已核验。
- **核心题录必填核实项**：标题、第一作者、年份、出处、文献类型；卷期页码与收录级别核不实就填 `null` 并记入 `unverified_fields`。

## 4. 中文与外文渠道要点

- **中文渠道**：已登录机构浏览器下优先查知网（`CJFD` 期刊 / `CCJD` 辑刊 / `CDMD` 博硕）、万方、维普、人大复印报刊资料；公开渠道配合**国家哲学社会科学文献中心**（ncpssd.cn）、期刊官网过刊附件与高校机构知识库（IR）。法学专业库（北大法宝、威科先行等）按当前环境实际检索能力使用。
- **外文渠道**：OpenAlex、Crossref、HeinOnline / JSTOR / Westlaw（机构权限）、DOAJ、SSRN、arXiv、大学 ScholarWorks/IR。预印本须与正式发表版用 `version_of` 关联，矩阵不重复计数。

## 5. 多渠道与多格式 Fallback 阶梯（单库失败不得直接收尾）

按以下顺序尽力获取全文，每轮尝试写入 `access_note`：

1. **真 PDF 优先**：`litscout.py fetch <dir>` 并发增量下载 `oa_url`（内置 `urllib` → `curl` 浏览器头 → `curl` 纯净无跨站 Referer 三级回退，解决 DSpace/ScholarWorks 等机构库 403 拦截）；订阅库趁机构会话有效集中下载真 PDF。
2. **机构库互备**：知网 ↔ 万方 ↔ 维普 ↔ 人大复印 ↔ 国家哲社文献中心（学位论文须在知网 CDMD 与万方 D 库各查一次；辑刊查出版社/丛书平台）。
3. **可读全文版本兜底**（`allow_alt_formats=true` 时启用）：当平台不提供 PDF 或 PDF 下载受阻，但提供**网页全文阅读（HTML）、Markdown、TXT 或 DOCX** 时，保存完整正文文件并用 `litscout.py register <dir> --file Rxx=<路径>` 登记。`audit` 会用纯标准库提取正文并切分为虚拟段（`非原版分页-段N`），可正常进入证据卡与综述矩阵，且在交付件中自动明标“非原版分页，正式引用须另核原刊页码”。
4. **CAJ 人工备读兜底**：当知网等平台仅能取得 `.caj` 文件时，仍用 `register` 登记入 `02_全文文献/`（状态自动标为 `caj_manual_only`）。交付清单与摘要会单独列出 `[CAJ备读]` 供用户用 CAJViewer 阅读，但**绝不冒充 PDF、绝不进入自动核验矩阵**。
5. **文献传递/馆际互借**：确无电子全文时记录参考咨询联盟、CASHL 或馆际互借路径。

## 6. 实战防错与下载目录清理

- **风控熔断转用户接管**：浏览器遇验证码、滑块或触发风控隔离时立即停止自动点击，汇总一次请用户接管下载到本地目录后用 `register` 登记。
- **同名与链接错配防御**：登记 `official_url` 与下载前必须核对**作者＋年份＋出处**；`audit` 亦强制校验作者/DOI（含 `alt_title`/`alt_authors` 双语校验）。
- **扫漏与安全去重**：每轮浏览器下载后跑 `--scan-dir ~/Downloads` 扫漏（多格式识别，PDF 优先）；交付前跑 `--dedupe-dir ~/Downloads --apply` 仅清理与 `02_全文文献/` SHA-256 完全一致的重复副本。登记同名不同内容时默认分配新文件名，只有显式 `--replace` 才替换目标文件。
