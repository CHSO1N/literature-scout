# 评分标准与 `papers.json` 契约

## 维度一：相关度（★1–5）

依据标题、摘要、关键词与 `task_spec.json` 的匹配判定，每篇须写 `relevance_reason`：

- `★★★★★`（5）：直接研究同一核心问题，为核心对话文献。
- `★★★★☆`（4）：紧密相关的子问题或同领域不同切入角度。
- `★★★☆☆`（3）：方法、材料或背景可迁移借鉴。
- `★★☆☆☆`（2）：弱相关，扩展阅读。
- `★☆☆☆☆`（1）：仅关键词重叠，原则上不纳入目标清单。

取得 PDF 后须用摘要、引言与结论复核星级；调星时保留原星级与依据，不得为美化清单而虚高打星。

## 维度二：可参考性级别（A–E）

- **A 权威期刊/顶会**：中文 CSSCI/CLSCI/北大核心，英文 SCI/SSCI 分区期刊、CCF-A 类会议等。
- **B 普通期刊/一般会议**：有同行评审但影响力一般。
- **C 博士论文**：体系完整、综述详尽，适用于框架与研究史。
- **D 硕士论文**：材料或实现细节具体，重要观点须回溯原始文献。
- **E 预印本/工作论文**：前沿但未经同行评审，须核实是否已有正式发表版。

级别依据须记录来源与核验日期；核不实写“待核实”，禁止虚构核心期刊/分区身份。

## 排序、编号与版本去重

- 默认排序：相关度降序 → 级别 `A→E` → 年份降序 → 编号自然序。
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
