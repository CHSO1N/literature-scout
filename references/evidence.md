# 证据卡、隔离复核与矩阵聚合规则

内容：1. 证据卡结构；2. 预检与隔离复核；3. 同源准入与综合观察；4. 矩阵列与聚合规则。

## 1. Dossier 预召回与 Quote-First 自动锚定建卡（首选）

证据卡（`03_工作底稿/analysis/Rxx.analysis.json`）是文献事实进入矩阵与深读摘要的唯一入口，绑定 `paper_id`、`pdf_sha256`、`text_sha256` 与 `coverage`。

**推荐 v4.0 一体化流程（免手抄哈希、免多轮 `--locate` 试错、错误打回率为 0）**：
1. 运行 `litscout.py dossier <dir>` 为全部 ★★★★☆+ 已核验篇目编译紧凑 `< 6KB` **Evidence Dossier**（基于 `task_spec.json` 的研究问题，经 SQLite FTS5 BM25 自动召回 Top-K 高相关原文段落＋标题树＋摘要/结论）。
2. 精读代理（支持多篇并行短上下文 1-shot 扇出）只需输出极简语义负载 JSON（无需填写 `pdf_page`、`printed_page` 或双 SHA-256）：
   ```json
   {
     "paper_id": "R01",
     "claims": [
       {
         "claim_type": "author_claim",
         "claim": "作者认为……",
         "quotes": ["支持该结论的逐字原文（保持原字形，≥8 字）"]
       }
     ],
     "topic_relevance": [{"relation_type": "method", "content": "可用于……", "based_on_claims": ["R01-C01"]}],
     "limitations": [{"content": "样本仅覆盖……", "based_on_claims": ["R01-C01"]}]
   }
   ```
3. 运行 `litscout.py commit-card <dir> --input card.json`：脚本在 1ms 内利用预规范化索引自动定位单页或相邻跨页引文，自动反填 `pdf_page`、`pdf_page_end`、`printed_page`（直接取自 PDF page label）、`pdf_sha256`、`text_sha256`、`claim_id`，并自动运行预检生成 `reviews/Rxx.review.json` 与 `reviews/Rxx.review_pack.md`；若任一引文未能逐字命中，立刻拒写并返回全篇最接近的原文片段供 1 步纠正。
4. 传统 `litscout.py init-card <dir> R01` 仍完整保留以向后兼容。完整证据卡落盘格式如下：

```json
{
  "paper_id": "R01",
  "pdf_sha256": "与 pdf_audit.json 一致",
  "text_sha256": "与 R01.pages.json 一致",
  "coverage": "targeted_fulltext",
  "claims": [
    {
      "claim_id": "R01-C01",
      "claim_type": "author_claim",
      "claim": "作者认为……",
      "evidence": [
        {
          "pdf_page": 8,
          "pdf_page_end": null,
          "printed_page": "132",
          "quote": "支持该结论的逐字原文（规范化后不少于 8 个字符）"
        }
      ]
    },
    {
      "claim_id": "R01-C02",
      "claim_type": "others_view",
      "claim": "作者转述并评析某观点……",
      "original_source": "原文注明的人名与文献；未写明留空",
      "evidence": [
        {"pdf_page": 9, "printed_page": null, "quote": "……"}
      ]
    }
  ],
  "topic_relevance": [
    {
      "relation_type": "method",
      "content": "可借鉴其……用于第二章……",
      "based_on_claims": ["R01-C01"]
    }
  ],
  "limitations": [
    {
      "content": "样本仅覆盖……",
      "based_on_claims": ["R01-C01"]
    }
  ]
}
```

- `claim_type` 仅允许：`author_claim`（作者自持）/ `others_view`（作者引用或批判的他人观点）/ `reviewer_inference`（仅作推断，不得进入文献事实列）。
- `relation_type` 仅允许：`support` / `challenge` / `method` / `material` / `background` / `gap` / `none`。无预设立场时避免滥用 `support/challenge`。
- **引文规则**：每条 claim 至少一条非空逐字原文，单条引文规范化后 ≥4 字符且整条 claim 合并引文 ≥8 字符（兼顾古籍/缺字拆段与防敷衍短词）；保持原文字形（繁简不互转）。若核心句子恰好跨连续两页，可填写 `pdf_page_end`（须为 `pdf_page + 1`）。`printed_page` 未知填 `null`；若填写，必须与 `pages.json` 中对应 PDF page label 完全一致（跨页用范围，连字符 `-/–/—` 等价），否则预检和 Build 均拒绝。
- **阅读覆盖与非 PDF 可读版标注**：`abstract_only` 仅用于初筛；`structured_skim` 仅用于速读摘要；核心矩阵默认仅接受 `targeted_fulltext`。乱码/扫描件须先完成 `text_source=visual_manual` 转录并重跑 `audit`。若原文为 HTML/MD/TXT/DOCX 可读版（`pagination_type == "virtual_section"`），`pdf_page` 填写 `Rxx.pages.json` 中的虚拟段序号，矩阵与摘要会自动渲染为 `HTML 非原版分页-段N` 并附注“正式引用页码须另核原刊”；`caj_manual_only` 文件禁止建卡入矩阵。

## 2. 预检与增量隔离语义复核

1. **批量预检并增量生成复核模板＋上下文包**：
   ```bash
   litscout.py validate <dir> --skeleton [--paper R01]
   ```
   - 脚本先校验全部哈希、引文长度与逐字页码/段号定位（错页自动提示单页或跨页实际位置）。**有任何预检错误直接拒写模板并返回非 0**，防止浪费复核 token。
   - **增量保留机制**：若 `reviews/Rxx.review.json` 已存在，`(claim_id, claim_sha256)` 未变且已有复核结论的条目会**自动保留**，仅将新增或修改过的 claim 重置为 `result: null`；同时 `Rxx.review_pack.md` 只为待核条目展开 **±350 字原文上下文**（竖排单字换行自动折叠）。
2. **并行物理隔离执行**：在独立上下文中**仅提供** `Rxx.review_pack.md` 与 `Rxx.review.json`，禁止传入撰写者推理过程或依赖记忆补背景。宿主支持并行 subagent / workflow 时，对 N 篇已生成复核包的文献**并行扇出 N 个全新干净上下文的独立复核者**同时完成判决，将复核墙钟时间从 $O(N)$ 压至 $O(1)$。复核者仅填写 `result`（`supported / contradicted / insufficient / unclear`）与 `note`。
3. **验收落盘**：
   ```bash
   litscout.py validate <dir> [--paper R01]
   ```
   仅 `supported` 且 `claim_sha256` 匹配、引文定位通过的 claim 标记 `passed`。修改 claim 文字、类型或引文后哈希自动变化，必须重新复核。

## 3. 同源准入与综合观察硬校验

运行 `litscout.py build <dir>` 时，`build_matrix.py` 与 `build_deliverables.py` 共享同一套严格重算闸门（`verify_again`）：

- 校验 `metadata_status == metadata_verified` 及 `verification_sources`、非重复版本（`version_of` / `duplicate_of`）、全文 `identity_status == verified` 且 `file_status == valid`、非未转录的 `garbled/no_text`、当前全文 SHA-256、源 analysis 哈希、文本哈希、`coverage == targeted_fulltext`、`review_mode == isolated`、每条 claim 哈希、印刷页码与引文可重定位。
- 失败原因写入 `03_工作底稿/matrix_audit.json`，四件交付物数字 100% 一致。
- **综合观察优先结构化**：在 `03_工作底稿/synthesis.json` 逐条填写，而不是直接改交付 Markdown：

  ```json
  {
    "observations": [{
      "observation_type": "comparison",
      "content": "两项研究在……方面可比较",
      "based_on_claims": ["R01-C01", "R02-C03"],
      "scope": "本次检索样本与法域"
    }]
  }
  ```

  `observation_type` 可选 `consensus/disagreement/gap/comparison/other`；`consensus` 至少绑定两篇文献，`gap` 必须填 `scope`。为兼容旧任务，仍可保留矩阵中的人工段，但**每个句子/条目都必须含合法 claim ID**，不能只靠段内任意一个编号为整段背书。
- 段内每个 `Rxx-Cyy` 必须属于本次矩阵收录集合，每个裸 `Rxx` 必须存在于台账；任一违例以退出码 `2` 拒写交付件与审计，原文件不动。

## 4. 矩阵列与聚合规则

脚本生成的单篇证据矩阵固定为 4 列，后附“原文证据索引”、“综合观察（推断）”与“未进入矩阵的记录”：

```text
编号｜文献事实（已核验）｜对选题的价值（AI 推断）｜覆盖与限制
```

撰写“综合观察（推断）”时严守以下规则：
- **共识**：至少两项独立研究明确支持同一命题，非转引同一来源；单篇不推共识；关联版本（`version_of`）只计一项研究。
- **分歧**：须核对问题、法域、时间、概念定义与方法可比，不因措辞不同轻判分歧。
- **通说/少数说**：不得凭样本频次自行认定，除非有已核验权威文献明言。
- **研究缺口**：默认写“在本次检索范围和样本内尚未发现……”，附检索日期、数据库与纳排边界，禁写“学界尚无研究”。
- **分区绑定**：聚合观察均属 AI 推断，每条须绑定具体已核验 `Rxx-Cyy`。
