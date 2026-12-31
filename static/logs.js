"use strict";
// Unified, independently filtered runtime/automation logs. Page and scroll
// components are shared with the download and automation management screens.
const LOG_TABS = [["system","系统运行日志"],["forward","自动转发日志"],["schedule","定时任务日志"]];
const LOG_SYSTEM_STATUS = [["","全部级别"],["info","信息"],["warning","警告"],["error","错误"]];
const LOG_AUTO_STATUS = [["","全部状态"],["sent","成功"],["uncertain","结果待确认"],["sending","执行中"],["failed","失败"],["info","信息"],["warning","警告"],["error","错误"]];
function logStatus(value, automation=false){
 const names={info:"信息",warning:"警告",error:"错误",sent:automation?"成功":"已发送",uncertain:"结果待确认",sending:"执行中",failed:"失败"};
 const tone=value==="sent"||value==="info"?"ok":value==="warning"||value==="uncertain"?"log-warning":["error","failed"].includes(value)?"bad":"";
 return '<span class="badge '+tone+'">'+esc(names[value]||value||"—")+'</span>';
}
function logKind(kind){
 const names={account:"账号连接",auth:"账号认证",archive:"聊天归档",download:"下载中心",forward:"自动转发",schedule:"定时任务",system:"系统",maintenance:"存储维护",workspace:"工作空间",config:"配置管理",bot:"机器人",telegram:"Telegram"};
 return names[kind]||kind||"—";
}
function logDate(value,tz){
 if(!value)return "—";
 try{return new Intl.DateTimeFormat("zh-CN",{timeZone:tz,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"}).format(new Date(value))}
 catch{return dt(value)}
}
function logPeer(id,title){
 if(!id&&!title)return '<span class="muted">—</span>';
 return title?'<strong>'+esc(title)+'</strong>'+(id?'<br><span class="muted">'+esc(id)+'</span>':""):esc(id);
}
async function renderLogs(n){
 const tab=LOG_TABS.some(([key])=>key===logTab)?logTab:"system",isSystem=tab==="system",isForward=tab==="forward",prefix="log";
 const title=LOG_TABS.find(([key])=>key===tab)[1],statusOptions=isSystem?LOG_SYSTEM_STATUS:LOG_AUTO_STATUS;
 let size=Math.max(1,Math.min(200,Math.trunc(Number(stateGet("log-page-size",50)))||50));
 let current=1,pages=1,summary=null,busy=false,seq=0,signature="",tz="Asia/Shanghai",applied={start:"",end:"",status:"",task:"",module:""},taskSignature="",moduleSignature="",level="";
 const $l=id=>$("#log-"+id);
 const tools='<div class="toolbar"><button class="primary" id="log-search" type="submit">查询</button><button id="log-reset" type="button">重置</button><button id="log-refresh" type="button">刷新</button><span class="spacer"></span><button class="danger" id="log-prune" type="button">清理日志</button></div>';
 if(!put(n,'<div class="archive-tabs" role="tablist" aria-label="运行日志">'+LOG_TABS.map(([key,name])=>'<button role="tab" type="button" aria-selected="'+(key===tab)+'" data-log-tab="'+key+'" class="'+(key===tab?"active":"")+'">'+esc(name)+'</button>').join("")+'</div>'+
 card(title,'<p class="hint">'+(isSystem?"按应用模块记录连接、归档、下载及维护情况。":"一次发送仅显示一条执行记录；历史名称和会话信息优先显示执行时的快照。")+'</p><form id="log-filter">'+(isSystem?'<div class="log-level-toolbar" role="group" aria-label="日志级别">'+LOG_SYSTEM_STATUS.map(([k,v])=>'<button type="button" data-log-level="'+k+'" aria-pressed="'+(k===""?"true":"false")+'" class="'+(k===""?"active":"")+'">'+esc(k?v:"全部") +'</button>').join("")+'</div>':"")+'<div class="filters"><label class="field">日期范围<select id="log-range" aria-label="选择日期范围">'+archiveRangeOptions("all")+'</select></label>'+(isSystem?'<label class="field">日志模块<select id="log-module"><option value="">全部模块</option></select></label>':'<label class="field">执行状态<select id="log-status" aria-label="筛选状态">'+statusOptions.map(([k,v])=>'<option value="'+k+'">'+esc(v)+'</option>').join("")+'</select></label>')+(isSystem?"":'<label class="field">'+(isForward?"转发规则":"定时任务")+'<select id="log-task" aria-label="筛选任务"><option value="">全部任务</option></select></label>')+
 '<label class="field hidden" id="log-start-wrap">开始日期<input id="log-start" type="date" aria-label="开始日期"></label><label class="field hidden" id="log-end-wrap">结束日期<input id="log-end" type="date" aria-label="结束日期"></label></div><p id="log-date-note" class="hint"></p>'+tools+'</form><div id="log-result" class="hint" aria-live="polite"></div><div id="log-table"></div>'+listPager(prefix,size))+listScrollTools(prefix)))return;
 bindButtons("[data-log-tab]",d=>navigate("logs",d.logTab));
 bindListScroll(prefix);
 function drawTasks(rows){
  if(isSystem)return;
  const el=$l("task"),old=el.value;
  const next=JSON.stringify(rows);
  if(next===taskSignature||document.activeElement===el)return;
  taskSignature=next;el.replaceChildren(new Option("全部任务",""));
  for(const row of rows)el.add(new Option(row.name||row.id,row.id));
  if(old&&!rows.some(r=>r.id===old))el.add(new Option("已删除 / 已清理任务",old));
  el.value=old;
 }
 function drawModules(modules){
  if(!isSystem)return;const el=$l("module"),old=el.value,next=JSON.stringify(modules);
  if(next===moduleSignature||isSelectMenuOpen())return;
  moduleSignature=next;el.replaceChildren(new Option("全部模块",""));
  for(const kind of modules)el.add(new Option(logKind(kind),kind));
  if(old&&!modules.includes(old))el.add(new Option(logKind(old),old));el.value=old
 }
 function displayLevels(){for(const b of document.querySelectorAll("[data-log-level]")){b.classList.toggle("active",b.dataset.logLevel===level);b.setAttribute("aria-pressed",String(b.dataset.logLevel===level))}}
 function dateNote(){
  const range=$l("range").value,a=$l("start").value,b=$l("end").value;
  const details=range==="all"?"不限日期":a&&b?(a===b?a:a+" 至 "+b):a?"自 "+a:b?"截至 "+b:"不限日期";
  $l("date-note").textContent=details+" · 时区 "+tz;
 }
 function draw(){
  if(!summary)return;
  $l("result").textContent="共 "+summary.total+" 条日志 · 当前页 "+summary.items.length+" 条";
  $l("page").textContent="第 "+current+" / "+pages+" 页";
  $l("prev").disabled=current<=1;$l("next").disabled=current>=pages;$l("jump").max=pages;
  if(document.activeElement!==$l("jump"))$l("jump").value=current;
  drawTasks(summary.tasks||[]);drawModules(summary.modules||[]);
  const heads=isSystem?["级别","时间","模块","详情"]:isForward?["时间","转发规则","来源","目标","执行状态","详情"]:["时间","定时任务","目标","执行状态","详情"];
  const cell=(label,content,cls="")=>'<td data-label="'+label+'" class="wrap '+cls+'">'+content+'</td>';
  $l("table").innerHTML=summary.items.length?'<div class="table-wrap log-table '+(isSystem?"log-system-table":isForward?"log-forward-table":"log-schedule-table")+'"><table><thead><tr>'+heads.map(h=>'<th>'+esc(h)+'</th>').join("")+'</tr></thead><tbody>'+summary.items.map(x=>{
    const time=cell("时间",esc(logDate(x.date,tz)));
    const status=cell(isSystem?"级别":"执行状态",logStatus(x.status,!isSystem));
    const details=cell("详情",'<div class="log-detail">'+esc(x.detail||"—")+'</div>');
    if(isSystem)return '<tr>'+status+time+cell("模块",esc(logKind(x.kind)))+details+'</tr>';
    const task=cell(isForward?"转发规则":"定时任务",x.task_id?'<strong>'+esc(x.name||x.task_id)+'</strong>':'<span class="muted">运行事件</span>');
    return '<tr>'+time+task+(isForward?cell("来源",logPeer(x.source,x.source_title)):"")+cell("目标",logPeer(x.target,x.target_title))+status+details+'</tr>';
   }).join("")+'</tbody></table></div>':empty("暂无匹配日志");
  dateNote();
 }
 async function load(force=false){
  if(n!==refreshVersion||(!force&&busy))return;
  const stamp=++seq;busy=true;
  try{
   const data=await api("/logs?"+new URLSearchParams({tab,page:current,page_size:size,...applied}));
   if(n!==refreshVersion||stamp!==seq)return;
   summary=data;current=data.page;pages=data.pages;tz=data.timezone||tz;
   const next=JSON.stringify(data);if(force||next!==signature){signature=next;draw()}
  }finally{if(stamp===seq)busy=false}
 }
 function preset(){
  const range=$l("range").value,custom=range==="custom";
  $l("start-wrap").classList.toggle("hidden",!custom);
  $l("end-wrap").classList.toggle("hidden",!custom);
  if(!custom){
   const r=archiveRange(archiveToday(tz),range);
   $l("start").value=r.start;$l("end").value=r.end;
  }
  dateNote();
 }
 function search(){
  const start=$l("start").value,end=$l("end").value;
  if(start&&end&&start>end){toast("开始日期不能晚于结束日期");return}
  applied={start,end,status:isSystem?level:$l("status").value,task:isSystem?"":$l("task").value,module:isSystem?$l("module").value:""};
  current=1;load(true).catch(e=>toast(e.message));
 }
 function jump(v){
  current=Math.max(1,Math.min(pages,Math.trunc(Number(v))||1));
  load(true).then(()=>{if(n===refreshVersion)$l("result").scrollIntoView({block:"start",behavior:listScrollBehavior()})}).catch(e=>toast(e.message));
 }
 function changeSize(){
  const el=$l("size");if(!el.checkValidity())return;
  const value=Number(el.value);if(value===size)return;size=value;stateSet("log-page-size",size);jump(1);
 }
 $l("prev").onclick=()=>jump(current-1);$l("next").onclick=()=>jump(current+1);
 $l("jump-form").onsubmit=e=>{e.preventDefault();jump($l("jump").value)};
 $l("size").onchange=changeSize;$l("size-form").onsubmit=e=>{e.preventDefault();changeSize()};
 $l("filter").onsubmit=e=>{e.preventDefault();preset();search()};
 $l("range").onchange=()=>{preset();if($l("range").value!=="custom")search()};
 if(isSystem){$l("module").onchange=search;bindButtons("[data-log-level]",d=>{level=d.logLevel;displayLevels();search()})}else{$l("status").onchange=search;$l("task").onchange=search}
 $l("start").onchange=dateNote;$l("end").onchange=dateNote;
 $l("reset").onclick=()=>{$l("range").value="all";if(isSystem){level="";displayLevels();$l("module").value=""}else{$l("status").value="";$l("task").value=""}preset();search()};
 $l("refresh").onclick=()=>load(true).catch(e=>toast(e.message));
 $l("prune").onclick=()=>{
  archiveModal("清理"+title,'<p>清理当前账号的'+esc(title)+'，不会删除配置、下载文件、Telegram 会话或聊天归档。自动化执行记录的去重键及最后执行状态仍保留。</p><label class="field">清理范围<select name="days"><option value="30">超过 30 天</option><option value="7">超过 7 天</option><option value="1">超过 1 天</option><option value="0">全部已结束日志</option></select></label><p class="hint">正在执行中的任务记录不会被清理。本操作无法恢复日志显示。</p>',"确认清理",async d=>{
    const r=await api("/logs/prune",{tab,days:Number(d.days)});toast("已清理 "+Number(r[tab]||0)+" 条日志");current=1;await load(true);
  },true)
 };
 await load(true);
 if(n===refreshVersion)timer=setInterval(()=>{if(current===1&&document.visibilityState==="visible"&&!document.querySelector("dialog[open]"))load().catch(()=>{})},5000);
}
