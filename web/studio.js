/* Project-wide controls, isolated from the board's background redraws. */
window.openStudio = async function ({initial, slug, card, api, esc, demo, refresh, openCard, evidence}) {
  const dialog = document.createElement("dialog");
  dialog.className = "studio";
  document.body.append(dialog);
  dialog.addEventListener("close", () => dialog.remove());
  dialog.showModal();
  const base = "/api/boards/" + encodeURIComponent(slug);
  const id = card?.id || "";
  const url = base + "/studio";
  const get = suffix => api(url + "?card=" + encodeURIComponent(id) + suffix);
  const q = selector => dialog.querySelector(selector);
  const percent = (a,b) => b ? Math.round(100*a/b) + "%" : "—";
  const pretty = value => JSON.stringify(value,null,2);
  const btn = (key,title,main=false) => `<button type="button" class="btn ${main?"btn-primary":"btn-subtle"}" data-op="${key}">${title}</button>`;
  const options = items => items.map(x=>`<option value="${esc(x)}">${esc(x)}</option>`).join("");
  const panel = (name,body) => `<section><h3>${name}</h3>${body}</section>`;
  const labels = {choice:"等待人工选案",waiting:"等待依赖",running:"执行中",question:"待回复",passed:"通过",failed:"阻塞",cancelled:"已停止"};
  let tab = initial || (id ? "任务" : "项目"), d, detail, busy = false, dirty = false;
  function error(e) {
    const box = q(".studio-error");
    if (box) box.textContent = e.message;
    else dialog.textContent = e.message + "（按 Esc 关闭）";
  }
  async function reload(space=false,background=false) {
    const [next,item] = await Promise.all([get(space?"&space=1":""),id?api(base+"/issues/"+encodeURIComponent(id)):null]);
    if(background&&(busy||dirty||tab!=="任务"||next.revision<d.revision))return;
    d=next; detail=item?.issue; dirty=false;
    const top=q("main")?.scrollTop||0;
    draw();q("main").scrollTop=top;
  }
  function metrics(t) {
    const cost = t.known ? Number(t.cost).toFixed(6) : "未知";
    return `派发 ${t.calls||0} 次${t.unreported?"（另有 "+t.unreported+" 轮未上报）":""} · 已知费用 ${cost} · 计价覆盖 ${percent(t.known,(t.calls||0)+(t.unreported||0))} · 已报 Token ${t.measured?t.tokens:"未知"}（${t.measured||0}/${(t.calls||0)+(t.unreported||0)} 次） · 输入 ${t.input_tokens_samples?t.input_tokens:"未知"} / 输出 ${t.output_tokens_samples?t.output_tokens:"未知"} / 缓存 ${t.cached_input_tokens_samples?t.cached_input_tokens:"未知"} · ${t.chars||0} 字符 · ${t.seconds||0} 秒`;
  }
  function outcomes(){
    const o=d.outcomes;
    if(!o)return "";
    const avg=(n,total)=>total?(n/total).toFixed(2):"—";
    const entries=(groups,render)=>Object.entries(groups).map(([name,t])=>`<article><b>${esc(name)}</b> · ${render(t)}
      <p>累计 ${t.seconds} 秒 · 已知费用 ${t.known?t.cost.toFixed(6):"未知"} · 计价覆盖 ${percent(t.known,t.calls)}</p></article>`).join("")||"暂无样本";
    return panel("首次人工验收 · 按流程和模式",entries(o.groups,t=>
      `首验通过 ${t.first}/${t.decisions}（${percent(t.first,t.decisions)}） · 未交付阻塞 ${t.blocked}
      <p>每卡干预 ${avg(t.interventions,t.cards)} 次 · 人工 ${t.timed?t.humanMinutes+" 分钟":"未填"}（${t.timed}/${t.cards} 卡） · 接管解决 ${t.resolved}/${t.takeovers} · 重开 ${percent(t.reopened,t.accepted)}</p>
      每张通过卡摊入 ${avg(t.seconds,t.accepted)} 秒，已知成本 ${t.known?avg(t.cost,t.accepted):"未知"}（含失败消耗）`))+
      panel("任务模块与执行模型",entries(o.models,t=>`参与 ${t.cards} 卡 · 首验通过 ${t.first}/${t.decisions} · 返工 ${t.rework} 次`))+
      panel("模块、风险、岗位与实际上报模型",entries(o.segments||{},t=>`参与 ${t.cards} 卡 · 首验 ${t.first}/${t.decisions} · 返工通过 ${t.resolved}/${t.rework} · 重开 ${t.reopened} · 有证据漏检 ${t.missed}`))+
      panel("接管组合",`<p>开启自动选择后，所有候选组合各满 ${o.minimum} 次才按解决率排序。样本少时沿用候选顺序。</p>`+
      entries(o.pairs,t=>`解决 ${t.resolved}/${t.takeovers} · ${t.takeovers<o.minimum?"低样本":"可参与排序"}`));
  }
  function project() {
    const cards=Object.values(d.stats.cards);
    return panel("项目进度",`<strong>${cards.filter(x=>x.stage==="done").length} / ${cards.length} 完成　${cards.filter(x=>x.blocked_reason||x.paused).length} 阻塞或暂停</strong>
      <p>${metrics(d.stats.total)}</p>`+cards.map((x,i)=>`<article><button class="btn-link" data-card="${i}">${esc(x.title)}</button> · ${esc(x.stage)} · ${esc(x.root_task_id)}
        <p>${metrics(x)} · 成功 ${percent(x.passed,x.samples)}</p><span class="studio-warn">${esc(x.blocked_reason||x.advice||"")}</span></article>`).join(""))+outcomes();
  }
  function planForm() {
    const templates=d.resources.template||{};
    return panel("拆分与批准",`<p>下方是可编辑示例。按需求修改节点，或让经理生成草案。批准后自动运行并联合验证，合入仍需人工通过。</p>
      ${btn("manager","经理拆分 · 调用模型")}
      <select id="st-template"><option value="">选择已保存模板</option>${options(Object.keys(templates))}</select>
      <div id="st-nodes"></div>
      ${btn("add","＋ 添加节点")}
      <details><summary>高级 · JSON 导入或编辑</summary>
      <textarea id="st-plan" rows="12" spellcheck="false">${esc(pretty(d.graph.proposal||d.example))}</textarea>
      ${btn("import","应用到表单")}</details>
      <input id="st-name" placeholder="模板名 · 改名另存副本"> ${btn("template","保存模板")} ${btn("launch","批准并启动",true)}`);
  }
  function nodesForm(){
    const raw=q("#st-plan"), list=q("#st-nodes");
    if(!raw)return;
    const plan=JSON.parse(raw.value);
    const fields={id:"节点编号",task:"职责与任务",deliverable:"预期产物",deps:"依赖编号",checks:"本机检查名",accept:"验收项",model:"锁定模型（可选）"};
    list.innerHTML='<datalist id="st-check-list">'+options(d.catalog.rules.map(r=>r.name))+'</datalist>'+plan.nodes.map((n,i)=>`<article data-index="${i}">
      <b>节点 ${i+1}</b> <select data-field="role">${options(d.profiles.map(x=>x.role))}</select>
      ${btn("remove","移除")}<div class="node-form">${Object.entries(fields).map(([k,title])=>`<label>${title}<input ${k==="checks"?'list="st-check-list"':""} data-field="${k}" value="${esc(Array.isArray(n[k])?n[k].join("；"):n[k])}" placeholder="${["deps","checks","accept"].includes(k)?"多项用分号分隔":""}"></label>`).join("")}</div></article>`).join("");
    list.querySelectorAll("article").forEach((el,i)=>{
      el.querySelector("select").value=plan.nodes[i].role;
      el.oninput=ev=>{
        const k=ev.target.dataset.field, v=ev.target.value;
        plan.nodes[i][k]=["deps","checks","accept"].includes(k)?v.split(/[;；]/).map(x=>x.trim()).filter(Boolean):v;
        raw.value=pretty(plan);
      };
    });
  }
  function graph() {
    const g=d.graph, nodes=Object.entries(g.nodes||{}), done=nodes.filter(([,n])=>n.state==="passed").length;
    const completed=detail.flow.stage==="done";
    let html=panel(esc(detail.title),metrics(d.stats.cards[id]||{})+`<p>${esc(detail.body||"")}</p>`);
    if(detail.flow.stage==="draft"&&d.resources.policy?.settings?.body?.quality==="high"){
      html+=panel("高价值疑难任务",`<p>从同一基线分别实现完整需求，使用相同检查。两次方案核对与两次实施共需至少四次派发。完成后手动选案。</p>${btn("trial","启动双副本试验")}`);
    }
    if (nodes.length) {
      html+=panel(`父任务 · ${done}/${nodes.length} 已通过 ${g.paused?"（暂停）":""}`,
        `<progress value="${done}" max="${nodes.length}"></progress><p>${esc(g.template||"")} ${!completed && !g.proposal && detail.flow.stage!=="human" ? (g.paused?btn("resume","恢复"):btn("pause","暂停交接"))+btn("cancel","停止全部分支"):""}</p>`+
        nodes.map(([k,n],i)=>`<article data-index="${i}"><span class="tag ${n.state==="passed"?"tag-green":n.state==="failed"?"tag-red":"tag-blue"}">${labels[n.state]}</span>
        <b>${esc(k)}</b>　${esc(n.role||"本机")} · 第 ${n.round||0} 轮　${esc(n.task)}
        <p>依赖　${esc(n.deps?.join(" + ")||"无")}　${esc(n.deliverable||"")}</p>
        <div>${esc(n.accept?.join(" · ")||"")}</div>
        <p class="studio-warn">${esc(n.to?"发给 "+n.to+" · ":"")}${esc(n.reason||"")}</p>
        ${g.trial&&!g.selected&&k.startsWith("trial_")&&n.state==="passed"&&detail.flow.stage_status==="waiting_input"?btn("select_trial","选用此方案并联合验证",true):""}
        ${!completed && !n.reply && !g.proposal && ["question","failed","passed","cancelled"].includes(n.state)?
          `<input placeholder="回复或局部返工要求"><select><option value="">保留模型设置</option>${options(d.profiles.find(a=>a.role===n.role)?.pool||[])}</select>
          ${n.state==="question"?btn("answer","回复并继续",true)+btn("escalate","转人工")+(n.to!=="human"&&!n.consult?btn("consult","派发给对方回答"):""):btn("retry","重跑此节点及下游")}`:""}
        </article>`).join(""));
    }
    if (detail.flow.stage==="draft"||g.proposal||["failed","cancelled"].includes(g.nodes?._manager?.state)) html+=planForm();
    else if (detail.flow.stage==="human") html+=panel("等待人工验收","先检查执行证据和未覆盖项，再关闭此窗口，在卡片详情确认通过。");
    return html;
  }
  function evidenceTab() {
    return panel("空间与历史版本",btn("space","扫描与清理预览")+(d.free?"　工程盘可用 "+(d.free/1073741824).toFixed(1)+" GB":"")+(d.space||[]).map((x,i)=>`<article>${esc(x.path)}<p>${x.version} · ${(x.bytes/1048576).toFixed(1)} MB · 可用 ${(x.free/1073741824).toFixed(1)} GB</p>${esc(x.reason)||`<div data-index="${i}">${btn("clean","清理此副本")}</div>`}</article>`).join(""))+
      detail.flow.attempts.slice().reverse().map(a=>panel(esc(a.stage+" · 第 "+a.round+" 轮 · "+a.decision+" · "+a.model),
      `<p>${esc(a.native_task_id)} · ${esc(a.agent)} · ${a.elapsed_seconds}s · 估算 ${a.cost==null?"未知":Number(a.cost).toFixed(6)}</p><p>${esc(a.error||a.summary)}</p><b>${esc(a.advice)}</b>${evidence(a)}`+(a.attachments||[]).map(file=>`<a target="_blank" rel="noopener" href="${base}/attachments/${encodeURIComponent(a.native_task_id)}/${encodeURIComponent(file.filename)}">${esc(file.filename)}</a>　`).join(""))).join("");
  }
  function knowledge() {
    const entries=["memory","shared"].flatMap(k=>Object.values(d.resources[k]||{}));
    return panel("决策、知识与复盘",`<p>默认限本项目。模块、卡号留空即项目级。共享只填写脱敏通用经验。</p>
      <input id="mem-title" placeholder="主题 / 检索词"><input id="mem-source" placeholder="来源（执行编号、报告等）">
      <input id="mem-module" placeholder="模块" value="${esc(detail?.module||"")}"><input id="mem-card" placeholder="卡号" value="${esc(id)}">
      <textarea rows="5" id="mem-text" placeholder="事实、决策依据、修复经验"></textarea>
      <label><input type="checkbox" id="mem-share"> 已去除项目信息，明确共享</label> ${btn("memory","保存版本",true)}
      ${entries.map((x,i)=>`<article data-index="${i}"><b>${esc(x.name)}</b> v${x.version} · ${x.kind==="shared"?"共享":"项目"} · ${esc(x.body.source)} ${x.body.invalid?"（已失效）":""}
        <p>${esc(x.body.text)}</p>${btn("edit","编辑")} ${btn("history","历史版本")} ${btn("expire","失效")}</article>`).join("")}`);
  }
  const splitList=v=>v.split(/[;；\n]/).map(x=>x.trim()).filter(Boolean);
  function rulesPage(){
    const rules=d.catalog.rules;
    return panel("本机检查与证据",`<p>命令在本机 data/checks/${esc(slug)}.json 登记。这里可调整已有规则。多项用分号分隔，路径留空表示每次执行。基线会额外运行一次检查，只对可重复执行的命令启用。</p>`+
      rules.map((r,i)=>`<article data-rule="${i}"><b>${r.stage==="review"?"③ 工程":"④ 流程"} · ${esc(r.name)}</b>
      <div class="node-form">${Object.entries({paths:"关联路径，如 client/*.lua",...(r.stage==="verify"?{covers:"验收编号，如 AC01；AC02"}:{}),...(!r.lua?{evidence:"证据文件，如 proof-game.png"}:{})}).map(([key,label])=>`<label>${label}<input data-rule-key="${key}" value="${esc((r[key]||[]).join("；"))}"></label>`).join("")}</div>
      ${r.lua?"Lua "+esc(r.lua):`<label><input type="checkbox" data-rule-key="baseline" ${r.baseline?"checked":""}> 实施前运行基线对照</label>`}</article>`).join("")+
      (rules.length?btn("rules","保存检查规则",true):"尚未登记检查，请参考 docs/工程验证.md"));
  }
  function policy() {
    const cfg=d.resources.policy?.settings?.body||{};
    const field=(key,label,value,step="any")=>`<label>${label}<input type="number" min="0" step="${step}" data-key="${key}" value="${esc(value)}" placeholder="未设"></label>`;
    const budget=(key,label,b={})=>`<article data-budget="${key}"><b>${label}</b><div class="node-form">${field("calls","派发上限",b.calls,1).replace("<input",'<input id="limit-'+key+'"')}${field("cost","金额上限",b.cost)}${field("reserve","金额预留",b.reserve)}${field("tokens","总 Token 上限",b.tokens,1)}${field("token_reserve","每次预留 Token",b.token_reserve,1)}${field("max_steps","Reasonix 工具轮数",b.max_steps,1)}</div></article>`;
    const models=[...new Set([...d.profiles.flatMap(x=>x.pool),...Object.keys(cfg.prices||{})])].filter(Boolean);
    return panel("预算与调度",`<p>次数、金额、Token 留空不限。总 Token 为输入（含缓存）加输出。启用预算请填对应预留，金额另需单价。历史用量未知时暂停。派发前按并发预留，单次实际消耗可能超出预算。</p><p>Reasonix 工具轮数为每次执行上限（1–10000），不同于模型请求次数。项目和本卡取较小值，均留空时首轮 80、返工和辅助 32。</p>
      ${budget("project","整个项目",cfg.project)}${id?budget("card","本卡及所有分支",cfg.cards?.[id]):""}
      <label>新卡质量模式<select id="st-quality">${Object.entries({off:"沿用原流程",fast:"快速 · 实测失败自动纠错",standard:"标准 · 另一模型独立核对",high:"高质量 · 两份独立方案与实验"}).map(([k,v])=>`<option value="${k}" ${cfg.quality===k?"selected":""}>${v}</option>`).join("")}</select></label>
      <label><input type="checkbox" id="st-writer" ${cfg.writers?.includes("docs")?"checked":""}> 允许 Codex（docs）在接管时写入工程</label>
      <p>接管先以临时只读会话诊断，再独立派发修改。请开启独立 Git。原地仅手动接管，无法撤销。Hermes 原生任务不支持自动接管。</p>
      <label>项目并发 <input type="number" min="1" max="6" id="limit-parallel" value="${esc(cfg.parallel??2)}"></label>
      <label><input type="checkbox" id="st-auto" ${cfg.auto?"checked":""}> 允许从登记的候选池自动选择模型</label>`)+
      panel("每百万 Token 单价",`<p>请使用同一币种。未定价的模型整行留空，零表示明确免费。</p>`+models.map((m,i)=>`<article data-model="${esc(m)}"><b>${esc(m)}</b><div class="node-form">${["输入","输出","缓存读取"].map((label,j)=>field(j,label,cfg.prices?.[m]?.[j])).join("")}</div></article>`).join(""))+
      panel("成员档案 · 按技能、可用性和历史表现排序",d.profiles.map((x,i)=>{
        const p=cfg.profiles?.[x.role]||{};
        return `<article data-role="${esc(x.role)}"><b>${esc(x.role)}</b> · ${x.available?(i?"可选":"推荐"):"不可用 / 满载"} · 负载 ${x.stats.active||0} · 样本 ${x.stats.samples||0} · 成功 ${percent(x.stats.passed,x.stats.samples)} · 返工 ${percent(x.stats.rework,x.stats.samples)} · 累计 ${x.stats.seconds||0} 秒
        <div class="node-form"><label>技能（空格分隔）<input data-key="skills" value="${esc(p.skills)}"></label>${field("limit","并发上限 1–8",p.limit,1)}
        <label>锁定模型<select data-key="lock"><option value="">跟随策略</option>${x.pool.map(m=>`<option ${cfg.locks?.[x.role]===m?"selected":""}>${esc(m)}</option>`).join("")}</select></label></div>
        <label><input type="checkbox" data-key="available" ${p.available===false?"":"checked"}> 允许派发</label></article>`;
      }).join(""))+
      panel("保存设置",`<details><summary>高级 · 查看或编辑 JSON</summary><textarea rows="16" id="st-policy">${esc(pretty(cfg))}</textarea></details>${btn("policy","保存项目策略",true)}`);
  }
  function syncPolicy(el){
    const raw=q("#st-policy"), cfg=JSON.parse(raw.value);
    const parent=el.closest("article"), k=el.dataset.key;
    const assign=(o,key)=>{if(el.value==="")delete o[key];else o[key]=Number(el.value);};
    if(el.id==="st-quality")cfg.quality=el.value;
    else if(el.id==="st-writer")cfg.writers=el.checked?["docs"]:[];
    else if(el.id==="st-auto")cfg.auto=el.checked;
    else if(el.id==="limit-parallel")cfg.parallel=Number(el.value);
    else if(parent?.dataset.budget)assign(parent.dataset.budget==="project"?(cfg.project??={}):((cfg.cards??={})[id]??={}),k);
    else if(parent?.dataset.model){
      const model=parent.dataset.model, prices=cfg.prices??={};
      const row=Array.from(parent.querySelectorAll("input"),x=>x.value===""?null:Number(x.value));
      if(row.every(x=>x===null))delete prices[model];else prices[model]=row;
    }else if(parent?.dataset.role){
      const role=parent.dataset.role, profile=(cfg.profiles??={})[role]??={};
      if(k==="skills")profile.skills=el.value;
      if(k==="limit")assign(profile,k);
      if(k==="available")profile.available=el.checked;
      if(k==="lock"){const locks=cfg.locks??={};if(el.value)locks[role]=el.value;else delete locks[role];}
    }
    raw.value=pretty(cfg);
  }
  const info=(title,x)=>`<details><summary>${esc(title)}</summary><pre>${esc(pretty(x))}</pre></details>`;
  const field=(key,title,value="")=>`<label>${title}<input id="v-${key}" value="${esc(String(value))}"></label>`;
  const area=(key,obj)=>`<textarea rows="8" id="v-${key}">${esc(pretty(obj))}</textarea>`;
  function acceptance(){
    const x=d.desk, spec=d.resources.spec?.[id]?.body||x.draft, m=x.matrix;
    const opts=Object.entries(x.drivers).flatMap(([name,c])=>Object.keys(c.cases).map(k=>name+"/"+k));
    return panel("原话与决策 · "+(spec.rev?"冻结 v"+spec.rev:"待确认"),`<pre>${esc(spec.source)}</pre>
      <p>${esc(spec.questions.join("　")||"未识别出关键歧义，请复核原文")}</p>
      ${field("answer","业务答复",spec.answer)}${field("excluded","排除与交接",spec.excluded)}
      ${info("方案、成员与预算预览",x.proposal)}${info("备选方案及风险",spec.alternatives)}
      ${info("本机驱动预检 · 静态配置，现场未验证",x.drivers)}
      <p>仅核对测试环境。驱动记录默认有效 24 小时，项目登记可调整。按项选择已登记场景，留空需人工实测。推断场景仅用于风险核对。</p>
      ${spec.items.map((it,i)=>{
        const row=m.results?.[it.id];
        return `<article data-index="${i}"><b>${esc(it.id)} · ${it.inferred?"推断":"原文"} · ${esc(row?.status||"未验证")}</b>
          <p>${esc(it.action)} → ${esc(it.expected)}</p>
          <select id="v-map${i}"><option value="">人工补证</option>${opts.map(k=>`<option ${k===it.mapping?"selected":""}>${esc(k)}</option>`).join("")}</select>
          ${it.mapping?btn("vTest","单项复测"):field("manual"+i,"实测结论与证据位置")}
          ${row?.fixture?"<strong>离线夹具 · 非实机</strong>":""}
          ${Object.keys(row?.seal||{}).map(file=>`<a target="_blank" rel="noopener" href="${base}/proof/${encodeURIComponent(id)}/${row.run}/${encodeURIComponent(file)}">${esc(file)}</a>`).join("　")}
          ${row?info(row.reason?(row.reason+" · "+row.next):"预期、实际与运行记录",row):""}</article>`
      }).join("")}
      <details><summary>编辑前置条件、预期、责任人和新增项</summary>${area("items",spec.items)}</details>
      ${field("reason","变更原因")}<label><input id="v-auto" type="checkbox" ${spec.auto?"checked":""}>集成后自动复测，允许按质量模式返工</label>
      ${btn("vFreeze","确认并冻结",true)} ${btn("vTest","复测全部")}
      <p>${esc(m.error|| (m.signed?"已确认，待人工合入":"核对原话、方案及证据后单独确认"))}</p>
      ${field("risk","残余风险")}${btn("vSign","记录人工验收",true)}
      ${info("方案、执行编号、改动归档及检查覆盖",x.trace)}${info("确认、变更与复测历史",x.history)}
      ${field("minutes","本卡人工累计分钟",d.resources.effort?.[id]?.body.minutes??"")}${btn("vTime","记录工时")}
      <details><summary>登记验收后缺陷</summary>${field("run","已通过的责任执行编号")}${field("defect","复现及后验缺陷证据")}${btn("vDefect","记录缺陷")}</details>`)+
      (d.graph.nodes?panel("上下游接口 · 裁定后重验相关分支",area("interface",d.resources.interface?.[id]?.body||{producer:"server",consumer:"audit",fields:"balance:int",expects:"balance:int",version:"1",behavior:"领取一次",ruling:""})+btn("vInterface","提交协商或裁定")):"");
  }
  function lessons(){
    const value=d.resources.release?.current?.body.value||"";
    const matches=[...(d.desk.candidates||[]),...Object.entries(d.resources.lesson||{}).map(([name,x])=>({name,...x.body}))];
    return panel("经验审核 · 同项目、模块和版本匹配才引用",field("release","当前项目版本",value)+btn("vRelease","更新适用版本")+btn("reload","重新索引")+btn("vScan","扫描并建待定建议卡")+
      info("本卡适用的引用及依据",d.desk.citations||[])+matches.map((x,i)=>`<article data-index="${i}"><b>${esc(x.name)} · ${esc(x.status||"提取候选")}</b><p>${esc(x.source)}</p>
      ${area("lesson"+i,{release:value,until:Math.floor(Date.now()/1000)+2592000,status:"候选",...x})}
      ${btn("vLesson","保存审核结果")} ${btn("vApprove","批准")} ${btn("vWithdraw","撤回")}</article>`).join(""));
  }
  function inbox(){
    const strategy=d.resources.strategy?.current?.body;
    return panel("项目与批次 · 决策收件箱",d.desk.inbox.map((x,i)=>`<article data-index="${i}"><b>${esc(x.slug+" / "+(x.job.batch||"单卡")+" · "+x.label)}</b>
      <p>${esc(x.title+" · "+x.rid)}</p><p>${esc(x.why+" "+x.advice)}</p>
      ${x.slug===slug?btn("vOpen","查看处理"):"请切换到所属项目"}
      ${x.job.batch?info("计划、影响及资源",x.job):""}
      ${x.job.stage==="draft"&&x.slug===slug?field("deps"+i,"前置卡 ID，分号分隔",x.job.deps.join(";"))+btn("vGo","授权排队")+btn("vPause","暂停")+btn("vCancel","取消"):""}</article>`).join(""))+
      panel("批量建卡 · 当前项目",field("batch","批次名")+area("rows",[{id:"a",title:"调整按钮文字",module:"客户端",priority:3,resources:["port:9001"],deps:[]}])+
      btn("vPreview","预览计划")+btn("vBatch","建卡并暂停")+btn("vStart","建卡并授权执行",true)+'<pre id="v-preview"></pre>')+
      panel("策略回放 · 仅影响后续批次",`<p>当前 v${strategy?.rev||0} · ${strategy?.strengthen?"高风险至少标准模式":"沿用项目质量模式"}。raised 为建议提高质量强度的卡数，returns 为退回次数，reopened 为重开次数。回放只比较计划。</p><pre>${esc(pretty(d.desk.replay))}</pre>${btn("vStrategy","批准高风险加强复核")}${btn("vDefault","恢复项目默认")}${field("rollback","历史版本号")}${btn("vRollback","回退版本")}${info("策略版本历史",d.desk.strategyHistory)}`);
  }
  async function deskAction(op,i,val){
    const v=k=>val("v-"+k), parse=k=>JSON.parse(v(k)), x=d.desk;
    const payload={op,card:id,revision:d.revision};
    const spec=d.resources.spec?.[id]?.body||x.draft;
    if(op==="vOpen"){dialog.close();return openCard(x.inbox[i].rid);}
    if(op==="vFreeze"){
      const items=parse("items");
      spec.items.forEach((item,n)=>{const target=items.find(it=>it.id===item.id);if(target)target.mapping=v("map"+n);});
      Object.assign(payload,{items,answer:v("answer"),excluded:v("excluded"),reason:v("reason"),auto:q("#v-auto").checked});
    }
    if(op==="vTime"){if(!v("minutes"))throw Error("请输入累计分钟");payload.minutes=Number(v("minutes"));}
    if(op==="vDefect")Object.assign(payload,{run:v("run"),evidence:v("defect")});
    if(op==="vSign")Object.assign(payload,{token:x.matrix.token,risk:v("risk"),manual:Object.fromEntries(spec.items.map((y,n)=>[y.id,v("manual"+n)]))});
    if(op==="vTest"&&Number.isInteger(i))payload.key=spec.items[i].id;
    if(op==="vInterface")Object.assign(payload,parse("interface"),{op,card:id,revision:d.revision});
    if(op==="vRelease")Object.assign(payload,{value:v("release"),version:d.resources.release?.current?.version||0});
    if(["vLesson","vApprove","vWithdraw"].includes(op)){
      const body=parse("lesson"+i);
      if(op!=="vLesson")body.status=op==="vApprove"?"批准":"撤回";
      const prior=d.resources.lesson?.[body.name];
      Object.assign(payload,{op:"vLesson",body,name:body.name,version:prior?.version||0,resolve:prior?.body.status==="批准"&&prior.body.text!==body.text&&confirm("裁定新规则替代已批准的同名规则？")});
    }
    if(["vPreview","vBatch","vStart"].includes(op))Object.assign(payload,{rows:parse("rows"),batch:v("batch"),authorized:op==="vStart",op:op==="vPreview"?op:"vBatch"});
    if(["vGo","vPause","vCancel"].includes(op)){
      const j=x.inbox[i].job;
      Object.assign(payload,{op:"vControl",state:({vGo:"排队",vPause:"暂停",vCancel:"取消"})[op],target:j.rid,version:j.rev,deps:splitList(v("deps"+i))});
    }
    if(["vStrategy","vDefault","vRollback"].includes(op))Object.assign(payload,{op:"vStrategy",version:d.resources.strategy?.current?.version||0,strengthen:op==="vStrategy",rollback:op==="vRollback"?Number(v("rollback")):0});
    if(["vGo","vStart","vInterface","vFreeze","vTest","vSign","vScan","vStrategy","vRollback"].includes(op)&&!confirm("确认当前操作？授权执行可能产生费用，驱动只应指向测试环境。"))return;
    const response=await api(url,{method:"POST",body:JSON.stringify(payload)});
    if(op==="vPreview"){q("#v-preview").textContent=pretty(response.plans);return;}
    await refresh();await reload();q(".studio-error").textContent="已更新";
  }
  function draw() {
    const pages=id?{任务:graph,逐项验收:acceptance,证据:evidenceTab,收件箱:inbox,经验审核:lessons,项目:project,知识:knowledge,检查:rulesPage,成本与成员:policy}:{项目:project,收件箱:inbox,经验审核:lessons,知识:knowledge,检查:rulesPage,成本与成员:policy};
    dialog.innerHTML=`<header><b>协作中心　/　${demo?"离线演示 · 模拟模型 · 临时数据":esc(slug)}</b>${btn("reload","刷新")}${btn("close","关闭 ×")}</header>
      <nav>${Object.keys(pages).map(t=>btn(t,t===tab?"● "+t:t,t===tab)).join("")}</nav>
      <div class="studio-error" role="alert"></div><main>${pages[tab]()}</main>`;
    nodesForm();
    if(q("#st-policy"))q("main").oninput=ev=>{
      if(ev.target.id!=="st-policy")try{syncPolicy(ev.target);}catch(e){error(e);}
    };
    q("#st-template")?.addEventListener("change",function(){
      if(this.value){q("#st-plan").value=pretty(d.resources.template[this.value].body);q("#st-name").value=this.value;nodesForm();}
    });
  }
  dialog.oninput=()=>dirty=true;
  dialog.onclick=async ev=>{
    const b=ev.target.closest("button");
    if (!b||busy) return;
    const op=b.dataset.op, parent=b.closest("[data-index]"), i=Number(parent?.dataset.index);
    const val=k=>q("#"+k)?.value.trim();
    try {
      if(["import","add","remove"].includes(op)){
        const plan=JSON.parse(val("st-plan"));
        if(op==="add")plan.nodes.push({id:"step"+(plan.nodes.length+1),role:"docs",task:"",deps:[],accept:[],deliverable:""});
        if(op==="remove")plan.nodes.splice(i,1);
        q("#st-plan").value=pretty(plan);nodesForm();dirty=true;return;
      }
      if (op==="close") {if(!dirty||confirm("放弃未保存的编辑？"))dialog.close();return;}
      if (b.dataset.card!=null) {dialog.close();return openCard(Object.keys(d.stats.cards)[Number(b.dataset.card)]);}
      if(op?.startsWith("v")){busy=true;b.disabled=true;return await deskAction(op,i,val);}
      if (["逐项验收","收件箱","经验审核","任务","项目","知识","证据","检查","成本与成员","reload","space"].includes(op)) {
        if(dirty&&!confirm("放弃未保存的编辑？"))return;
        if(op==="reload"||op==="space")return await reload(op==="space");
        tab=op;dirty=false;draw();return;
      }
      let payload={op,card:id,revision:d.revision};
      if(op==="trial"){
        if(!confirm("确认这是高价值疑难任务，授权两个独立工作区并行实施？"))return;
        payload.valuable=true;
      }
      if(op==="select_trial"){
        if(!confirm("已比较两份补丁和证据？将只对所选方案做联合验证。"))return;
        payload.key=Object.keys(d.graph.nodes)[i];
      }
      if(["manager","launch","cancel","retry","answer","resume","consult"].includes(op)&&!confirm(op==="cancel"?"停止所有活动分支？":demo?"开始离线演示？":"确认执行？后续调度可能产生模型费用。"))return;
      if(["answer","retry","escalate","consult"].includes(op))Object.assign(payload,{key:Object.keys(d.graph.nodes)[i],text:parent.querySelector("input").value,model:parent.querySelector("select").value});
      if(op==="rules"){
        if(!confirm("保存本项目的本机检查规则？新规则从下一次派发起生效。"))return;
        payload.version=d.catalog.version;
        payload.edits=d.catalog.rules.map((r,i)=>{
          const edit={name:r.name};
          q('[data-rule="'+i+'"]').querySelectorAll("input").forEach(el=>{
            edit[el.dataset.ruleKey]=el.type==="checkbox"?el.checked:splitList(el.value);
          });
          return edit;
        });
      }
      if(op==="clean"){
        const x=d.space[i]; if(!confirm("永久清理已合入的临时副本？\n"+x.path))return;
        Object.assign(payload,{run:x.run,confirm:x.path});
      }
      if(op==="launch"){
        const t=d.resources.template?.[val("st-template")];
        Object.assign(payload,{plan:JSON.parse(val("st-plan")),template:t?t.name+" v"+t.version+" · 批准快照":"人工批准快照"});
      }
      if(["template","policy","memory","edit","expire","history"].includes(op)){
        const x=["memory","shared"].flatMap(k=>Object.values(d.resources[k]||{}))[i];
        if(op==="history"){
          const result=await api(url,{method:"POST",body:JSON.stringify({op,kind:x.kind,name:x.name})});
          const pre=document.createElement("pre");
          pre.textContent=result.history.map(r=>"v"+r.version+" · "+new Date(r.created*1000).toLocaleString()+" · "+r.body.source+"\n"+r.body.text).join("\n\n");
          parent.querySelector("pre")?.remove();parent.append(pre);return;
        }
        if(op==="edit"){
          for(const k of ["source","module","card","text"])q("#mem-"+k).value=x.body[k]||"";
          q("#mem-title").value=x.name;q("#mem-share").checked=x.kind==="shared";q("#mem-title").focus();return;
        }
        let kind=op,name,body;
        if(op==="expire"){kind=x.kind;name=x.name;body={...x.body,invalid:true,confirmed:true};}
        if(op==="memory"){
          const shared=q("#mem-share").checked;
          kind=shared?"shared":"memory";name=val("mem-title");
          body={text:val("mem-text"),module:val("mem-module"),source:val("mem-source"),card:val("mem-card"),confirmed:shared};
        }
        if(op==="template"){name=val("st-name");body=JSON.parse(val("st-plan"));}
        if(op==="policy"){name="settings";body=JSON.parse(val("st-policy"));}
        payload={op:"save",kind,name,body,version:d.resources[kind]?.[name]?.version||0};
      }
      busy=true;b.disabled=true;
      await api(url,{method:"POST",body:JSON.stringify(payload)});
      const editedPlan=op==="template"?val("st-plan"):null;
      await refresh();await reload(op==="clean");
      if(editedPlan){q("#st-plan").value=editedPlan;q("#st-template").value=payload.name;q("#st-name").value=payload.name;nodesForm();}
      q(".studio-error").textContent="已更新";
    }catch(e){error(e);}finally{busy=false;b.disabled=false;}
  };
  try {await reload();}catch(e){error(e);}
  const timer=setInterval(async()=>{
    if(!dialog.open){clearInterval(timer);return;}
    if(!busy&&!dirty&&tab==="任务"&&d?.graph?.nodes&&!d.graph.proposal){
      try {const next=await get("&poll=1");if(next.revision!==d.revision&&!dirty&&!busy&&tab==="任务")await reload(false,true);}catch(e){error(e);}
    }
  },3500);
};
