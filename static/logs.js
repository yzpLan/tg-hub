"use strict";
// One retained log stream, compact severity/type controls, shared pagination.
const LOG_LEVELS=[["","全部"],["info","信息"],["warning","警告"],["error","错误"]];
const LOG_PRIMARY_TYPES=[["","全部日志"],["system","系统日志"],["schedule","定时任务日志"],["forward","转发日志"],["download","下载日志"]];
function logStatus(value){
 const names={info:"信息",warning:"警告",error:"错误",sent:"成功",uncertain:"结果待确认",sending:"执行中",failed:"失败"};
 const tone=value==="sent"||value==="info"?"ok":value==="warning"||value==="uncertain"?"log-warning":["error","failed"].includes(value)?"bad":"";
 return '<span class="badge '+tone+'">'+esc(names[value]||value||"—")+'</span>';
}
function logKind(kind){
 const names={account:"账号连接",auth:"账号认证",archive:"聊天归档",download:"下载中心",forward:"自动转发",schedule:"定时任务",system:"系统运行",maintenance:"存储维护",workspace:"工作空间",config:"配置管理",bot:"机器人",telegram:"Telegram"};
 return names[kind]||kind||"—";
}
function logDate(value,tz){
 if(!value)return "—";
 try{return new Intl.DateTimeFormat("zh-CN",{timeZone:tz,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23",...(/\.\d+/.test(value)?{fractionalSecondDigits:3}:{})}).format(new Date(value))}
 catch{return dt(value)}
}
function logContext(x){
 const bits=[];
 if(x.task_id)bits.push('<strong>'+esc(x.kind==="forward"?"规则：":"任务：")+esc(x.name||x.task_id)+'</strong>');
 const peer=(label,id,title)=>{if(id||title)bits.push('<span>'+esc(label)+(title?esc(title)+(id?' <span class="muted">('+esc(id)+')</span>':""):esc(id))+'</span>')};
 peer("来源：",x.source,x.source_title);peer("目标：",x.target,x.target_title);
 if(x.origin==="dispatch")bits.push('<span>执行：'+logStatus(x.status)+'</span>');
 return bits.length?'<div class="log-context">'+bits.join("")+'</div>':"";
}
function logCategory(kind){
 return ["forward","schedule","download"].includes(kind)?kind:"system";
}
function logCategoryCell(kind){
 const category=logCategory(kind),label=LOG_PRIMARY_TYPES.find(([key])=>key===category)?.[1]||"系统日志";
 return esc(label)+(category==="system"&&kind!=="system"?'<div class="hint log-module">'+esc(logKind(kind))+'</div>':"");
}
async function renderLogs(n){
 const api=routeReader(n);
 const prefix="log",initialKind=LOG_PRIMARY_TYPES.some(([k])=>k===logTab)?logTab:"";
 let size=Math.max(1,Math.min(200,Math.trunc(Number(stateGet("log-page-size",50)))||50));
 let current=1,pages=1,summary=null,busy=false,seq=0,signature="",tz=appTimezone,level="",history=false,clearing=false;
 let cursor=stateGet("log-live-cursor",null);
 if(!cursor||!Number.isSafeInteger(cursor.event)||!Number.isSafeInteger(cursor.dispatch)||cursor.event<0||cursor.dispatch<0)cursor=null;
 let applied={kind:initialKind,start:"",end:"",status:"",task:""},taskSignature="";
 const $l=id=>$("#log-"+id);
 const dateFilters='<div id="log-advanced" class="hidden"><div class="filters"><label class="field">日期范围<select id="log-range" aria-label="选择日期范围">'+archiveRangeOptions("all")+'</select></label><label class="field hidden" id="log-task-wrap">自动化任务<select id="log-task" aria-label="筛选任务"><option value="">全部任务</option></select></label><label class="field hidden" id="log-start-wrap">开始日期<input id="log-start" type="date" aria-label="开始日期"></label><label class="field hidden" id="log-end-wrap">结束日期<input id="log-end" type="date" aria-label="结束日期"></label></div><div class="toolbar"><button id="log-search" class="primary" type="submit">应用筛选</button><button id="log-reset-date" type="button">重置日期</button><span id="log-date-note" class="hint"></span></div></div>';
 const toolbar='<div class="log-toolbar"><h2 class="log-toolbar-title">实时日志</h2><div class="log-level-toolbar" role="group" aria-label="日志级别">'+LOG_LEVELS.map(([k,v])=>'<button type="button" data-log-level="'+k+'" aria-pressed="'+(k===""?"true":"false")+'" class="'+(k===""?"active":"")+'">'+esc(v)+'</button>').join("")+'</div><select id="log-type" aria-label="日志类型">'+LOG_PRIMARY_TYPES.map(([k,v])=>'<option value="'+esc(k)+'">'+esc(v)+'</option>').join("")+'</select><button type="button" id="log-filters-toggle" aria-expanded="false" aria-controls="log-advanced">日期 / 任务</button><span class="spacer"></span><button type="button" id="log-prune" title="仅清空实时显示，不删除历史">清理日志</button><button type="button" id="log-view-all" class="primary">查看历史</button></div>';
 if(!put(n,'<section class="card log-panel"><div class="card-content"><form id="log-filter">'+toolbar+dateFilters+'</form><div id="log-result" class="hint" aria-live="polite"></div><div id="log-table">'+loadingRegion("正在加载日志…")+'</div>'+listPager(prefix,size)+'</div></section>'+listScrollTools(prefix)))return;
 bindListScroll(prefix);
 $l("type").value=initialKind;
 function displayLevels(){
  for(const b of document.querySelectorAll("[data-log-level]")){b.classList.toggle("active",b.dataset.logLevel===level);b.setAttribute("aria-pressed",String(b.dataset.logLevel===level))}
 }
 function drawTasks(rows){
  const el=$l("task"),old=el.value,kind=$l("type").value,enabled=kind==="forward"||kind==="schedule";
  $l("task-wrap").classList.toggle("hidden",!enabled);
  if(!enabled){el.value="";return}
  // Do not overwrite a user's open picker during automatic refresh.
  const next=JSON.stringify([kind,rows]);
  if(next===taskSignature||document.activeElement===el||isSelectMenuOpen())return;
  taskSignature=next;el.replaceChildren(new Option("全部任务",""));
  for(const row of rows)el.add(new Option(row.name||row.id,row.id));
  if(old&&!rows.some(r=>r.id===old))el.add(new Option("已删除 / 已清理任务",old));
  el.value=old;
 }
 function dateNote(){
  const a=$l("start").value,b=$l("end").value,range=$l("range").value;
  const detail=range==="all"?"不限日期":a&&b?(a===b?a:a+" 至 "+b):a?"自 "+a:b?"截至 "+b:"不限日期";
  $l("date-note").textContent=detail;
 }
 function markAdvanced(){
  const active=Boolean(applied.start||applied.end||applied.task);
  $l("filters-toggle").textContent=active?"日期 / 任务 · 已筛选":"日期 / 任务";
 }
 function setAdvanced(open){
  $l("advanced").classList.toggle("hidden",!open);
  $l("filters-toggle").setAttribute("aria-expanded",String(open));
 }
 function draw(){
  if(!summary)return;
  $l("result").textContent=(history?"共 ":cursor?"清空后新增 ":"最近 ")+summary.total+" 条日志 · 当前页 "+summary.items.length+" 条";
  $l("page").textContent="第 "+current+" / "+pages+" 页";
  $l("prev").disabled=current<=1;$l("next").disabled=current>=pages;$l("jump").max=pages;
  if(document.activeElement!==$l("jump"))$l("jump").value=current;
  drawTasks(summary.tasks||[]);
  const heads=["级别","时间","类型","详情"];
  const cell=(label,content,cls="")=>'<td data-label="'+label+'" class="wrap '+cls+'">'+content+'</td>';
  $l("table").innerHTML=summary.items.length?'<div class="table-wrap log-table log-unified-table"><table><thead><tr>'+heads.map(h=>'<th>'+esc(h)+'</th>').join("")+'</tr></thead><tbody>'+summary.items.map(x=>{
    const severity=x.level||(["warning","uncertain"].includes(x.status)?"warning":["error","failed"].includes(x.status)?"error":"info");
    return '<tr>'+cell("级别",logStatus(severity))+cell("时间",esc(logDate(x.date,tz)))+cell("类型",logCategoryCell(x.kind))+cell("详情",'<div class="log-detail">'+esc(x.detail||"—")+'</div>'+logContext(x))+'</tr>';
   }).join("")+'</tbody></table></div>':empty(history?"暂无匹配日志":cursor?"等待新日志…":"暂无实时日志");
  dateNote();markAdvanced();
 }
 async function load(force=false){
  if(n!==refreshVersion||(!force&&(busy||clearing)))return;
  const stamp=++seq;busy=true;
  try{
   const params={page:current,page_size:size,...applied};
   if(!history){params.live="true";if(cursor){params.event_after=cursor.event;params.dispatch_after=cursor.dispatch}}
   const data=await api("/logs?"+new URLSearchParams(params));
   if(n!==refreshVersion||stamp!==seq)return;
   summary=data;current=data.page;pages=data.pages;tz=data.timezone||tz;
   const next=JSON.stringify(data);if(force||next!==signature){signature=next;draw()}
  }finally{if(stamp===seq)busy=false}
 }
 function preset(){
  const range=$l("range").value,custom=range==="custom";
  $l("start-wrap").classList.toggle("hidden",!custom);
  $l("end-wrap").classList.toggle("hidden",!custom);
  if(!custom){const r=archiveRange(archiveToday(tz),range);$l("start").value=r.start;$l("end").value=r.end}
  dateNote();
 }
 function search(){
  const start=$l("start").value,end=$l("end").value,kind=$l("type").value;
  if(start&&end&&start>end){toast("开始日期不能晚于结束日期");return}
  applied={kind,start,end,status:level,task:kind==="forward"||kind==="schedule"?$l("task").value:""};
  current=1;markAdvanced();load(true).catch(e=>toast(e.message));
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
 bindButtons("[data-log-level]",d=>{level=d.logLevel;displayLevels();search()});
 $l("type").onchange=()=>{$l("task").replaceChildren(new Option("全部任务",""));taskSignature="";drawTasks([]);search()};
 $l("task").onchange=search;$l("task").onblur=()=>{if(summary)drawTasks(summary.tasks||[])};
 $l("range").onchange=()=>{preset();if($l("range").value!=="custom")search()};
 $l("start").onchange=dateNote;$l("end").onchange=dateNote;
 $l("reset-date").onclick=()=>{$l("range").value="all";$l("task").value="";preset();search()};
 $l("filters-toggle").onclick=()=>setAdvanced($l("advanced").classList.contains("hidden"));
 function switchMode(){
  history=!history;current=1;summary=null;signature="";
  document.querySelector(".log-toolbar-title").textContent=history?"历史日志":"实时日志";
  $l("view-all").textContent=history?"返回实时":"查看历史";
  $l("prune").classList.toggle("hidden",history);
  setAdvanced(false);$l("task").value="";$l("range").value="all";preset();taskSignature="";
  $l("table").innerHTML=empty("正在加载日志…");$l("result").textContent="";
  search();
 }
 $l("view-all").onclick=()=>{if(!clearing)switchMode()};
 $l("prune").onclick=async()=>{
  if(history||clearing)return;
  clearing=true;$l("prune").disabled=true;$l("view-all").disabled=true;seq++;busy=false;
  try{
   const boundary=await api("/logs/cursor");
   if(n!==refreshVersion)return;
   if(!Number.isSafeInteger(boundary.event)||!Number.isSafeInteger(boundary.dispatch))throw Error("无法读取实时日志游标");
   cursor=boundary;stateSet("log-live-cursor",cursor);
   current=1;summary=null;signature="";
   $l("table").innerHTML=empty("等待新日志…");$l("result").textContent="清空后新增 0 条日志";
   toast("已清空实时显示，历史日志保留");await load(true);
  }catch(e){if(n===refreshVersion)toast(e.message)}
  finally{clearing=false;if(n===refreshVersion){$l("prune").disabled=false;$l("view-all").disabled=false}}
 };
 await load(true).catch(e=>{const retry=()=>load(true).catch(err=>routeRegionError($l("table"),n,err,retry));routeRegionError($l("table"),n,e,retry)});
 if(n===refreshVersion)timer=setInterval(()=>{if(!history&&!clearing&&current===1&&document.visibilityState==="visible"&&!document.querySelector("dialog[open]")&&!isSelectMenuOpen())load().catch(()=>{})},5000);
}
