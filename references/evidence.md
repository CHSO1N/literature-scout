# 证据卡、独立复核与矩阵规则

## 1. 证据卡的作用

证据卡是文献事实进入矩阵的唯一入口。自然语言速读摘要用于阅读，不可直接作为矩阵数据源。每张卡绑定 `paper_id`、PDF SHA-256、逐页文本 SHA-256 和阅读覆盖。

## 2. analysis/Rxx.analysis.json 结构

```json
{
  "paper_id": "R01",
  "pdf_sha256": "与 pdf_audit.json 一致",
  "text_sha256": "与 Rxx.pages.json 一致",
  "coverage": "targeted_fulltext",
  "claims": [
    {
      "claim_id": "R01-C01",
      "claim_type": "author_claim",
      "claim": "作者认为……",
      "evidence": [
        {
          "pdf_page": 8,
          "printed_page": "132",
          "quote": "支持该结论的逐字原文"
        }
      ]
    },
    {
      "claim_id": "R01-C02",
      "claim_type": "others_view",
      "claim": "作者转述并批判某观点……",
      "original_source": "原文注明的人名与文献；未写明则留空",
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

`claim_type` 仅允许：

- `author_claim`：作者自己的主张或结论。
- `others_view`：作者引用、转述或批判的他人观点，不能归为作者自持。
- `reviewer_inference`：阅读者推断；原则上放在 `topic_relevance`，不得冒充文献事实。

`relation_type` 仅允许 `support / challenge / method / material / background / gap / none`。没有固定中心论点时，不使用 `support/challenge` 描述“支持我方/反对我方”，改为说明与研究问题的关系。

每条 claim 至少一条非空引文。引文必须逐字来自指定 `pdf_page`；脚本只做空白、连字符换行等保守规范化，不允许语义近似替代。`printed_page` 未知用 `null`。直接引语和转述必须区分。

## 3. 阅读覆盖

- `abstract_only`：初筛；不能生成全文局限、共识、分歧或研究缺口。
- `structured_skim`：生成速读摘要；默认不进入核心矩阵。
- `targeted_fulltext`：全文处理并精读相关章节；核心矩阵默认仅接受这一级。

扫描件、乱码或提取不完整时，先 OCR/视觉阅读并补齐可定位文本；无法定位就标限制，不得凭印象填写引文。

## 4. 独立语义复核

复核者处于新的独立上下文，只收到基本题录、待核 claim 和对应原文片段，不接收撰写者的论证过程，也不依赖模型记忆补背景。

`reviews/Rxx.review.json`：

```json
{
  "paper_id": "R01",
  "review_mode": "isolated",
  "reviews": [
    {
      "claim_id": "R01-C01",
      "claim_sha256": "validate_evidence.py 显示的哈希",
      "result": "supported",
      "note": "原文直接支持该限定范围内的结论"
    }
  ]
}
```

结果仅允许 `supported / contradicted / insufficient / unclear`。只有 `supported` 通过。claim 文字、类型或证据改变后必须重新计算哈希并复核，不能沿用旧结论。

可用以下命令只计算哈希和检查结构，再生成复核输入：

```bash
python3 scripts/validate_evidence.py 03_工作底稿/analysis/Rxx.analysis.json 03_工作底稿/text/Rxx.pages.json
```

一键生成隔离复核模板（哈希预填，复核者只填 result/note，省去手写哈希脚本）：

```bash
python3 scripts/validate_evidence.py 03_工作底稿/analysis/Rxx.analysis.json 03_工作底稿/text/Rxx.pages.json \
  --skeleton 03_工作底稿/reviews/Rxx.review.json
```

引文错页时校验器全篇搜索并提示实际页码；亦可用 `scripts/reading_pack.py --text-dir text --paper Rxx --locate "引文"` 定位，避免靠行偏移猜页码反复返工。

## 5. 矩阵准入

`validate_evidence.py` 自动检查：

- paper、PDF 和文本哈希是否一致；
- claim ID 是否唯一且属于该论文；
- 引文是否存在于指定页；
- 阅读覆盖是否达到核心矩阵要求；
- 独立复核是否存在、哈希是否匹配、结果是否支持；
- 选题价值与局限是否引用有效 claim。

`build_matrix.py` 再交叉检查 `pdf_audit.json`：只有 `identity_status=verified`、PDF/文本哈希一致的证据卡进入矩阵。失败原因写入 `matrix_audit.json`，不得静默丢弃。

重跑时保留的人工"综合观察（推断）"段受硬校验：非占位内容必须绑定至少一个已核验 claim；段内每个 claim ID 必须属于本次矩阵收录集合，每个裸 Rxx 必须存在于台账；违例时脚本以退出码 2 拒写矩阵与审计，原文件保持不动。修正引用后重跑，不得绕过校验手写矩阵。

## 6. 聚合规则

- 矩阵每行的事实都来自已核验 claim，并显示 claim ID；无证据写“未核实”。
- “对选题的价值”单独标为 AI 推断，只能引用已核验 claim，不生成新的文献事实。
- “共识”至少需要两项独立研究明确支持同一命题，且不是简单重复引用同一来源；样本不足时不输出共识。
- “分歧”必须针对同一命题，并核对问题、法域、时间、概念定义和方法是否可比；不能仅因措辞不同就判争议。
- “通说/少数说”不得根据本次样本次数直接认定，除非有已核验的权威文献明确如此评价。
- 研究缺口默认写“在本次检索范围和样本内尚未发现……”，并附检索日期、数据库、检索式和纳排标准。
- 不把“本次没检索到”改写为“国内尚无研究”“学界从未讨论”。
- 预印本、会议版和期刊版关联后只作为一项研究参与共识计数。
- 聚合性判断仍是 AI 推断，应与单篇文献事实分区，并给出来源 claim ID。

推荐矩阵列：

```text
编号｜核心主张（claim IDs）｜他人观点/争议（claim IDs）｜方法与材料（claim IDs）｜对选题的价值（AI 推断）｜阅读覆盖与限制
```

矩阵后附“综合观察（推断）”和“本次样本边界”，不得把综合观察写成无需证据的确定事实。
