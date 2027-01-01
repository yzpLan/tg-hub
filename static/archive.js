"use strict";
// Chat archive is split into three independently refreshed workspaces.
let archiveSourceStream=null;
function closeArchiveStream(){if(archiveSourceStream){archiveSourceStream.close();archiveSourceStream=null}}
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
function archiveRange(today,key){
 if(key==="all")return {start:"",end:""};
 if(key==="yesterday")return {start:archiveAgo(today,2),end:archiveAgo(today,2)};
 if(key==="custom")return null;
 return {start:archiveAgo(today,Number(key)||7),end:today};
}
const ARCHIVE_RANGES=[["1","今天"],["yesterday","昨天"],["3","近3天"],["7","近7天"],["30","近30天"],["all","全部"],["custom","自定义"]];
function archiveRangeOptions(v){return ARCHIVE_RANGES.map(([k,t])=>'<option value="'+k+'" '+(String(v)===k?"selected":"")+'>'+t+'</option>').join("")}
function archiveClearLive(x,onDone){
 archiveModal("清理实时归档",'<p>清理「'+esc(x.title)+'」的本地实时数据库记录，不影响历史同步、来源设置 或 Telegram 原始消息。</p>'+field("开始日期（留空不限）","start","","date")+field("结束日期（留空不限）","end","","date")+'<p class="hint">两个日期均留空表示删除该来源的全部实时归档。开启的来源仍会继续接收新消息。</p>',"确认清理",async d=>{if(d.start&&d.end&&d.start>d.end)throw Error("开始日期不能晚于结束日期");const r=await api("/archive/clear-live",{chat:x.chat,start:d.start||null,end:d.end||null});toast("已清理 "+r.deleted_records+" 条实时记录");await onDone()},true)
}
function archiveBadge(s){const tone=["实时采集中","等待新消息","同步完成"].includes(s)?"ok":["采集异常","同步失败","账号未连接"].includes(s)?"bad":"";return '<span class="badge '+tone+'">'+esc(s)+'</span>'}
function archiveSourceStats(row){
 const count=Number(row.live_count||0);
 let details=count?'最近采集：'+dt(row.last_capture):row.enabled&&row.last_checked_at?'最近检查：'+dt(row.last_checked_at):row.enabled?'等待首次检查':'—';
 const ingest=count&&row.last_ingest_method&&row.last_ingest_lag_ms!=null?'<br><span class="hint">'+(row.last_ingest_method==="event"?"实时推送":"旧版补采")+' · '+(Number(row.last_ingest_lag_ms)/1000).toFixed(1)+' 秒</span>'+(row.last_ingest_processing_ms!=null?'<br><span class="hint" title="从采集处理开始到本地实时记录可见，不含 Telegram 传输时间">本地接收 · '+Number(row.last_ingest_processing_ms)+' ms</span>':""):"";
 return count+' 条'+(row.pending_messages?' <span class="hint">（待归档 '+Number(row.pending_messages)+' 条变更）</span>':"")+'<br><span class="muted">'+esc(details)+'</span>'+ingest+(row.enabled&&row.archive_started_at?'<br><span class="hint">开启：'+esc(dt(row.archive_started_at))+'</span>':"");
}
function archiveDays(n){return Number(n)===0?"永久":Number(n)+" 天"}
function archiveHere(n,tab){return page==="archive"&&archiveTab===tab&&n===refreshVersion}
function archiveModal(title,body,action,handler,danger=false){
 const d=document.createElement("dialog");d.className="profile-dialog archive-dialog";
 d.innerHTML='<div class="profile-dialog-head"><h2>'+esc(title)+'</h2><button class="icon-action" type="button" data-modal-close aria-label="关闭">'+icon("close")+'</button></div><div class="profile-dialog-body"><form>'+body+'<p class="error" role="alert"></p><div class="toolbar modal-actions"><button type="button" data-modal-close>取消</button><button class="'+(danger?"danger-confirm":"primary")+'">'+esc(action)+'</button></div></form></div>';
 $("#main").append(d);d.querySelectorAll("[data-modal-close]").forEach(b=>b.onclick=()=>d.close());d.addEventListener("close",()=>d.remove(),{once:true});
 const form=d.querySelector("form");form.onsubmit=async e=>{e.preventDefault();const submit=form.querySelector(".modal-actions button:last-child");submit.disabled=true;try{await handler(formData(form));d.close()}catch(err){d.querySelector(".error").textContent=err.message}finally{submit.disabled=false}};
 d.showModal();return d;
}
function settledRead(promise){return promise.then(data=>({data}),error=>({error}))}
function readSettled(result){if(result.error)throw result.error;return result.data}
async function archive(n){
 const api=routeReader(n),tab=archiveTab;
 if(!put(n,'<div class="archive-tabs" role="tablist" aria-label="聊天归档">'+ARCHIVE_TABS.map(([key,name])=>'<button role="tab" aria-selected="'+(key===tab)+'" data-archive-tab="'+key+'" class="'+(key===tab?"active":"")+'">'+esc(name)+'</button>').join("")+'</div><div class="info-strip"><strong>实时归档：仅在线采集新消息，网页记录即时可查，数据库约每 <span id="archive-projection-minutes">…</span> 分钟批量写入。</strong> 需要文件时在聊天记录按需导出。停机或断线期间的消息不自动补采，可手动使用历史同步。普通归档由系统后台写盘；异常退出、突然断电或系统崩溃可能丢失近期未落盘的普通归档和信息日志。</div><div id="archive-body">'+routeShell("archive")+'</div>'))return;
 bindButtons("[data-archive-tab]",d=>{if(d.archiveTab!==tab||!$("#archive-body .route-loading[aria-busy=true]"))navigate("archive",d.archiveTab)});
 const body=$("#archive-body");
 // Source-state carries this metadata already. Other archive tabs reuse one
 // settings request for both the banner and date filters.
 if(tab==="sources"){await archiveSources(n,body);return}
 const config=api("/settings");
 config.then(cfg=>{if(archiveHere(n,tab))$("#archive-projection-minutes").textContent=cfg.archive_projection_minutes??5}).catch(()=>{if(archiveHere(n,tab))$("#archive-projection-minutes").textContent="—"});
 if(tab==="history")await archiveHistory(n,body,config);
 else await archiveRecords(n,body,config);
}
// Source and task pages have independent filters and pager state. Chat records
// continue to use the existing archive-records state and endpoints.
function archiveListSize(key){return Math.max(1,Math.min(200,Math.trunc(Number(stateGet(key,30)))||30))}
function archiveListOffset(value,size){const n=Number(value);return Number.isFinite(n)&&n>=0?Math.floor(n/size)*size:0}
function archiveListPagerState(prefix,total,size,offset){
 const count=Math.max(1,Math.ceil(total/size)),current=Math.floor(offset/size)+1;
 $("#"+prefix+"-page").textContent="第 "+current+" / "+count+" 页";
 $("#"+prefix+"-prev").disabled=current<=1;$("#"+prefix+"-next").disabled=current>=count;
 const jump=$("#"+prefix+"-jump");jump.max=count;if(document.activeElement!==jump)jump.value=current;
}
function archiveBindListPager(prefix,go,sizeChanged,current){
 const el=x=>$("#"+prefix+"-"+x);
 el("prev").onclick=()=>go(current()-1);el("next").onclick=()=>go(current()+1);
 el("jump-form").onsubmit=e=>{e.preventDefault();go(Number(el("jump").value))};
 function size(){const input=el("size");if(!input.checkValidity()){input.reportValidity();return}sizeChanged(Number(input.value))}
 el("size").onchange=size;el("size-form").onsubmit=e=>{e.preventDefault();size()};
 bindListScroll(prefix);
}
const ARCHIVE_SOURCE_STATES=[["","全部状态"],["enabled","已开启"],["paused","已暂停"],["collecting","实时采集中"],["waiting","等待新消息"],["disconnected","账号未连接"],["error","采集异常"]];
const ARCHIVE_HISTORY_STATES=[["","全部状态"],["running","同步中"],["complete","同步完成"],["failed","同步失败"],["interrupted","已中断"]];
function archiveStateOptions(states,value){return states.map(([k,label])=>'<option value="'+esc(k)+'" '+(k===value?"selected":"")+'>'+esc(label)+'</option>').join("")}
function archiveListFilterStatus(states,value){return states.some(([k])=>k===value)?value:""}
function archiveSourceToolbar(filters,size){
 return '<div class="toolbar archive-list-filter"><input id="source-q" maxlength="200" aria-label="搜索来源名称" placeholder="搜索来源名称或 ID" value="'+esc(filters.q)+'"><select id="source-status" aria-label="筛选来源状态">'+archiveStateOptions(ARCHIVE_SOURCE_STATES,filters.status)+'</select><button id="source-search" type="button">搜索</button><button id="source-reset" type="button">重置</button></div><div class="source-batch-bar hidden" id="source-batch-bar"><label class="batch-select-all"><input id="source-select-all" class="square-check" type="checkbox">全选本页</label><span id="source-selected-count" class="hint">已选 0 项</span><button id="source-clear-selection" type="button" disabled>清除选择</button><button id="source-batch-exit" type="button">退出</button><div id="source-batch-actions" class="toolbar source-batch-actions hidden"><select id="source-batch-action" aria-label="批量操作"><option value="enable">开启归档</option><option value="pause">暂停归档</option><option value="retention">修改保留天数</option><option value="clear">清理实时归档</option><option value="remove">移除来源</option></select><button id="source-batch-run" type="button" disabled>批量执行</button></div></div><div id="source-batch-result" class="hint" role="status"></div><div class="archive-source-summary"><div id="source-result" class="hint archive-list-summary" aria-live="polite"></div></div><div id="archive-source-list"></div>'+listPager("source",size);
}
function archiveHistoryToolbar(filters,size){
 return '<div class="toolbar archive-list-filter archive-history-filter"><label>来源<select id="history-filter-chat" data-searchable="true" aria-label="筛选来源"><option value="">全部来源</option></select></label><label>状态<select id="history-filter-status" aria-label="筛选任务状态">'+archiveStateOptions(ARCHIVE_HISTORY_STATES,filters.status)+'</select></label><label>同步日期从<input id="history-filter-start" type="date" value="'+esc(filters.start)+'"></label><label>至<input id="history-filter-end" type="date" value="'+esc(filters.end)+'"></label><button id="history-filter-search" type="button">搜索</button><button id="history-filter-reset" type="button">重置</button></div><p class="hint">日期按任务同步区间筛选，包含与所选日期重叠的任务；留空不限。</p><div id="history-result" class="hint archive-list-summary" aria-live="polite"></div><div id="history-list">'+loadingRegion("正在加载历史任务…")+'</div>'+listPager("history",size);
}
async function archiveSources(n,body){
 const api=routeReader(n);
 const retrying=new Set();let size=archiveListSize("archive-source-page-size");
 const remembered=stateGet("archive-source-list",{})||{};
 let filters={q:String(remembered.q||"").slice(0,200),status:archiveListFilterStatus(ARCHIVE_SOURCE_STATES,remembered.status),offset:archiveListOffset(remembered.offset,size)};
 const query=()=>new URLSearchParams({...filters,limit:size});
 const dialogPrefetch=settledRead(api("/dialogs"));
 const initial=await api("/archive/source-state?"+query());if(!archiveHere(n,"sources"))return;
 const sources=initial.sources,info=initial.meta;
 filters.offset=initial.offset;
 const draft=stateGet("archive-source-draft",{ref:"",title:"",keyword:"",dialog:""});
 body.innerHTML=card("添加采集来源",'<p class="hint">选择会话或粘贴一条 Telegram 消息链接，自动解析 ID。添加后立即开启实时归档，仅采集后续新消息；可在下方列表暂停。</p><form id="source-add-form"><div class="source-picker"><label>选择会话<select id="source-dialogs" data-searchable="true"><option value="">点击刷新读取会话</option></select></label><button id="source-refresh" type="button">刷新会话</button></div><div id="source-dialog-hint" class="hint"></div><div class="source-fields"><div><label class="field">会话 ID / 用户名 / 消息链接<input name="ref" required placeholder="https://t.me/频道名/123 或 -100…" value="'+esc(draft.ref||"")+'"></label><div class="row"><button id="source-resolve" type="button" class="text-button">解析会话</button><span id="source-resolve-state" class="hint"></span></div></div>'+field("显示名称（可选）","title",draft.title||"")+field("包含关键词（可选）","keyword",draft.keyword||"")+'</div><div class="row"><button class="primary">添加来源</button><span class="hint">新来源默认保留 '+esc(archiveDays(info.default_retention))+'，可在编辑时修改。</span></div></form>')+card("已添加来源",'<p class="hint">手动添加来源后立即开启实时归档，自动保存开启期间的新消息。暂停、停机或断线期间的消息不自动补采，已存实时记录仍按保留期清理。</p>'+archiveSourceToolbar(filters,size),'<div class="archive-source-actions"><span id="source-pending" class="badge log-warning hidden" role="status"></span><button id="archive-flush-now" class="primary" type="button" title="仅保存本地已收消息到数据库，不读取 Telegram 历史">立即归档</button></div>',listBatchToggle("source-batch-toggle"))+listScrollTools("source");
 const form=$("#source-add-form"),select=$("#source-dialogs");
 let dialogs=[],dialogSeq=0,dialogSelected=draft.dialog||"",resolveTimer=null,resolveSeq=0,rows=sources,polling=false,total=initial.total;const selected=new Set();let batchBusy=false,batchMode=false,flushBusy=false,projectionBusy=Boolean(info.projection_busy);
 function syncFlushButton(){const button=$("#archive-flush-now");button.disabled=flushBusy||projectionBusy;button.textContent=button.disabled?"归档处理中…":"立即归档"}
 $("#archive-flush-now").onclick=async()=>{if(flushBusy||projectionBusy)return;flushBusy=true;syncFlushButton();try{const r=await api("/archive/flush-now",{});if(archiveHere(n,"sources")){const result=r.ok?(r.messages_written?"归档完成：保存 "+r.messages_written+" 条消息变更":"暂无待归档消息"):"数据库归档未完成，请稍后重试";toast(result+"，待处理 "+r.messages_pending+" 条")}}catch(e){if(archiveHere(n,"sources"))toast(e.message)}finally{if(archiveHere(n,"sources")){flushBusy=false;projectionBusy=false;syncFlushButton();await refreshRows(true)}}};
 function saveDraft(){stateSet("archive-source-draft",{...formData(form),dialog:dialogSelected})}
 form.addEventListener("input",saveDraft);
 async function loadDialogs(refresh=false,initial=null){
   const seq=++dialogSeq,b=$("#source-refresh");
   if(refresh){b.disabled=true;select.disabled=true;$("#source-dialog-hint").textContent="正在刷新 Telegram 会话…"}
   try{const data=refresh?await api("/dialogs/refresh",{}):initial?readSettled(await initial):await api("/dialogs");if(!archiveHere(n,"sources")||seq!==dialogSeq)return;dialogs=data.items||[];select.innerHTML=archiveOptions(dialogs,dialogSelected,"请选择会话");select.value=dialogSelected;if(!select.value)dialogSelected="";$("#source-dialog-hint").textContent=dialogCacheSummary(data)}
   catch(err){if(archiveHere(n,"sources")&&seq===dialogSeq)$("#source-dialog-hint").textContent=err.message+"；仍可手动输入。"}
   finally{if(refresh&&archiveHere(n,"sources")&&seq===dialogSeq){b.disabled=false;select.disabled=false}}
 }
 async function resolve(){
   const value=form.elements.ref.value.trim();if(!value)throw Error("请填写会话 ID、用户名或消息链接");
   const seq=++resolveSeq;$("#source-resolve-state").textContent="解析中…";
   try{const r=await api("/sources/resolve",{ref:value});if(!archiveHere(n,"sources")||seq!==resolveSeq||form.elements.ref.value.trim()!==value)return;form.elements.ref.value=r.chat;form.elements.title.value=r.title;dialogSelected=r.chat;select.value=r.chat;saveDraft();$("#source-resolve-state").textContent="已解析："+r.title}
   catch(err){if(archiveHere(n,"sources")&&seq===resolveSeq)$("#source-resolve-state").textContent=err.message;throw err}
 }
 select.onchange=()=>{dialogSelected=select.value;const v=dialogs.find(x=>x.chat===dialogSelected);if(v){resolveSeq++;form.elements.ref.value=v.chat;form.elements.title.value=v.title;$("#source-resolve-state").textContent="已选择会话"}saveDraft()};
 $("#source-dialog-hint").textContent="正在读取缓存…";
 $("#source-refresh").onclick=()=>loadDialogs(true);
 loadDialogs(false,dialogPrefetch);
 $("#source-resolve").onclick=()=>resolve().catch(e=>toast(e.message));
 form.elements.ref.addEventListener("input",()=>{dialogSelected="";select.value="";resolveSeq++;clearTimeout(resolveTimer);if(/^https:\/\/(?:t\.me|telegram\.me)\//i.test(form.elements.ref.value.trim()))resolveTimer=setTimeout(()=>resolve().catch(()=>{}),350);saveDraft()});
 function saveList(){stateSet("archive-source-list",filters)}
 function applySnapshot(state,force=false){
  if(!archiveHere(n,"sources"))return false;
  const {sources:data,meta,total:count,offset}=state;
  const shifted=filters.offset!==offset;filters.offset=offset;total=count;saveList();
  if(shifted)selected.clear();
  const structural=x=>JSON.stringify(x.map(({live_count,pending_messages,last_capture,last_id,last_checked_at,last_ingested_at,last_ingest_method,last_ingest_lag_ms,last_ingest_processing_ms,...rest})=>rest));
  const changed=force||shifted||structural(rows)!==structural(data);rows=data;
  if(changed)drawRows();else for(const row of rows){const cell=[...document.querySelectorAll("[data-source-stats]")].find(e=>e.dataset.sourceStats===row.chat);if(cell){const html=archiveSourceStats(row);if(cell.innerHTML!==html)cell.innerHTML=html}}
  $("#source-result").textContent="共 "+total+" 个来源 · 当前页 "+rows.length+" 个";
  $("#source-pending").textContent=meta.pending_messages?"待处理消息："+meta.pending_messages:"";$("#source-pending").classList.toggle("hidden",!meta.pending_messages);
  projectionBusy=Boolean(meta.projection_busy);syncFlushButton();$("#archive-projection-minutes").textContent=meta.projection_minutes??5;
   archiveListPagerState("source",total,size,filters.offset);syncSelection();
  return shifted
 }
 let sequence=0,revision=0,lastSeen=0;
 function openStream(){
  if(!archiveHere(n,"sources"))return;
  closeArchiveStream();const rev=revision,stream=new EventSource(apiPath("/archive/source-events")+"?"+query());
  archiveSourceStream=stream;lastSeen=Date.now();
  stream.onopen=()=>{if(archiveSourceStream===stream)lastSeen=Date.now()};
  stream.addEventListener("sources",ev=>{if(!archiveHere(n,"sources")||rev!==revision||archiveSourceStream!==stream)return;lastSeen=Date.now();try{if(applySnapshot(JSON.parse(ev.data)))openStream()}catch(err){console.warn("Invalid archive update",err)}});
  stream.addEventListener("heartbeat",()=>{if(archiveSourceStream===stream)lastSeen=Date.now()});
 }
 async function refreshRows(force=false){
  if(!archiveHere(n,"sources")||(!force&&polling))return;
  const request=++sequence,rev=revision;polling=true;
  try{
   const state=await api("/archive/source-state?"+query());
   if(!archiveHere(n,"sources")||request!==sequence||rev!==revision)return;
   const shifted=applySnapshot(state,force);
   if(shifted||!archiveSourceStream)openStream()
  }catch(e){if(archiveHere(n,"sources")&&request===sequence&&rev===revision){$("#source-result").textContent="读取来源失败："+e.message;toast(e.message)}}
  finally{if(request===sequence)polling=false}
 }
 function syncSelection(){
  const ids=new Set(rows.map(x=>x.chat));for(const id of selected)if(!ids.has(id))selected.delete(id);
  const all=$("#source-select-all");all.checked=rows.length>0&&selected.size===rows.length;all.indeterminate=selected.size>0&&selected.size<rows.length;all.disabled=batchBusy||!rows.length;
  $("#source-selected-count").textContent="已选 "+selected.size+" 项";
  $("#source-batch-bar").classList.toggle("hidden",!batchMode);
  $("#source-batch-actions").classList.toggle("hidden",!batchMode||!selected.size);
  const toggle=$("#source-batch-toggle");toggle.setAttribute("aria-pressed",String(batchMode));toggle.setAttribute("aria-label",batchMode?"退出批量选择":"进入批量选择");toggle.title=batchMode?"退出批量选择":"批量选择";toggle.disabled=batchBusy;toggle.classList.toggle("active",batchMode);
  $("#source-clear-selection").disabled=batchBusy||!selected.size;
  $("#source-batch-exit").disabled=batchBusy;
  $("#source-batch-run").disabled=batchBusy||!selected.size;$("#source-batch-action").disabled=batchBusy;
  document.querySelectorAll("[data-source-select]").forEach(x=>{x.checked=selected.has(x.dataset.sourceSelect);x.disabled=batchBusy});
 }
 function setBatch(value){if(batchBusy)return;batchMode=value;selected.clear();drawRows()}
 $("#source-batch-toggle").onclick=()=>setBatch(!batchMode);
 $("#source-batch-exit").onclick=()=>setBatch(false);
 $("#source-clear-selection").onclick=()=>{if(!batchBusy){selected.clear();syncSelection()}};
 $("#source-select-all").onchange=e=>{if(!batchMode||batchBusy)return;selected.clear();if(e.target.checked)rows.forEach(x=>selected.add(x.chat));syncSelection()};
 async function newQuery(scroll=false){
  if(!archiveHere(n,"sources"))return;
  revision++;sequence++;polling=false;closeArchiveStream();selected.clear();rows=[];saveList();drawRows();
  $("#source-result").textContent="查询中…";await refreshRows(true);
  if(scroll&&archiveHere(n,"sources"))$("#source-result").scrollIntoView({block:"start",behavior:listScrollBehavior()})
 }
 function doSearch(){if(batchBusy)return;filters.q=$("#source-q").value.trim().slice(0,200);filters.status=$("#source-status").value;filters.offset=0;newQuery().catch(e=>toast(e.message))}
 $("#source-search").onclick=doSearch;$("#source-status").onchange=doSearch;
 $("#source-q").onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();doSearch()}};
 $("#source-reset").onclick=()=>{$("#source-q").value="";$("#source-status").value="";doSearch()};
 function jump(value){if(batchBusy)return;const p=Math.max(1,Math.min(Math.max(1,Math.ceil(total/size)),Math.trunc(Number(value))||1));filters.offset=(p-1)*size;newQuery(true).catch(e=>toast(e.message))}
 archiveBindListPager("source",jump,value=>{if(batchBusy||value===size)return;size=value;stateSet("archive-source-page-size",size);filters.offset=0;newQuery(true).catch(e=>toast(e.message))},()=>Math.floor(filters.offset/size)+1);
 async function executeBatch(chats,action,extra={}){
  if(batchBusy)return;batchBusy=true;syncSelection();$("#source-batch-result").textContent="正在处理 "+chats.length+" 项，请稍候…";
  try{
   let result={success:0,failed:0,results:[]};
   for(let i=0;i<chats.length;i+=300){const r=await api("/sources/batch",{chats:chats.slice(i,i+300),action,...extra});result.success+=r.success;result.failed+=r.failed;result.results.push(...r.results)}
   if(!archiveHere(n,"sources"))return;
   const failures=result.results.filter(x=>!x.ok);
   result.results.filter(x=>x.ok).forEach(x=>selected.delete(x.chat));
   $("#source-batch-result").textContent="完成 "+result.success+" 项"+(result.failed?"，失败 "+result.failed+" 项："+failures.map(x=>(rows.find(r=>r.chat===x.chat)?.title||x.chat)+"："+x.error).join("；"):"");
   toast("批量操作完成："+result.success+" 成功"+(result.failed?"，"+result.failed+" 失败":""));
   await refreshRows(true);
  }finally{batchBusy=false;if(archiveHere(n,"sources"))syncSelection()}
 }
 $("#source-batch-run").onclick=()=>{
  if(!selected.size||batchBusy)return;const chats=[...selected],action=$("#source-batch-action").value,count=chats.length;
  const go=d=>executeBatch(chats,action,d);
  if(action==="retention"){const m=archiveModal("批量修改保留天数","<p>将 "+count+" 个来源设为同一保留期限。缩短期限会清理超期实时记录。</p>"+field("实时归档保留天数（0=永久）","retention_days",info.default_retention,"number"),"确认修改",d=>go({retention_days:Number(d.retention_days)}));const inp=m.querySelector('input[name=retention_days]');inp.min="0";inp.max="3650";inp.required=true}
  else if(action==="clear")archiveModal("批量清理实时归档","<p>清理 "+count+" 个来源的本地实时记录，不影响历史同步或原消息。</p>"+field("开始日期（留空不限）","start","","date")+field("结束日期（留空不限）","end","","date")+'<p class="hint">均留空会清除选中来源的全部实时归档。</p>',"确认清理",d=>go({start:d.start||null,end:d.end||null}),true);
  else if(action==="remove")archiveModal("批量移除来源","<p>移除 "+count+" 个来源并停止实时归档。</p>"+squareCheckbox("同时删除这些来源的本地实时与历史记录","erase",false),"确认移除",d=>go({erase:d.erase}),true);
  else archiveModal(action==="enable"?"批量开启归档":"批量暂停归档","<p>确认处理选中的 "+count+" 个来源？</p>","确认",()=>go({}));
 };
 function drawRows(){
  if(!archiveHere(n,"sources"))return;
  $("#archive-source-list").innerHTML=rows.length?'<div class="table-wrap source-table"><table><thead><tr><th>来源</th><th>关键词</th><th>保留天数</th><th>实时归档</th><th>消息 / 最近采集</th><th>操作</th></tr></thead><tbody>'+rows.map(x=>'<tr><td class="wrap source-name-cell"><div class="source-name">'+(batchMode?'<input class="square-check" type="checkbox" data-source-select="'+esc(x.chat)+'" aria-label="选择 '+esc(x.title)+'">':"")+'<div><strong>'+esc(x.title)+'</strong><br><span class="muted">'+esc(x.chat)+'</span></div></div></td><td class="wrap" data-label="关键词">'+esc(x.keyword||"全部")+'</td><td data-label="保留天数">'+esc(archiveDays(x.retention_days))+'</td><td data-label="实时归档"><label class="check source-toggle"><input type="checkbox" data-source-toggle="'+esc(x.chat)+'" '+(x.enabled?"checked":"")+' aria-label="实时归档 '+esc(x.title)+'">'+archiveBadge(x.status)+'</label>'+(x.last_error?'<div class="hint error source-error-detail">'+esc(x.last_error)+'</div>'+(x.enabled?'<div class="row source-error-actions"><button type="button" class="text-button" data-source-retry="'+esc(x.chat)+'" '+(retrying.has(x.chat)?"disabled":"")+'>'+(retrying.has(x.chat)?"检查中…":"检查连接")+'</button><button type="button" class="text-button" data-go="logs" data-go-tab="archive">查看日志</button></div>':""):"")+'</td><td data-label="消息 / 最近采集" data-source-stats="'+esc(x.chat)+'">'+archiveSourceStats(x)+'</td><td data-label="操作"><div class="row source-actions list-action-grid"><button data-source-view="'+esc(x.chat)+'">查看记录</button><button data-source-edit="'+esc(x.chat)+'">编辑</button><button data-source-clear="'+esc(x.chat)+'" class="danger">清理归档</button><button data-source-remove="'+esc(x.chat)+'" class="danger">移除</button></div></td></tr>').join("")+'</tbody></table></div>':empty(filters.q||filters.status?"暂无匹配来源":"尚未添加来源");
  document.querySelectorAll("[data-source-select]").forEach(el=>el.onchange=()=>{if(el.checked)selected.add(el.dataset.sourceSelect);else selected.delete(el.dataset.sourceSelect);syncSelection()});syncSelection();
  document.querySelectorAll("[data-source-toggle]").forEach(el=>el.onchange=async()=>{const desired=el.checked;el.disabled=true;try{await api("/sources/"+encodeURIComponent(el.dataset.sourceToggle)+"/toggle",{enabled:desired});toast(desired?"实时归档已开启":"实时归档已暂停");await refreshRows(true)}catch(err){el.checked=!desired;toast(err.message)}finally{el.disabled=false}});
  bindButtons("[data-source-retry]",async d=>{
    const chat=d.sourceRetry;if(retrying.has(chat))return;retrying.add(chat);
    const btn=[...document.querySelectorAll("[data-source-retry]")].find(b=>b.dataset.sourceRetry===chat);if(btn){btn.disabled=true;btn.textContent="检查中…"}
    try{const r=await api("/sources/"+encodeURIComponent(chat)+"/retry",{});toast(r.detail|| (r.ok?"检查完成":"采集仍异常"));await refreshRows(true)}
    catch(e){toast(e.message);await refreshRows(true).catch(()=>{})}
    finally{retrying.delete(chat);if(archiveHere(n,"sources")){const b=[...document.querySelectorAll("[data-source-retry]")].find(x=>x.dataset.sourceRetry===chat);if(b){b.disabled=false;b.textContent="检查连接"}}}
  });
  bindButtons("[data-source-view]",d=>{navigate("archive","records",true,{chat:d.sourceView,sender:"",q:"",scope:"live",range:"all",task:"",sort:"desc",offset:0})});
  bindButtons("[data-source-clear]",d=>{const x=rows.find(r=>r.chat===d.sourceClear);if(x)archiveClearLive(x,()=>refreshRows(true))});
  bindButtons("[data-source-edit]",d=>{const x=rows.find(r=>r.chat===d.sourceEdit);if(!x)return;const modal=archiveModal("编辑来源",field("显示名称","title",x.title)+field("包含关键词（可选）","keyword",x.keyword)+field("实时归档保留天数（0=永久）","retention_days",x.retention_days,"number")+'<p class="hint">缩短保留天数会清除已超期的实时归档，不影响历史同步任务。</p>',"保存",async d=>{d.retention_days=Number(d.retention_days);await api("/sources/"+encodeURIComponent(x.chat)+"/edit",d);toast("来源设置已保存");await refreshRows(true)});const el=modal.querySelector('input[name=retention_days]');el.min="0";el.max="3650";el.required=true});
  bindButtons("[data-source-remove]",d=>{const x=rows.find(r=>r.chat===d.sourceRemove);if(!x)return;archiveModal("移除来源",'<p>移除「'+esc(x.title)+'」会立即停止实时归档，默认保留已经存储的内容。</p>'+squareCheckbox("同时删除该会话的本地实时与历史记录","erase",false)+'<p class="hint">仅操作本地数据库，不删除Telegram 原始消息。</p>',"确认移除",async v=>{await api("/sources/"+encodeURIComponent(x.chat)+"/remove",{erase:v.erase});toast(v.erase?"来源及本地数据库记录已移除":"来源已移除，已有记录保留");await refreshRows(true)},true)});
 }
 bindForm("#source-add-form",async d=>{await api("/sources",d);resolveSeq++;clearTimeout(resolveTimer);for(const name of ["ref","title","keyword"])form.elements[name].value="";dialogSelected="";select.value="";$("#source-resolve-state").textContent="";saveDraft();toast("来源已添加，已开启实时归档");await refreshRows(true)});
 applySnapshot(initial,true);
 if(archiveHere(n,"sources")){
  openStream();
  timer=setInterval(()=>{if(!archiveSourceStream||archiveSourceStream.readyState!==EventSource.OPEN||Date.now()-lastSeen>22000)refreshRows()},5000);
 }
}
async function archiveHistory(n,body,config=null){
 const api=routeReader(n);
 let size=archiveListSize("archive-history-page-size");
 const remembered=stateGet("archive-history-list",{})||{};
 let filters={chat:String(remembered.chat||""),start:String(remembered.start||""),end:String(remembered.end||""),status:archiveListFilterStatus(ARCHIVE_HISTORY_STATES,remembered.status),offset:archiveListOffset(remembered.offset,size)};
 if(filters.start&&filters.end&&filters.start>filters.end){filters.start="";filters.end=""}
 const initialList=settledRead(api("/backfill/list?"+new URLSearchParams({...filters,limit:size})));
 const [sources,cfg]=await Promise.all([api("/sources"),config||api("/settings")]);if(!archiveHere(n,"history"))return;
 const today=archiveToday(cfg.timezone);const draft=stateGet("archive-history-form",{chat:sources.length===1?sources[0].chat:"",start:archiveAgo(today,7),end:today,limit:5000});
 body.innerHTML=card("创建历史同步任务",'<p class="hint">手动读取某个来源的指定日期消息。每次任务独立保存在历史目录，不影响实时采集开关或保留期限。</p><form id="history-form"><div class="toolbar quick-range"><button type="button" data-h-range="1">今天</button><button type="button" data-h-range="yesterday">昨天</button><button type="button" data-h-range="3">近 3 天</button><button type="button" data-h-range="7">近 7 天</button><button type="button" data-h-range="30">近 30 天</button></div><div class="filters"><label>来源<select name="chat" data-searchable="true" required>'+archiveOptions(sources,draft.chat,"请选择来源")+'</select></label>'+field("开始日期","start",draft.start||archiveAgo(today,7),"date")+field("结束日期","end",draft.end||today,"date")+field("最多扫描条数","limit",draft.limit||5000,"number")+'</div><button class="primary" id="history-submit">开始同步</button></form>')+card("历史同步任务",archiveHistoryToolbar(filters,size))+listScrollTools("history");
 const form=$("#history-form");form.elements.start.required=true;form.elements.end.required=true;form.elements.limit.min="1";form.elements.limit.max="10000";form.elements.limit.required=true;
 let rows=[],polling=false,busy=false,submitting=false,total=0;
 function saveDraft(){stateSet("archive-history-form",formData(form))}
 function showRange(){const today=archiveToday(cfg.timezone);document.querySelectorAll("[data-h-range]").forEach(btn=>{const r=archiveRange(today,btn.dataset.hRange);const selected=r.start===form.elements.start.value&&r.end===form.elements.end.value;btn.classList.toggle("active",selected);btn.setAttribute("aria-pressed",String(selected))})}
 form.addEventListener("input",()=>{saveDraft();showRange()});bindButtons("[data-h-range]",d=>{const range=archiveRange(archiveToday(cfg.timezone),d.hRange);form.elements.start.value=range.start;form.elements.end.value=range.end;saveDraft();showRange()});showRange();
 bindForm("#history-form",async d=>{d.limit=Number(d.limit);if(d.start>d.end)throw Error("开始日期不能晚于结束日期");saveDraft();submitting=true;$("#history-submit").disabled=true;try{const r=await api("/backfill",d);toast(r.reused?"已有相同历史任务，请使用重新同步。":"历史同步已开始")}finally{submitting=false;if(archiveHere(n,"history"))await refresh(true)}});
 function draw(){
  $("#history-submit").disabled=busy||submitting||!sources.length;
  $("#history-result").textContent="共 "+total+" 个任务 · 当前页 "+rows.length+" 个";
  archiveListPagerState("history",total,size,filters.offset);
  const statuses={running:"同步中",complete:"同步完成",failed:"同步失败",interrupted:"已中断"};
  const cell=(label,value,cls="")=>'<td class="wrap '+cls+'" data-label="'+esc(label)+'">'+value+'</td>';
  const heads=["来源","日期范围","状态","同步统计","创建时间","操作"];
  $("#history-list").innerHTML=rows.length?'<div class="table-wrap history-table"><table><thead><tr>'+heads.map(h=>'<th>'+h+'</th>').join("")+'</tr></thead><tbody>'+rows.map(t=>{
   const name=statuses[t.status]||"未知状态";
   const no=t.status==="complete"&&Number(t.scanned||0)===0&&Number(t.count||0)===0?(t.latest_date?"所选日期无消息，最新消息："+dt(t.latest_date):"指定日期内没有可读取的消息"):"";
   const ops='<div class="row history-actions list-action-grid"><button data-history-view="'+esc(t.id)+'" '+(!(t.stored_count??t.count)?"disabled":"")+'>查看记录</button><button data-history-retry="'+esc(t.id)+'" '+(busy||submitting||t.id.startsWith("legacy-")?"disabled":"")+'>重新同步</button><button class="danger" data-history-delete="'+esc(t.id)+'" '+(t.status==="running"?"disabled":"")+'>删除任务</button></div>';
   return '<tr>'+cell("来源",'<strong>'+esc(t.title)+'</strong><br><span class="muted">'+esc(t.chat)+'</span>')+
    cell("日期范围",esc(t.start)+' 至 '+esc(t.end)+'<br><span class="hint">最多扫描 '+Number(t.scan_limit||0)+' 条</span>')+
    cell("状态",archiveBadge(name)+(t.error?'<div class="hint">'+esc(t.error)+'</div>':""))+
    cell("同步统计",'扫描 '+Number(t.scanned||0)+' · 保存 '+Number(t.count||0)+' · 当前保留 '+Number(t.stored_count??t.count??0)+'<br><span class="hint">新增 '+Number(t.new||0)+' · 已存在 '+Number(t.existing||0)+'</span>'+((t.skipped_keyword||t.skipped_restricted)?'<div class="hint">关键词过滤 '+Number(t.skipped_keyword||0)+' · 内容受限 '+Number(t.skipped_restricted||0)+'</div>':"")+(no?'<div class="hint">'+esc(no)+'</div>':"")+(t.limit_reached?'<div class="hint">已达到扫描上限，可缩小日期范围。</div>':""),"history-stats")+
    cell("创建时间",esc(dt(t.created)))+cell("操作",ops,"history-operations")+'</tr>'
  }).join("")+'</tbody></table></div>':empty(filters.chat||filters.status||filters.start||filters.end?"暂无匹配历史任务":"暂无历史同步任务");
  bindButtons("[data-history-view]",d=>{const t=rows.find(x=>x.id===d.historyView);if(!t)return;navigate("archive","records",true,{chat:t.chat,sender:"",q:"",start:t.start,end:t.end,scope:"history",task:t.id,range:"custom",sort:"desc",offset:0})});
  bindButtons("[data-history-retry]",async d=>{await api("/backfill/"+encodeURIComponent(d.historyRetry)+"/retry",{});toast("已重新同步此任务");await refresh(true)});
  bindButtons("[data-history-delete]",d=>{const t=rows.find(x=>x.id===d.historyDelete);if(!t)return;archiveModal("删除历史同步任务",'<p>确定删除「'+esc(t.title)+'」'+esc(t.start)+' 至 '+esc(t.end)+' 的这一次历史同步记录？</p><p class="hint">仅删除本任务的本地数据库记录，不影响实时归档、其他历史任务 或 Telegram 原始消息。</p>',"确认删除",async()=>{const r=await api("/backfill/"+encodeURIComponent(t.id)+"/delete",{});toast("历史同步任务已删除");await refresh(true)},true)});
 }
 function saveList(){stateSet("archive-history-list",filters)}
 let signature="",optionSignature="",sequence=0;
 function updateOptions(options){
  const next=JSON.stringify(options);
  if(next===optionSignature)return;optionSignature=next;
  const sel=$("#history-filter-chat");sel.innerHTML=archiveOptions(options,filters.chat,"全部来源");
  if(filters.chat&&!options.some(x=>String(x.chat)===filters.chat))sel.add(new Option("当前来源（暂无任务）",filters.chat));
  sel.value=filters.chat
 }
 async function refresh(force=false,preloaded=null){
  if(!archiveHere(n,"history")||(!force&&polling))return;
  const request=++sequence;polling=true;
  try{
   const data=preloaded?readSettled(await preloaded):await api("/backfill/list?"+new URLSearchParams({...filters,limit:size}));
   if(!archiveHere(n,"history")||request!==sequence)return;
   filters.offset=data.offset;total=data.total;rows=data.items;busy=data.busy;saveList();updateOptions(data.source_options);
   const next=JSON.stringify([filters,size,rows,total,busy,submitting]);
   if(force||signature!==next){signature=next;draw()}
  }catch(e){if(archiveHere(n,"history")&&request===sequence){$("#history-result").textContent="读取历史任务失败";routeRegionError($("#history-list"),n,e,()=>refresh(true))}}
  finally{if(request===sequence)polling=false}
 }
 function search(){
  const start=$("#history-filter-start").value,end=$("#history-filter-end").value;
  if(start&&end&&start>end){toast("开始日期不能晚于结束日期");return}
  filters={chat:$("#history-filter-chat").value,status:$("#history-filter-status").value,start,end,offset:0};saveList();$("#history-result").textContent="查询中…";refresh(true)
 }
 $("#history-filter-search").onclick=search;
 for(const id of ["history-filter-chat","history-filter-status","history-filter-start","history-filter-end"])$("#"+id).onchange=search;
 $("#history-filter-reset").onclick=()=>{for(const id of ["history-filter-chat","history-filter-status","history-filter-start","history-filter-end"])$("#"+id).value="";search()};
 function jump(value){const p=Math.max(1,Math.min(Math.max(1,Math.ceil(total/size)),Math.trunc(Number(value))||1));filters.offset=(p-1)*size;refresh(true).then(()=>{if(archiveHere(n,"history"))$("#history-result").scrollIntoView({block:"start",behavior:listScrollBehavior()})})}
 archiveBindListPager("history",jump,value=>{if(value===size)return;size=value;stateSet("archive-history-page-size",size);jump(1)},()=>Math.floor(filters.offset/size)+1);
 $("#history-submit").disabled=true;
 await refresh(true,initialList);if(archiveHere(n,"history"))timer=setInterval(()=>{if(!document.hidden&&!document.querySelector(".archive-dialog[open]"))refresh()},2000);
}
function archiveHighlight(value,keyword){
 const v=String(value??""),q=String(keyword||"");if(!q)return esc(v);
 const lower=v.toLowerCase(),key=q.toLowerCase();let pos=0,idx,out="";
 while((idx=lower.indexOf(key,pos))!==-1){out+=esc(v.slice(pos,idx))+"<mark>"+esc(v.slice(idx,idx+q.length))+"</mark>";pos=idx+q.length}
 return out+esc(v.slice(pos))
}
function archiveMessage(m,q){
 const link=/^https:\/\/t\.me\/(?:c\/\d+|[A-Za-z][A-Za-z0-9_]{3,31})\/\d+$/.test(m.link||"")?m.link:"";
 const open=link?'<a class="inline-link" href="'+esc(link)+'" target="_blank" rel="noopener noreferrer">原消息 #'+esc(m.mid)+'</a>':'<span class="hint" title="当前会话无法生成可靠的 Telegram 消息链接">消息 #'+esc(m.mid)+'（无可用链接）</span>';
 const body=m.body?archiveHighlight(m.body,q):"";
 const attachment=m.filename?'<div class="record-attachment">'+archiveHighlight(m.filename,q)+'</div>':"";
 const reply=m.reply_id?'<div class="record-reply"><span class="hint">↳ 回复 #'+esc(m.reply_id)+'</span> '+(m.reply_sender?'<strong>'+archiveHighlight(m.reply_sender,q)+'：</strong>':"")+archiveHighlight(m.reply_text||(m.reply_state==="pending"?"正在补齐原消息…":"原消息未归档或不可访问"),q)+'</div>':"";
 return reply+'<div class="record-content">'+(body||(!attachment?esc("["+m.kind+"]"):""))+attachment+'</div><div class="record-origin">'+open+'</div>';
}
function recordInitialFilters(tz,saved){
 const initial={chat:"",sender:"",q:"",...archiveRange(archiveToday(tz),"7"),range:"7",scope:"all",task:"",sort:"desc",offset:0};
 const filters={...initial,...saved};
 if(!saved.range&&saved.task)filters.range="custom";
 if(!ARCHIVE_RANGES.some(([x])=>x===filters.range))filters.range="7";
 if(filters.range!=="custom")Object.assign(filters,archiveRange(archiveToday(tz),filters.range));
 if(!["all","live","history"].includes(filters.scope))filters.scope="all";
 if(!["asc","desc"].includes(filters.sort))filters.sort="desc";
 return {initial,filters};
}
async function archiveRecords(n,body,config=null){
 const api=routeReader(n),saved=stateGet("archive-records",{})||{},chosenTask=saved.task||"";
 let pageSize=Math.max(1,Math.min(200,Math.trunc(Number(stateGet("archive-page-size",100)))||100));
 const normalizedOffset=value=>Number.isFinite(Number(value))&&Number(value)>=0?Math.floor(Number(value)/pageSize)*pageSize:0;
 const searchPath=f=>"/messages/search?"+new URLSearchParams({...f,limit:pageSize,offset:f.offset||0});
 let sources=[],tasks=[],cfg={timezone:appTimezone},sourcesReady=false,tasksReady=false;
 let {initial,filters}=recordInitialFilters(cfg.timezone,saved);
 filters.offset=normalizedOffset(filters.offset);
 function sourceOptions(){return archiveOptions(!sourcesReady&&filters.chat?[{chat:filters.chat,title:filters.chat}]:sources,filters.chat,sourcesReady?"全部来源":"正在加载来源…")}

 function matchingTasks(){return tasks.filter(t=>!filters.chat||t.chat===filters.chat)}
 function taskOptions(){
  const list=matchingTasks();
  return '<option value="">'+(!tasksReady?"正在加载历史任务…":list.length?"全部历史任务":filters.chat?"该来源暂无历史任务":"暂无历史任务")+'</option>'+(!tasksReady&&filters.task?'<option value="'+esc(filters.task)+'" selected>'+esc(filters.task)+'</option>':'')+list.map(t=>'<option value="'+esc(t.id)+'">'+esc(t.title+" · "+t.start+" 至 "+t.end+" · 创建 "+dt(t.created)+" · #"+t.id.slice(-6))+'</option>').join("");
 }
 body.innerHTML=card("聊天记录",'<form id="record-search"><div class="record-toolbar"><div class="record-keyword">'+field("搜索消息","q",filters.q,"text","输入消息关键词、文件名或发送者")+'</div><label>记录类型<select name="scope"><option value="all">全部记录</option><option value="live">实时归档</option><option value="history">历史同步</option></select></label><label>来源<select name="chat" data-searchable="true">'+sourceOptions()+'</select></label><label class="record-date-range">日期范围<select name="range">'+archiveRangeOptions(filters.range)+'</select><span id="record-date-summary" class="hint record-date-summary"></span></label>'+field("开始日期","start",filters.start,"date")+field("结束日期","end",filters.end,"date")+'<div class="record-search-actions"><button class="primary">搜索</button><button id="record-reset" type="button">重置</button></div></div><div id="record-task-wrap" class="'+(filters.scope==="history"?"":"hidden")+'"><label>历史任务<select name="task">'+taskOptions()+'</select></label></div><div class="toolbar record-export-toolbar"><span id="record-active-filters" class="hint"></span><span class="spacer"></span><button type="button" data-record-export="txt" disabled>导出 TXT</button><button type="button" data-record-export="json" disabled>导出 JSON</button><button type="button" data-record-export="html" disabled>导出 HTML</button></div></form><div id="record-meta-status" class="hint" aria-live="polite"></div><div id="record-result-summary" class="hint" aria-live="polite"></div><div class="table-wrap record-table"><table><thead><tr><th><button id="record-sort" class="table-head-btn" aria-label="切换时间排序">时间 <span id="record-sort-arrow"></span></button></th><th><button id="record-filter" class="table-head-btn" aria-label="筛选来源和发送者">来源 / 发送者 <span class="filter-symbol"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 5h16l-6 7v6l-4 2v-8L4 5Z"/></svg></span></button></th><th>记录类型</th><th>消息</th></tr></thead><tbody id="record-rows"><tr><td colspan="4">'+loadingRegion("正在加载聊天记录…")+'</td></tr></tbody></table></div><div class="record-pagination" aria-label="聊天记录分页"><div class="record-page-controls"><button id="record-prev" type="button">上一页</button><span id="record-page" aria-live="polite"></span><button id="record-next" type="button">下一页</button></div><form id="record-jump-form" class="record-page-input"><label for="record-jump">跳至</label><input id="record-jump" type="number" min="1" max="1" step="1" value="1" required><span>页</span><button type="submit">跳转</button></form><form id="record-size-form" class="record-page-input"><label for="record-size">每页</label><input id="record-size" type="number" min="1" max="200" step="1" value="'+pageSize+'" aria-label="每页条数（1至200）" title="支持 1–200 条" required><span>条</span></form></div>')+listScrollTools("record");
 const form=$("#record-search");
 let total=0,seq=0,searching=0,debounce=null,lastResult="",activeSearch=null;
 const metaErrors=new Map(),metaBusy=new Set();
 function cancelSearch(){if(activeSearch)activeSearch.abort();activeSearch=null}
 function metaStatus(){const el=$("#record-meta-status");el.replaceChildren();for(const [label,retry] of metaErrors){const b=document.createElement("button");b.type="button";b.className="text-button";b.textContent=metaBusy.has(label)?label+"正在重试…":label+"加载失败，重试";b.disabled=metaBusy.has(label);b.onclick=retry;el.append(b)}}
 function syncForm(){
  const matches=matchingTasks();
  if(tasksReady&&filters.task&&!matches.some(t=>t.id===filters.task)){filters.task="";if(filters.scope==="history")setRange("all")}
  const task=form.elements.task;task.innerHTML=taskOptions();task.disabled=filters.scope!=="history"||!tasksReady||!matches.length;const chat=form.elements.chat;const opts=sourceOptions();if(chat.innerHTML!==opts)chat.innerHTML=opts;chat.disabled=!sourcesReady;
  for(const k of ["q","scope","chat","range","task","start","end"]){const v=filters[k]||"";if(form.elements[k].value!==v)form.elements[k].value=v}
  $("#record-task-wrap").classList.toggle("hidden",filters.scope!=="history");
  const all=filters.range==="all";
  form.classList.toggle("record-date-custom",filters.range==="custom");
  $("#record-date-summary").textContent=all?"不限日期":filters.start&&filters.end?filters.start===filters.end?filters.start:filters.start+" 至 "+filters.end:"";
  for(const [key,label] of [["start","开始日期"],["end","结束日期"]]){
    const el=form.elements[key];el.disabled=all;el.parentElement.classList.add("record-date-field");el.parentElement.firstChild.textContent=label+(all?"（不限）":"");
  }
 }
 syncForm();$("#record-prev").disabled=true;$("#record-next").disabled=true;$("#record-jump-form button").disabled=true;
 function save(){stateSet("archive-records",filters)}
 function exportEnabled(on){document.querySelectorAll("[data-record-export]").forEach(el=>el.disabled=!on)}
 function fromForm(){const d=formData(form);for(const k of ["q","scope","chat","range","start","end"])filters[k]=d[k];filters.task=d.scope==="history"?d.task:""}
 function setRange(key){filters.range=key;const dates=archiveRange(archiveToday(cfg.timezone),key);if(dates)Object.assign(filters,dates);else if(!filters.start&&!filters.end)Object.assign(filters,archiveRange(archiveToday(cfg.timezone),"7"))}
 function run(){clearTimeout(debounce);debounce=null;filters.offset=0;syncForm();search().catch(e=>toast(e.message))}
 function selectTask(id){
  const t=matchingTasks().find(x=>x.id===id);filters.task=t?t.id:"";filters.sender="";
  if(t){filters.chat=t.chat;filters.range="custom";filters.start=t.start;filters.end=t.end}
  else{setRange("all")}
 }
 function filterText(){const source=sources.find(x=>x.chat===filters.chat);$("#record-active-filters").textContent=(source?"来源："+source.title:"全部来源")+(filters.sender?" · 发送者："+filters.sender:"");$("#record-filter").classList.toggle("filter-active",Boolean(filters.chat||filters.sender));$("#record-sort-arrow").textContent=filters.sort==="asc"?"↑ 旧→新":"↓ 新→旧"}
 async function search(silent=false){
  if(!archiveHere(n,"records")||silent&&searching)return;
  cancelSearch();const controller=new AbortController();activeSearch=controller;
  if(filters.start&&filters.end&&filters.start>filters.end){exportEnabled(false);throw Error("开始日期不能晚于结束日期")}
  if(filters.range!=="custom"){const range=archiveRange(archiveToday(cfg.timezone),filters.range);if(range.start!==filters.start||range.end!==filters.end){Object.assign(filters,range);syncForm()}}
  save();filterText();if(!silent){exportEnabled(false);$("#record-result-summary").textContent="查询中…"}const current=++seq;searching++;
  let result;
  try{result=await api(searchPath(filters),undefined,controller.signal)}
   catch(e){if(e.name!=="AbortError"&&archiveHere(n,"records")&&current===seq&&!silent){if(!lastResult)$("#record-rows").innerHTML='<tr><td colspan="4">'+empty("读取聊天记录失败，请重试")+'</td></tr>';routeRegionError($("#record-result-summary"),n,e,()=>search().catch(()=>{}))}return}
   finally{searching--;if(activeSearch===controller)activeSearch=null}
  if(!archiveHere(n,"records")||current!==seq||controller.signal.aborted)return;
  total=result.total;
  const signature=JSON.stringify([filters,pageSize,result]);if(silent&&signature===lastResult)return;
  lastResult=signature;
  if(filters.offset>=total&&filters.offset>0){filters.offset=Math.max(0,Math.floor(Math.max(0,total-1)/pageSize)*pageSize);return search()}
  $("#record-result-summary").textContent="共 "+total+" 条记录 · 当前页 "+result.items.length+" 条";
  $("#record-rows").innerHTML=result.items.length?result.items.map(m=>'<tr><td>'+esc(dt(m.date))+'</td><td class="wrap"><strong>'+esc(m.title)+'</strong><br><span class="muted">'+esc(m.sender)+'</span></td><td>'+archiveBadge(m.has_live&&m.has_history?"实时 + 历史":m.scope==="live"?"实时归档":"历史同步")+'</td><td class="record-body">'+archiveMessage(m,filters.q)+'</td></tr>').join(""):'<tr><td colspan="4">'+empty("暂无匹配记录，请调整筛选或同步历史消息")+'</td></tr>';
  const currentPage=Math.floor(filters.offset/pageSize)+1,pageCount=Math.max(1,Math.ceil(total/pageSize));
  $("#record-page").textContent="第 "+currentPage+" / "+pageCount+" 页";
  const jump=$("#record-jump");jump.max=pageCount;if(!silent||document.activeElement!==jump)jump.value=currentPage;
  $("#record-prev").disabled=filters.offset===0;$("#record-next").disabled=filters.offset+pageSize>=total;$("#record-jump-form button").disabled=false;exportEnabled(total>0);
 }
 bindForm("#record-search",async()=>{clearTimeout(debounce);debounce=null;fromForm();filters.offset=0;await search()});
 form.elements.q.oninput=()=>{filters.q=form.elements.q.value;filters.offset=0;save();seq++;cancelSearch();exportEnabled(false);$("#record-result-summary").textContent="正在筛选…";clearTimeout(debounce);debounce=setTimeout(()=>{debounce=null;search().catch(e=>toast(e.message))},300)};
 form.elements.scope.onchange=()=>{filters.scope=form.elements.scope.value;filters.task="";filters.sender="";setRange(filters.scope==="history"?"all":"7");run()};
 form.elements.chat.onchange=()=>{filters.chat=form.elements.chat.value;filters.sender="";if(filters.task&&tasks.find(x=>x.id===filters.task)?.chat!==filters.chat){filters.task="";setRange("all")}run()};
 form.elements.task.onchange=()=>{selectTask(form.elements.task.value);run()};
 form.elements.range.onchange=()=>{setRange(form.elements.range.value);run()};
 for(const key of ["start","end"])form.elements[key].onchange=()=>{filters.range="custom";filters.start=form.elements.start.value;filters.end=form.elements.end.value;run()};
 $("#record-sort").onclick=()=>{filters.sort=filters.sort==="asc"?"desc":"asc";run()};
 function scrollBehavior(){return matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"}
 function jumpPage(value){
  const target=Math.max(1,Math.min(Math.max(1,Math.ceil(total/pageSize)),Math.trunc(Number(value))||1));
  clearTimeout(debounce);debounce=null;filters.offset=(target-1)*pageSize;
  search().then(()=>{if(archiveHere(n,"records"))$("#record-result-summary").scrollIntoView({block:"start",behavior:scrollBehavior()})}).catch(e=>toast(e.message));
 }
 $("#record-prev").onclick=()=>jumpPage(Math.floor(filters.offset/pageSize));
 $("#record-next").onclick=()=>jumpPage(Math.floor(filters.offset/pageSize)+2);
 $("#record-jump-form").onsubmit=e=>{e.preventDefault();jumpPage($("#record-jump").value)};
 function changeSize(){
  const input=$("#record-size");if(!input.checkValidity()){input.reportValidity();return}
  const value=Number(input.value);if(value===pageSize)return;pageSize=value;stateSet("archive-page-size",pageSize);run()
 }
 $("#record-size").onchange=changeSize;$("#record-size-form").onsubmit=e=>{e.preventDefault();changeSize()};
 bindListScroll("record");
 $("#record-reset").onclick=()=>{filters={...initial};run()};
 $("#record-filter").onclick=()=>{
  if(!sourcesReady){toast("正在加载来源，请稍后");return}
  const modal=archiveModal("筛选来源 / 发送者",field("搜索来源","source_q","","text","输入群组或频道名称")+'<label>来源<select name="chat">'+archiveOptions(sources,filters.chat,"全部来源")+'</select></label>'+field("搜索发送者","sender_q","","text","按发送者名称查找")+'<label>发送者<select name="sender"><option value="">全部发送者</option></select></label>',"应用筛选",async d=>{filters.chat=d.chat;filters.sender=d.sender;if(filters.task&&tasks.find(x=>x.id===filters.task)?.chat!==filters.chat){filters.task="";setRange("all")}filters.offset=0;syncForm();await search()});
  const mf=modal.querySelector("form"),chat=mf.elements.chat,sender=mf.elements.sender;let sid=0,debounce;
  async function loadSenders(){
   const id=++sid;const selected=sender.value||filters.sender;const list=await api("/messages/senders?"+new URLSearchParams({chat:chat.value,scope:filters.scope,task:tasks.find(x=>x.id===filters.task)?.chat===chat.value?filters.task:"",q:mf.elements.sender_q.value}));if(id!==sid||!modal.open)return;
   sender.innerHTML='<option value="">全部发送者</option>'+list.map(x=>'<option value="'+esc(x.sender)+'" '+(x.sender===selected?"selected":"")+'>'+esc(x.sender)+" ("+x.n+")</option>").join("")
  }
  mf.elements.source_q.oninput=()=>{const q=mf.elements.source_q.value.toLowerCase(),old=chat.value;chat.innerHTML=archiveOptions(sources.filter(x=>x.title.toLowerCase().includes(q)||x.chat.includes(q)),old,"全部来源");loadSenders().catch(e=>toast(e.message))};
  chat.onchange=()=>loadSenders().catch(e=>toast(e.message));mf.elements.sender_q.oninput=()=>{clearTimeout(debounce);debounce=setTimeout(()=>loadSenders().catch(e=>toast(e.message)),250)};loadSenders().catch(e=>toast(e.message));
 };
 bindButtons("[data-record-export]",async d=>{if(!total)throw Error("没有可导出的记录");const res=await fetch(apiPath("/messages/export")+"?"+new URLSearchParams({...filters,format:d.recordExport}),{credentials:"same-origin"});if(!res.ok){const data=await res.json();if(res.status===401)showLogin();throw Error(data.detail||"导出失败")}const url=URL.createObjectURL(await res.blob()),a=document.createElement("a");a.href=url;a.download="tg-hub-export."+d.recordExport;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);toast("导出完成")});
 // Metadata and message page load independently; only a verified filter correction
 // causes a replacement query. Never overwrite a newer typed/custom filter.
 async function loadMeta(label,read,apply){
  if(metaBusy.has(label))return;metaBusy.add(label);metaStatus();
  try{const value=await read();if(!archiveHere(n,"records"))return;metaErrors.delete(label);apply(value);metaStatus()}
  catch(e){if(!archiveHere(n,"records")||e.name==="AbortError")return;metaErrors.set(label,()=>loadMeta(label,read,apply));metaStatus()}
  finally{metaBusy.delete(label);if(archiveHere(n,"records"))metaStatus()}
 }
 const reloadSources=()=>loadMeta("来源",()=>api("/archive/sources"),value=>{
  sources=value;sourcesReady=true;const prior=searchPath(filters);
  if(filters.chat&&!sources.some(x=>x.chat===filters.chat))filters.chat="";
  syncForm();filterText();
  if(prior!==searchPath(filters)&&!debounce)search().catch(e=>toast(e.message));
 });
 const reloadTasks=()=>loadMeta("历史任务",()=>api("/backfill"+(chosenTask?"?include_task="+encodeURIComponent(chosenTask):"")),value=>{
  tasks=value;tasksReady=true;const prior=searchPath(filters);
  if(filters.task&&(!tasks.some(x=>x.id===filters.task&&(!filters.chat||x.chat===filters.chat))||filters.scope!=="history")){filters.task="";if(filters.scope==="history")setRange("all")}
  if(filters.task)filters.chat=tasks.find(x=>x.id===filters.task).chat;
  syncForm();filterText();if(prior!==searchPath(filters)&&!debounce)search().catch(e=>toast(e.message));
 });
 const reloadConfig=()=>loadMeta("日期设置",()=>{const request=config||api("/settings");config=null;return request},value=>{const prior=searchPath(filters);cfg=value;initial=recordInitialFilters(cfg.timezone,{}).initial;
  if(filters.range!=="custom"){const dates=archiveRange(archiveToday(cfg.timezone),filters.range);if(dates)Object.assign(filters,dates)}
  syncForm();if(prior!==searchPath(filters)&&!debounce)search().catch(e=>toast(e.message));
 });
 // The search form is interactive before any of these reads settles.
 search().catch(e=>toast(e.message));reloadSources();reloadTasks();reloadConfig();
 if(archiveHere(n,"records"))timer=setInterval(()=>{if(!document.hidden&&!searching&&!debounce&&!document.querySelector(".archive-dialog[open]")&&filters.offset===0&&filters.sort==="desc"&&filters.scope!=="history"&&!document.activeElement?.matches('input[type=date]'))search(true).catch(()=>{})},2000);

}
