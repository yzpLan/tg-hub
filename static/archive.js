"use strict";
// Chat archive is split into three independently refreshed workspaces.
const ARCHIVE_TABS=[["sources","来源管理"],["history","历史同步"],["records","聊天记录"]];
function archiveOptions(rows,value,emptyLabel=null){
 let html=emptyLabel===null?"":'<option value="">'+esc(emptyLabel)+'</option>';
 return html+rows.map(x=>'<option value="'+esc(x.chat)+'" '+(String(x.chat)===String(value)?"selected":"")+'>'+esc(x.title)+'</option>').join("");
}
function archiveToday(tz){
 const p=new Intl.DateTimeFormat("en-CA",{timeZone:tz,year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(new Date());
 return ["year","month","day"].map(k=>p.find(x=>x.type===k).value).join("-");
}
function archiveAgo(today,days){return new Date(Date.parse(today+"T00:00:00Z")-86400000*(days-1)).toISOString().slice(0,10)}
function archiveBadge(s){const tone=["实时采集中","同步完成"].includes(s)?"ok":["采集异常","同步失败","账号未连接"].includes(s)?"bad":"";return '<span class="badge '+tone+'">'+esc(s)+'</span>'}
function archiveDays(n){return Number(n)===0?"永久":Number(n)+" 天"}
function archiveHere(n,tab){return page==="archive"&&archiveTab===tab&&n===refreshVersion}
function archiveModal(title,body,action,handler,danger=false){
 const d=document.createElement("dialog");d.className="profile-dialog archive-dialog";
 d.innerHTML='<div class="profile-dialog-head"><h2>'+esc(title)+'</h2><button class="icon-action" type="button" data-modal-close aria-label="关闭">'+icon("close")+'</button></div><div class="profile-dialog-body"><form>'+body+'<p class="error" role="alert"></p><div class="toolbar modal-actions"><button type="button" data-modal-close>取消</button><button class="'+(danger?"danger-confirm":"primary")+'">'+esc(action)+'</button></div></form></div>';
 $("#main").append(d);d.querySelectorAll("[data-modal-close]").forEach(b=>b.onclick=()=>d.close());d.addEventListener("close",()=>d.remove(),{once:true});
 const form=d.querySelector("form");form.onsubmit=async e=>{e.preventDefault();const submit=form.querySelector(".modal-actions button:last-child");submit.disabled=true;try{await handler(formData(form));d.close()}catch(err){d.querySelector(".error").textContent=err.message}finally{submit.disabled=false}};
 d.showModal();return d;
}
async function archive(n){
 if(!put(n,'<div class="archive-tabs" role="tablist" aria-label="聊天归档">'+ARCHIVE_TABS.map(([key,name])=>'<button role="tab" aria-selected="'+(key===archiveTab)+'" data-archive-tab="'+key+'" class="'+(key===archiveTab?"active":"")+'">'+esc(name)+'</button>').join("")+'</div><div id="archive-body"></div>'))return;
 bindButtons("[data-archive-tab]",d=>navigate("archive",d.archiveTab));
 const body=$("#archive-body");
 if(archiveTab==="sources")await archiveSources(n,body);
 else if(archiveTab==="history")await archiveHistory(n,body);
 else await archiveRecords(n,body);
}
async function archiveSources(n,body){
 const [sources,info]=await Promise.all([api("/sources"),api("/archive/info")]);if(!archiveHere(n,"sources"))return;
 const draft=stateGet("archive-source-draft",{ref:"",title:"",keyword:"",dialog:""});
 body.innerHTML=card("添加采集来源",'<p class="hint">选择会话或粘贴一条 Telegram 消息链接，自动解析 ID。添加后默认暂停，由下方列表单独开启实时归档。</p><form id="source-add-form"><div class="source-picker"><label>选择会话<select id="source-dialogs"><option value="">正在读取会话…</option></select></label><button id="source-refresh" type="button">刷新</button></div><div id="source-dialog-hint" class="hint"></div><div class="source-fields"><div><label class="field">会话 ID / 用户名 / 消息链接<input name="ref" required placeholder="https://t.me/频道名/123 或 -100…" value="'+esc(draft.ref||"")+'"></label><div class="row"><button id="source-resolve" type="button" class="text-button">解析会话</button><span id="source-resolve-state" class="hint"></span></div></div>'+field("显示名称（可选）","title",draft.title||"")+field("包含关键词（可选）","keyword",draft.keyword||"")+'</div><div class="row"><button class="primary">添加来源</button><span class="hint">新来源默认保留 '+esc(archiveDays(info.default_retention))+'，可在编辑时修改。</span></div></form>')+card("已添加来源",'<p class="hint">打开某个来源的归档开关后，自动保存开启期间的新消息。暂停不会补采暂停期间的消息，已存实时记录仍按保留期清理。</p><div id="archive-source-list"></div><div class="hint" id="source-pending"></div>');
 const form=$("#source-add-form"),select=$("#source-dialogs");
 let dialogs=[],dialogSelected=draft.dialog||"",resolveTimer=null,resolveSeq=0,rows=sources,polling=false;
 function saveDraft(){stateSet("archive-source-draft",{...formData(form),dialog:dialogSelected})}
 form.addEventListener("input",saveDraft);
 async function loadDialogs(){
   const b=$("#source-refresh");b.disabled=true;select.disabled=true;$("#source-dialog-hint").textContent="正在读取 Telegram 会话…";
   try{const list=await api("/dialogs");if(!archiveHere(n,"sources"))return;dialogs=list;select.innerHTML=archiveOptions(list,dialogSelected,"请选择会话");select.value=dialogSelected;if(!select.value)dialogSelected="";$("#source-dialog-hint").textContent="已读取 "+list.length+" 个会话；也可手动填写 ID 或链接。"}
   catch(err){if(archiveHere(n,"sources")){select.innerHTML='<option value="">无法读取会话</option>';$("#source-dialog-hint").textContent=err.message+"，仍可手动输入。"}}
   finally{if(archiveHere(n,"sources")){b.disabled=false;select.disabled=false}}
 }
 async function resolve(){
   const value=form.elements.ref.value.trim();if(!value)throw Error("请填写会话 ID、用户名或消息链接");
   const seq=++resolveSeq;$("#source-resolve-state").textContent="解析中…";
   try{const r=await api("/sources/resolve",{ref:value});if(!archiveHere(n,"sources")||seq!==resolveSeq||form.elements.ref.value.trim()!==value)return;form.elements.ref.value=r.chat;form.elements.title.value=r.title;dialogSelected=r.chat;select.value=r.chat;saveDraft();$("#source-resolve-state").textContent="已解析："+r.title}
   catch(err){if(archiveHere(n,"sources")&&seq===resolveSeq)$("#source-resolve-state").textContent=err.message;throw err}
 }
 select.onchange=()=>{dialogSelected=select.value;const v=dialogs.find(x=>x.chat===dialogSelected);if(v){resolveSeq++;form.elements.ref.value=v.chat;form.elements.title.value=v.title;$("#source-resolve-state").textContent="已选择会话"}saveDraft()};
 $("#source-refresh").onclick=loadDialogs;
 $("#source-resolve").onclick=()=>resolve().catch(e=>toast(e.message));
 form.elements.ref.addEventListener("input",()=>{dialogSelected="";select.value="";resolveSeq++;clearTimeout(resolveTimer);if(/^https:\/\/(?:t\.me|telegram\.me)\//i.test(form.elements.ref.value.trim()))resolveTimer=setTimeout(()=>resolve().catch(()=>{}),350);saveDraft()});
 async function refreshRows(){
  if(polling||!archiveHere(n,"sources"))return;polling=true;
  try{const [data,meta]=await Promise.all([api("/sources"),api("/archive/info")]);if(!archiveHere(n,"sources"))return;const changed=JSON.stringify(rows)!==JSON.stringify(data);rows=data;if(changed)drawRows();$("#source-pending").textContent=meta.pending_files?"待写入或待清理日志文件："+meta.pending_files:"本地归档文件已同步。"}catch(e){if(archiveHere(n,"sources"))toast(e.message)}finally{polling=false}
 }
 function drawRows(){
  if(!archiveHere(n,"sources"))return;
  $("#archive-source-list").innerHTML=rows.length?'<div class="table-wrap"><table><thead><tr><th>来源</th><th>关键词</th><th>保留天数</th><th>实时归档</th><th>已归档 / 最近采集</th><th>操作</th></tr></thead><tbody>'+rows.map(x=>'<tr><td class="wrap"><strong>'+esc(x.title)+'</strong><br><span class="muted">'+esc(x.chat)+'</span></td><td class="wrap">'+esc(x.keyword||"全部")+'</td><td>'+esc(archiveDays(x.retention_days))+'</td><td><label class="check source-toggle"><input type="checkbox" data-source-toggle="'+esc(x.chat)+'" '+(x.enabled?"checked":"")+' aria-label="实时归档 '+esc(x.title)+'">'+archiveBadge(x.status)+'</label>'+(x.last_error?'<div class="hint error">'+esc(x.last_error)+'</div>':"")+'</td><td>'+Number(x.live_count||0)+' 条<br><span class="muted">'+esc(dt(x.last_capture))+'</span></td><td><div class="row"><button data-source-edit="'+esc(x.chat)+'">编辑</button><button data-source-remove="'+esc(x.chat)+'" class="danger">移除</button></div></td></tr>').join("")+'</tbody></table></div>':empty("尚未添加来源");
  document.querySelectorAll("[data-source-toggle]").forEach(el=>el.onchange=async()=>{const desired=el.checked;el.disabled=true;try{await api("/sources/"+encodeURIComponent(el.dataset.sourceToggle)+"/toggle",{enabled:desired});toast(desired?"实时归档已开启":"实时归档已暂停");await refreshRows()}catch(err){el.checked=!desired;toast(err.message)}finally{el.disabled=false}});
  bindButtons("[data-source-edit]",d=>{const x=rows.find(r=>r.chat===d.sourceEdit);if(!x)return;const modal=archiveModal("编辑来源",field("显示名称","title",x.title)+field("包含关键词（可选）","keyword",x.keyword)+field("实时归档保留天数（0=永久）","retention_days",x.retention_days,"number")+'<p class="hint">缩短保留天数会清除已超期的实时归档，不影响历史同步任务。</p>',"保存",async d=>{d.retention_days=Number(d.retention_days);await api("/sources/"+encodeURIComponent(x.chat)+"/edit",d);toast("来源设置已保存");await refreshRows()});const el=modal.querySelector('input[name=retention_days]');el.min="0";el.max="3650";el.required=true});
  bindButtons("[data-source-remove]",d=>{const x=rows.find(r=>r.chat===d.sourceRemove);if(!x)return;archiveModal("移除来源",'<p>移除「'+esc(x.title)+'」会立即停止实时归档，默认保留已经存储的内容。</p>'+checkbox("同时删除该会话的本地实时与历史记录","erase",false)+'<p class="hint">仅操作本地数据，不删除 Telegram 原始消息。</p>',"确认移除",async v=>{await api("/sources/"+encodeURIComponent(x.chat)+"/remove",{erase:v.erase});toast(v.erase?"来源及本地记录已移除，文件清理处理中":"来源已移除，已有记录保留");await refreshRows()},true)});
 }
 bindForm("#source-add-form",async d=>{await api("/sources",d);resolveSeq++;clearTimeout(resolveTimer);for(const name of ["ref","title","keyword"])form.elements[name].value="";dialogSelected="";select.value="";$("#source-resolve-state").textContent="";saveDraft();toast("来源已添加，默认暂停实时归档");await refreshRows()});
 drawRows();loadDialogs();if(archiveHere(n,"sources"))timer=setInterval(()=>{if(!document.querySelector(".archive-dialog[open]")&&!document.activeElement?.matches("[data-source-toggle]"))refreshRows()},12000);
}
async function archiveHistory(n,body){
 const [sources,cfg]=await Promise.all([api("/sources"),api("/settings")]);if(!archiveHere(n,"history"))return;
 const today=archiveToday(cfg.timezone);const draft=stateGet("archive-history-form",{chat:sources.length===1?sources[0].chat:"",start:archiveAgo(today,7),end:today,limit:5000});
 body.innerHTML=card("创建历史同步任务",'<p class="hint">手动读取某个来源的指定日期消息。每次任务独立保存在历史目录，不影响实时采集开关或保留期限。</p><form id="history-form"><div class="toolbar quick-range"><button type="button" data-h-range="1">今天</button><button type="button" data-h-range="7">近 7 天</button><button type="button" data-h-range="30">近 30 天</button></div><div class="filters"><label>来源<select name="chat" required>'+archiveOptions(sources,draft.chat,"请选择来源")+'</select></label>'+field("开始日期","start",draft.start||archiveAgo(today,7),"date")+field("结束日期","end",draft.end||today,"date")+field("最多扫描条数","limit",draft.limit||5000,"number")+'</div><button class="primary" id="history-submit">开始同步</button></form>')+card("历史同步任务",'<div id="history-list"></div>');
 const form=$("#history-form");form.elements.start.required=true;form.elements.end.required=true;form.elements.limit.min="1";form.elements.limit.max="10000";form.elements.limit.required=true;
 let rows=[],polling=false;
 function saveDraft(){stateSet("archive-history-form",formData(form))}
 form.addEventListener("input",saveDraft);bindButtons("[data-h-range]",d=>{form.elements.start.value=archiveAgo(today,Number(d.hRange));form.elements.end.value=today;saveDraft()});
 bindForm("#history-form",async d=>{d.limit=Number(d.limit);if(d.start>d.end)throw Error("开始日期不能晚于结束日期");saveDraft();$("#history-submit").disabled=true;try{await api("/backfill",d);toast("历史同步已开始");await refresh()}catch(e){$("#history-submit").disabled=false;throw e}});
 function draw(){
  const busy=rows.some(x=>x.status==="running");$("#history-submit").disabled=busy||!sources.length;
  const statuses={running:"同步中",complete:"同步完成",failed:"同步失败",interrupted:"已中断"};
  $("#history-list").innerHTML=rows.length?'<div class="history-cards">'+rows.map(t=>{const name=statuses[t.status]||"未知状态";const no=t.status==="complete"&&Number(t.scanned||0)===0&&Number(t.count||0)===0?(t.latest_date?"所选日期无消息，最新消息："+dt(t.latest_date):"指定日期内没有可读取的消息"):"";return '<article class="history-card"><div class="row"><strong>'+esc(t.title)+'</strong>'+archiveBadge(name)+'<span class="spacer"></span><span class="hint">'+esc(dt(t.created))+'</span></div><p class="muted">'+esc(t.start)+" 至 "+esc(t.end)+'</p><div class="sync-counts">扫描 '+Number(t.scanned||0)+' 条 · 保存 '+Number(t.count||0)+' 条 · 新增 '+Number(t.new||0)+' 条 · 已存在 '+Number(t.existing||0)+' 条</div>'+((t.skipped_keyword||t.skipped_restricted)?'<p class="hint">关键词过滤 '+Number(t.skipped_keyword||0)+' 条 · 内容受限 '+Number(t.skipped_restricted||0)+' 条</p>':"")+(no?'<p class="hint">'+esc(no)+'</p>':"")+(t.limit_reached?'<p class="hint">已达到扫描上限，可创建日期范围更小的任务。</p>':"")+(t.files_pending?'<p class="error">还有 '+Number(t.files_pending)+' 个日志文件等待写入。</p>':"")+(t.error?'<p class="hint">'+esc(t.error)+'</p>':"")+'<div class="row history-actions"><button data-history-view="'+esc(t.id)+'" '+(!t.count?"disabled":"")+'>查看记录</button><button data-history-retry="'+esc(t.id)+'" '+(busy||t.id.startsWith("legacy-")?"disabled":"")+'>重新同步</button><button class="danger" data-history-delete="'+esc(t.id)+'" '+(t.status==="running"?"disabled":"")+'>删除任务</button></div></article>'}).join("")+'</div>':empty("暂无历史同步任务");
  bindButtons("[data-history-view]",d=>{const t=rows.find(x=>x.id===d.historyView);if(!t)return;stateSet("archive-records",{chat:t.chat,sender:"",q:"",start:t.start,end:t.end,scope:"history",task:t.id,sort:"desc",offset:0});navigate("archive","records")});
  bindButtons("[data-history-retry]",async d=>{await api("/backfill/"+encodeURIComponent(d.historyRetry)+"/retry",{});toast("已重新同步此任务");await refresh()});
  bindButtons("[data-history-delete]",d=>{const t=rows.find(x=>x.id===d.historyDelete);if(!t)return;archiveModal("删除历史同步任务",'<p>确定删除「'+esc(t.title)+'」'+esc(t.start)+' 至 '+esc(t.end)+' 的这一次历史同步记录？</p><p class="hint">仅删除本任务的本地记录及日志文件，不影响实时归档、其他历史任务或 Telegram 原始消息。</p>',"确认删除",async()=>{const r=await api("/backfill/"+encodeURIComponent(t.id)+"/delete",{});toast(r.files_pending?"任务已删除，日志文件正在清理":"历史同步任务已删除");await refresh()},true)});
 }
 async function refresh(){if(polling||!archiveHere(n,"history"))return;polling=true;try{const r=await api("/backfill");if(archiveHere(n,"history")){rows=r;draw()}}catch(e){if(archiveHere(n,"history"))toast(e.message)}finally{polling=false}}
 await refresh();if(archiveHere(n,"history"))timer=setInterval(()=>{if(!document.querySelector(".archive-dialog[open]"))refresh()},2000);
}
function archiveHighlight(value,keyword){
 const v=String(value??""),q=String(keyword||"");if(!q)return esc(v);
 const lower=v.toLowerCase(),key=q.toLowerCase();let pos=0,idx,out="";
 while((idx=lower.indexOf(key,pos))!==-1){out+=esc(v.slice(pos,idx))+"<mark>"+esc(v.slice(idx,idx+q.length))+"</mark>";pos=idx+q.length}
 return out+esc(v.slice(pos))
}
async function archiveRecords(n,body){
 const [sources,tasks]=await Promise.all([api("/archive/sources"),api("/backfill")]);if(!archiveHere(n,"records"))return;
 const initial={chat:"",sender:"",q:"",start:"",end:"",scope:"all",task:"",sort:"desc",offset:0};
 let filters={...initial,...stateGet("archive-records",{})};if(!["all","live","history"].includes(filters.scope))filters.scope="all";if(!["asc","desc"].includes(filters.sort))filters.sort="desc";if(filters.chat&&!sources.some(x=>x.chat===filters.chat))filters.chat="";if(filters.task&&!tasks.some(x=>x.id===filters.task))filters.task="";
 const taskOpts='<option value="">全部历史任务</option>'+tasks.map(t=>'<option value="'+esc(t.id)+'" '+(t.id===filters.task?"selected":"")+'>'+esc(t.title+" · "+t.start+" 至 "+t.end)+'</option>').join("");
 body.innerHTML=card("聊天记录",'<form id="record-search"><div class="record-toolbar"><div class="record-keyword">'+field("搜索消息","q",filters.q,"text","输入消息关键词、文件名或发送者")+'</div><label>记录类型<select name="scope"><option value="all">全部记录</option><option value="live">实时归档</option><option value="history">历史同步</option></select></label>'+field("开始日期","start",filters.start,"date")+field("结束日期","end",filters.end,"date")+'<button class="primary">搜索</button></div><div id="record-task-wrap" class="'+(filters.scope==="history"?"":"hidden")+'"><label>历史任务<select name="task">'+taskOpts+'</select></label></div><div class="toolbar"><span id="record-active-filters" class="hint"></span><button id="record-reset" type="button" class="text-button">重置筛选</button><span class="spacer"></span><button type="button" data-record-export="txt" disabled>导出 TXT</button><button type="button" data-record-export="json" disabled>导出 JSON</button><button type="button" data-record-export="html" disabled>导出 HTML</button></div></form><div id="record-result-summary" class="hint" aria-live="polite"></div><div class="table-wrap record-table"><table><thead><tr><th><button id="record-sort" class="table-head-btn" aria-label="切换时间排序">时间 <span id="record-sort-arrow"></span></button></th><th><button id="record-filter" class="table-head-btn" aria-label="筛选来源和发送者">来源 / 发送者 <span class="filter-symbol"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 5h16l-6 7v6l-4 2v-8L4 5Z"/></svg></span></button></th><th>记录类型</th><th>消息</th></tr></thead><tbody id="record-rows"></tbody></table></div><div class="toolbar"><button id="record-prev">上一页</button><span id="record-page"></span><button id="record-next">下一页</button></div>');
 const form=$("#record-search");form.elements.scope.value=filters.scope;form.elements.task.value=filters.task;
 let total=0,seq=0;
 function save(){stateSet("archive-records",filters)}
 function exportEnabled(on){document.querySelectorAll("[data-record-export]").forEach(el=>el.disabled=!on)}
 function fromForm(){const d=formData(form);filters.q=d.q;filters.scope=d.scope;filters.start=d.start;filters.end=d.end;filters.task=d.scope==="history"?d.task:""}
 function filterText(){const source=sources.find(x=>x.chat===filters.chat);$("#record-active-filters").textContent=(source?"来源："+source.title:"全部来源")+(filters.sender?" · 发送者："+filters.sender:"");$("#record-filter").classList.toggle("filter-active",Boolean(filters.chat||filters.sender));$("#record-sort-arrow").textContent=filters.sort==="asc"?"↑ 旧→新":"↓ 新→旧"}
 async function search(){
  if(filters.start&&filters.end&&filters.start>filters.end)throw Error("开始日期不能晚于结束日期");
  save();filterText();exportEnabled(false);const current=++seq;
  const result=await api("/messages/search?"+new URLSearchParams({...filters,limit:100,offset:filters.offset||0}));
  if(!archiveHere(n,"records")||current!==seq)return;
  total=result.total;
  if(filters.offset>=total&&filters.offset>0){filters.offset=Math.max(0,Math.floor(Math.max(0,total-1)/100)*100);return search()}
  $("#record-result-summary").textContent="共 "+total+" 条记录 · 当前页 "+result.items.length+" 条";
  $("#record-rows").innerHTML=result.items.length?result.items.map(m=>'<tr><td>'+esc(dt(m.date))+'</td><td class="wrap"><strong>'+esc(m.title)+'</strong><br><span class="muted">'+esc(m.sender)+'</span></td><td>'+archiveBadge(m.has_live&&m.has_history?"实时 + 历史":m.scope==="live"?"实时归档":"历史同步")+'</td><td class="record-body">'+archiveHighlight(m.body||m.filename||"["+m.kind+"]",filters.q)+'</td></tr>').join(""):'<tr><td colspan="4">'+empty("暂无匹配记录，请调整筛选或同步历史消息")+'</td></tr>';
  $("#record-page").textContent="第 "+(Math.floor(filters.offset/100)+1)+" / "+Math.max(1,Math.ceil(total/100))+" 页";
  $("#record-prev").disabled=filters.offset===0;$("#record-next").disabled=filters.offset+100>=total;exportEnabled(total>0);
 }
 bindForm("#record-search",async()=>{fromForm();filters.offset=0;await search()});
 form.addEventListener("input",()=>{fromForm();filters.offset=0;save();exportEnabled(false);$("#record-result-summary").textContent="筛选已修改，请点击搜索。";$("#record-task-wrap").classList.toggle("hidden",filters.scope!=="history")});
 form.elements.scope.onchange=()=>{fromForm();if(filters.scope!=="history"){form.elements.task.value="";filters.task=""}$("#record-task-wrap").classList.toggle("hidden",filters.scope!=="history");filters.offset=0;search().catch(e=>toast(e.message))};
 $("#record-sort").onclick=()=>{fromForm();filters.sort=filters.sort==="asc"?"desc":"asc";filters.offset=0;search().catch(e=>toast(e.message))};
 $("#record-prev").onclick=()=>{filters.offset=Math.max(0,filters.offset-100);search().catch(e=>toast(e.message))};$("#record-next").onclick=()=>{if(filters.offset+100<total){filters.offset+=100;search().catch(e=>toast(e.message))}};
 $("#record-reset").onclick=()=>{filters={...initial};form.reset();form.elements.q.value="";form.elements.start.value="";form.elements.end.value="";form.elements.scope.value="all";form.elements.task.value="";$("#record-task-wrap").classList.add("hidden");search().catch(e=>toast(e.message))};
 $("#record-filter").onclick=()=>{
  const modal=archiveModal("筛选来源 / 发送者",field("搜索来源","source_q","","text","输入群组或频道名称")+'<label>来源<select name="chat">'+archiveOptions(sources,filters.chat,"全部来源")+'</select></label>'+field("搜索发送者","sender_q","","text","按发送者名称查找")+'<label>发送者<select name="sender"><option value="">全部发送者</option></select></label>',"应用筛选",async d=>{fromForm();filters.chat=d.chat;filters.sender=d.sender;filters.offset=0;await search()});
  const mf=modal.querySelector("form"),chat=mf.elements.chat,sender=mf.elements.sender;let sid=0,debounce;
  async function loadSenders(){
   const id=++sid;const selected=sender.value||filters.sender;const list=await api("/messages/senders?"+new URLSearchParams({chat:chat.value,scope:filters.scope,task:filters.task,q:mf.elements.sender_q.value}));if(id!==sid||!modal.open)return;
   sender.innerHTML='<option value="">全部发送者</option>'+list.map(x=>'<option value="'+esc(x.sender)+'" '+(x.sender===selected?"selected":"")+'>'+esc(x.sender)+" ("+x.n+")</option>").join("")
  }
  mf.elements.source_q.oninput=()=>{const q=mf.elements.source_q.value.toLowerCase(),old=chat.value;chat.innerHTML=archiveOptions(sources.filter(x=>x.title.toLowerCase().includes(q)||x.chat.includes(q)),old,"全部来源");loadSenders().catch(e=>toast(e.message))};
  chat.onchange=()=>loadSenders().catch(e=>toast(e.message));mf.elements.sender_q.oninput=()=>{clearTimeout(debounce);debounce=setTimeout(()=>loadSenders().catch(e=>toast(e.message)),250)};loadSenders().catch(e=>toast(e.message));
 };
 bindButtons("[data-record-export]",async d=>{if(!total)throw Error("没有可导出的记录");const res=await fetch("/api/messages/export?"+new URLSearchParams({...filters,format:d.recordExport}),{credentials:"same-origin"});if(!res.ok){const data=await res.json();if(res.status===401)showLogin();throw Error(data.detail||"导出失败")}const url=URL.createObjectURL(await res.blob()),a=document.createElement("a");a.href=url;a.download="tg-hub-export."+d.recordExport;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);toast("导出完成")});
 const offset=Number(filters.offset);filters.offset=Number.isFinite(offset)&&offset>=0?Math.floor(offset/100)*100:0;
 await search();
}
