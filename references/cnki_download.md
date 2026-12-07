# 知网机构下载可复用助手

本文件固化本轮实测跑通的内置浏览器（`omni_device_use` / gcu）下载流程，供后续任务复用，避免每次从零重建。浏览器 API 以当前环境已启用的 browser skill 为准；`browserId`、cookie、机构身份均按当次会话获取，不硬编码历史值。

## 前置

- 先读 browser-operator / browser-use SKILL.md，按其规范建立浏览器会话与 `tab` 绑定。
- 打开 `https://kns.cnki.net`，确认页面机构名（应显示你所在机构）。弹滑块/验证码 → 一次 `interaction_request_action(type=browserControl)` 请用户接管 → 复探。
- 外层 REPL 禁用 `let/const/var`，直接赋值；导航后数字索引失效，一律用 `locator`/`getByRole`。

## 数据库路由（dbcode）

| 类型 | dbcode | 说明 |
|---|---|---|
| 学术期刊 | `CJFD` | 默认 |
| 学术辑刊 | `CCJD` | 如《南京大学法律评论》；CJFD 查不到时换此库 |
| 学位论文 | `CDMD` | 硕士/博士论文 |

## 可复用助手（按当前 tab 绑定调整）

```javascript
// 检索：纯标题查询（“标题+作者”组合常返回空）。db 默认 CJFD。
searchDb = async function(q, db){
  await tab.goto('https://kns.cnki.net/kns8s/defaultResult/index?dbcode='+(db||'CJFD'));
  box = tab.locator('input[placeholder*="检索词"]');
  await tab.typeText(box, q, {mode:'replace', submit:true});
  await tab.waitForTimeout(2200);
  rows = await tab.readAll(tab.locator('table tr'),
    {fields:{title:{selector:'td a',field:'text'}, href:{selector:'td a',field:'href'}}, limit:8});
  return rows.elements.filter(e=>e.fields.title).map(e=>({title:e.fields.title, href:e.fields.href}));
};
search = async function(q){ return await searchDb(q, 'CJFD'); };

// 精确匹配优先；泛词 contains 易误取同名/近名文章，命中后仍须核对作者。
pickExact = function(rows, title){ return rows.find(r=>r.title.replace(/\s/g,'')===title.replace(/\s/g,'')); };
pickContains = function(rows, phrase){ return rows.find(r=>r.title.includes(phrase)); };

// 进文章页取“PDF下载”直链（结果页“下载”是 CAJ，不可用）。
grab = async function(abstractUrl, fname){
  await tab.goto(abstractUrl);
  await tab.waitForTimeout(1200);
  link = tab.getByRole('link', {name:'PDF下载', exact:true});
  href = await tab.getAttribute(link, 'href');   // getAttribute 是 tab 方法，link.getAttribute 会 TypeError
  if(!href) return {status:'no_pdf_button'};
  f = await tab.download(href, {filename:fname});
  return {status:'downloaded', bytes:f.bytes, path:f.path, realname:f.filename};
};

// 一步：检索→选题→下载。phrase 用于 contains，务必随后核对 realname/作者。
doPaper = async function(q, phrase, fname, db){
  rows = await searchDb(q, db);
  m = pickExact(rows, phrase) || pickContains(rows, phrase);
  return m ? await grab(m.href, fname) : {status:'no_match', titles:rows.map(x=>x.title)};
};
```

## 验收与陷阱

- **CAJ≠PDF**：真 CAJ 头 `c8 00…COMPRESSTEXT`；真 PDF 头 `%PDF`。下载后校验文件头，CAJ/HTML/截断弃用。
- **同名/泛词误取**：`pickContains` 用泛词会误取他人文章；命中后核对文章页作者与台账一致，误取立即删错文件、精确匹配重下。
- **落盘**：`tab.download` 落到本机下载目录（真实文件名）；随后用 `register_pdf.py --file Rxx=<路径>` 登记进同一管线。
- **题录待核**：`metadata_status` 非 `metadata_verified` 时 `register_pdf.py` 如实拒收；文件可保留但不得入核心矩阵，先核出处/年份。
- 节奏：每库少量、篇间停顿（≥20s）；单会话下载≤8 篇即主动停止换批次，避免触发风控。
- **长标题零命中**：带副标题的长查询常返回空；改用主标题或短词（≤12 字）检索，再精确匹配。
- **风控隔离**：tab 一旦 `RESOURCE_QUARANTINED`，禁止再对该 tab 调用任何方法；新开 tab 重试一次，仍隔离则整批停止、记待获取，不纠缠。
- **会话票据失效**：article/abstract 与 bar/download 直链含会话票据，跨会话不可复用；重跑须重新检索取新链接。
- 失败先记录继续，最后汇总；不得为凑数逐篇打断用户。