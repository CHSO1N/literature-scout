# 评分标准（相关性×权威性综合模型）与 `papers.json` 契约

## 维度一：相关度 $R$（1–5 分，`relevance_score`）

依据标题、摘要、关键词与 `task_spec.json` 研究问题的匹配度判定，每篇须写 `relevance_reason`：

- **5 分**：直接研究同一核心问题，为核心对话文献。
- **4 分**：紧密相关的子问题、核心机理或同领域不同切入角度。
- **3 分**：方法、史料、前后演变或背景可迁移借鉴。
- **2 分**：弱相关，扩展阅读。
- **1 分**：离题或仅关键词字面重叠，**硬门禁淘汰，绝不为了凑足 20 篇而计入**。

取得全文后须用摘要、引言与结论复核相关度；调分时保留依据，不得为美化清单而虚高打分。

## 维度二：可参考性权威级别 $A$（`authority_level`）

| 级别 | 权威分值 | 适用范围 |
|---|---:|---|
| **A+** | **5.0** | 顶级权威期刊（如中文 CLSCI / 顶级 CSSCI《中国社会科学》《法学研究》《历史研究》《北京大学学报》等；英文 SSCI/SCI Q1 顶刊、领域公认奠基专著） |
| **A** | **4.5** | 一般核心期刊（CSSCI / 北大核心 / 核心学术辑刊 / 一般 SSCI / SCI） |
| **C** | **3.8** | 博士学位论文（体系完整、综述详尽，人文社科中显著高于普通短评） |
| **B** | **2.5** | 普通同行评审期刊（AMI / 一般大学学报 / 专业实务刊） |
| **D** | **2.5** | 硕士学位论文（材料或细节具体，重要观点须回溯原始文献） |
| **B-** | **1.8** | 1–3 页普及性法制/科普杂志或无规范学术注释短评 |
| **E** | **1.8** | 预印本 / 工作论文（未经同行评审，须核实是否已有正式发表版） |

级别依据须记录来源与核验日期；核不实写“待核实”（计算综合分时按保守默认 `2.5` 处理），禁止虚构核心期刊/分区身份。

## 综合推荐分、星级与三档清单（杜绝低质标题党压过顶刊）

为防止“2 页普及短文靠标题直白压过顶级核心期刊”，同时防止“离题顶刊混入清单”，采用**相关性硬门禁＋几何加权综合评分**（`pipeline_common.compute_priority` 确定性计算）：

$$S = \begin{cases} 0 & (R \le 1\text{，离题硬淘汰}) \\ R^{0.62} \times A^{0.38} & (R \ge 2) \end{cases}$$

- **综合星级映射**：`S ≥ 4.35 → ★★★★★` ｜ `3.80 ≤ S < 4.35 → ★★★★☆` ｜ `3.10 ≤ S < 3.80 → ★★★☆☆` ｜ `2.00 ≤ S < 3.10 → ★★☆☆☆` ｜ `< 2.00 → ★☆☆☆☆`。
- **目标规模与缺口说明**：常规目标保证 **20–25 篇**高质量强相关有效台账；严禁为凑数拉入 $R \le 1$ 离题文献。若选题极窄实在凑不够 20 篇，必须在 `task_spec.json` 的 `search_plan.shortfall_note` 如实写明原因与检索边界，`preview` 与《文献排序清单》将自动展示该说明。
- **三档确认清单（`litscout.py preview`）**：
  1. **第一档（核心骨架推荐优先下载精读）**：综合星级 ≥ 4★（A+/A/C 核心与高分切题文献优先）；
  2. **第二档（直接切题补充）**：相关度 $R \ge 4$ 但综合分低于 3.80（如 B-/D 级直接切题专论，按需对照）；
  3. **第三档（全景背景与纵深对照）**：保留题录与摘要即可。

## 排序、编号与版本去重

- 默认排序：综合分 $S$ 降序 → 综合星级降序 → 相关度 $R$ 降序 → 年份降序 → 编号自然序。
- 向下兼容：旧任务 `papers.json` 若仅有 `relevance_stars` 而无 `relevance_score`，自动以 `relevance_stars` 作为 $R$ 参与综合计算。
- `Rxx` 为首次分配的稳定 ID；调星只改变清单与摘要中的呈现顺序，绝不重命名 PDF、证据卡或 claim。
- 同篇论文的预印本/会议版/期刊版通过 `version_of` 指向首选正式版（如 `"version_of": "R01"`）；所有脚本自动排除非首选版本，避免重复下载与重复计数。
- 《文献排序清单》《文献摘要》《阅读指南》由 `litscout.py build`（底层 `build_deliverables.py`）与矩阵同源确定性生成，**禁止手写整份清单或手改交付 Markdown**；速读/仅摘要卡的人工段落按 `### Rxx` 分节保留，但身份或当前文件失效时自动移出交付件并归档到 `03_工作底稿/manual_summaries/archive/`。

## `papers.json` 字段契约

```json
{
  "topic": "用户选题",
  "papers": [
    {
      "paper_id": "R01",
      "title": "经核验的标题",
      "alt_title": "英文/日文双语对照副题名（可选，供跨语种全文身份匹配）",
      "authors": ["第一作者"],
      "alt_authors": ["First Author Pinyin/English（可选，供英文版首页匹配）"],
      "year": 2024,
      "venue": "正式出处（期刊/学位授予单位）",
      "pages": "132-148",
      "document_type": "article",
      "abstract": "数据库核实的原始摘要（可选，未获取全文时供自动生成摘要卡）",
      "doi": null,
      "official_url": "https://...",
      "oa_url": null,
      "metadata_status": "metadata_verified",
      "verification_sources": ["https://...（metadata_verified 必填；权威 URL 或记录 ID）"],
      "unverified_fields": ["pages"],
      "version_of": null,
      "relevance_stars": 5,
      "relevance_reason": "直接研究……",
      "authority_level": "A",
      "authority_basis": "来源＋核验日期",
      "reference_use": "用于第二章……",
      "access_note": "公开全文或机构获取路径"
    }
  ]
}
```

- `metadata_status` 仅允许：`candidate` / `partially_verified` / `metadata_verified` / `rejected`。
- `document_type` 建议值：`article` / `dissertation` / `masters_thesis` / `doctoral_thesis` / `book_chapter` / `preprint` / `conference`。
- `pages`、卷期等未知字段填 `null` 并在 `unverified_fields` 标明，禁止猜测补齐。
- 写完或修改 `papers.json` 后运行 `litscout.py check-meta <dir>` 校验契约；`metadata_verified` 必须有非空 `verification_sources`。加 `--verify-doi` 时会比对 Crossref 题名、作者与年份（兼容线上优先年份），冲突返回 1，请求失败返回 2，不得只看日志放行。

## 未深读篇目的摘要卡规则（零“待撰写”占位）

在 `01_交付成果/文献摘要.md` 中：
- **深读卡**（`targeted_fulltext`）：由通过矩阵级复验的受验证据卡自动生成。
- **速读/仅摘要/CAJ 备读卡**：若尚未人工撰写速读段，`build_deliverables.py` 会直接依据 `papers.json` 中的 `abstract`、`relevance_reason`、`reference_use`、`access_note`、`unverified_fields` 自动生成结构化信息卡（如实标明 `abstract_only` 或 `CAJ 备读`，绝不残留空洞的“待撰写”）；人工速读段仅在身份与当前文件仍有效时按 `### Rxx` 保留并刷新链接，失效内容自动归档，不得继续作为交付事实。
