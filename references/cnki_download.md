# 知网 / 万方 / 维普机构批量导出与高效获取协议

本文件沉淀中文订阅库高效率、低风控、零转抄的获取纪律。实际浏览器操作以当前运行环境能力为准；**严禁让视觉浏览器走几十步逐页翻阅并用 LLM 逐条抄写题录**。

## 黄金提速原则（消灭 `O(T²)` 浏览器回合膨胀）

1. **批量题录导出优先（10 秒抵 45 分钟）**：检索出结果后，将每页显示条数调至 `50`，直接点击页面自带的 **“批量勾选 → 导出题录（RefWorks / RIS / NoteExpress / CNKI）”** 下载到本地，再跑 `litscout.py import-bib <dir> <导出文件>` 0.05 秒完成完整字段（含页码/DOI/摘要）解析入库。
2. **批量 PDF 下载 ＋ 内容自动归位**：优先只勾选需要深读的 **★★★★☆+ 核心篇目（6–20 篇）** 使用平台自带“批量下载”，落盘后无论文件名是否为无后缀 `pdf` / `pdf (1)`，直接跑 `litscout.py register <dir> --scan-dir <下载目录> --content-match --auto-register` 一键按 magic bytes＋首页正文自动匹配归位。
3. **单回合批采约束**：若必须由浏览器读取页面列表，限定单次搜索在 **2–3 个浏览器回合内**用 1 段 JS 一次提完 50 条并直接输出结构化 JSON，严禁反复切 3 种排序导致上下文滚雪球膨胀。

## 数据库路由（`dbcode`）

| 文献类型 | `dbcode` | 说明 |
|---|---|---|
| 学术期刊 | `CJFD` | 默认 |
| 学术辑刊 | `CCJD` | 如《南京大学法律评论》；CJFD 查不到时切换 |
| 学位论文 | `CDMD` | 博士/硕士学位论文 |

## 核心操作规程

1. **机构身份与人机验证协作（不擅自切库）**：打开 `https://kns.cnki.net`，页面显示所在机构名即具备当次权限；AI 严禁自动解决或绕过滑块/验证码。一旦弹滑块/验证码/统一认证，**必须暂停并提示用户在浏览器协助完成验证**（建议顺手登录个人账号或直接检索停在结果页，可显著减少后续再次弹窗），**严禁未经用户同意直接放弃知网切去其他库**；仅在用户明确同意换库时才切至万方/维普。
2. **检索词策略**：
   - 用**纯标题**或主标题短词（≤12 字）检索；“标题＋作者”组合或带长副标题常返回 0 命中。
   - 命中结果页后必须**逐条核对作者与年份**（防同名不同作者误取），再进入文章详情页。
3. **取真 PDF 优先，可读版/CAJ 分级兜底**：
   - 结果页的“下载”直链常返回 **CAJ**（文件头 `CAJ` 或 `c8 00…COMPRESSTEXT`），改 `.pdf` 后缀也无效。
   - 优先进入文章详情页，点击独立的 **“PDF下载”** 按钮获取真 PDF（`%PDF-`）。
   - 若该篇在知网支持 **HTML 在线阅读** 但 PDF 受限，可将完整在线阅读正文保存为 `.html` 后用 `register` 登记（自动按 `HTML 非原版分页-段N` 审计与引用）。
   - 若该篇为早期文献**仅提供 CAJ 下载**，保留 `.caj` 后缀并用 `register` 登记：脚本会自动识别并归入 `caj_manual_only`（存入 `02_全文文献/` 供用户用 CAJViewer 阅读，不冒充 PDF、不进自动矩阵）。
4. **限流与风控熔断**：
   - 篇间停顿 **≥20 秒**；单会话下载 **≤8 篇** 主动停批换会话。
   - 页面/tab 一旦触发风控隔离或持续下载失败，立即停止对该 tab 的任何调用；最多新开一次 tab 试探，仍隔离则**整批停止**或请用户接管手动点击下载，不逐篇打断、不反复纠缠。
   - 文章详情页与下载直链含会话票据，跨会话不可复用，重跑须重新检索。
5. **登记与扫漏**：下载落本机下载目录后，用 `litscout.py register <dir> --file Rxx=<路径>` 登记（题录未 `metadata_verified` 时脚本拒收）；批次结束后用 `--scan-dir` 查漏、交付前用 `--dedupe-dir --apply` 清理重复原件。

---

## 附录：浏览器 REPL 参考适配器（可选）

若当前环境提供基于 `tab` 对象的 JS 浏览器 REPL（如 `tab.goto` / `tab.locator` / `tab.getByRole` / `tab.getAttribute` / `tab.download`），可按以下模式复用（外层 REPL 避免重复声明 `let/const/var`，导航后勿复用数字元素序号）：

```javascript
searchDb = async function(q, db) {
  await tab.goto('https://kns.cnki.net/kns8s/defaultResult/index?dbcode=' + (db || 'CJFD'));
  box = tab.locator('input[placeholder*="检索词"]');
  await tab.typeText(box, q, {mode: 'replace', submit: true});
  await tab.waitForTimeout(2200);
  rows = await tab.readAll(tab.locator('table tr'),
    {fields: {title: {selector: 'td a', field: 'text'}, href: {selector: 'td a', field: 'href'}}, limit: 8});
  return rows.elements.filter(e => e.fields.title).map(e => ({title: e.fields.title, href: e.fields.href}));
};

pickExact = function(rows, title) {
  return rows.find(r => r.title.replace(/\s/g, '') === title.replace(/\s/g, ''));
};

grabPdf = async function(abstractUrl, fname) {
  await tab.goto(abstractUrl);
  await tab.waitForTimeout(1200);
  link = tab.getByRole('link', {name: 'PDF下载', exact: true});
  href = await tab.getAttribute(link, 'href');
  if (!href) return {status: 'no_pdf_button'};
  f = await tab.download(href, {filename: fname});
  return {status: 'downloaded', bytes: f.bytes, path: f.path, realname: f.filename};
};
```
