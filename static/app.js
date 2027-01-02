"use strict";
const $=s=>document.querySelector(s), esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const paths={"home":"<path d=\"M3 11 12 3l9 8\"/><path d=\"M5 10v10h5v-6h4v6h5V10\"/>","accounts":"<circle cx=\"12\" cy=\"8\" r=\"3.5\"/><path d=\"M5 21v-2a7 7 0 0 1 14 0v2\"/>","archive":"<path d=\"M4 4h16v13H9l-5 4V4Z\"/><path d=\"M8 8h8M8 12h5\"/>","downloads":"<path d=\"M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4\"/>","forward":"<path d=\"m14 5 6 5-6 5v-4h-3a7 7 0 0 0-7 7v-2a10 10 0 0 1 10-9V5Z\"/>","schedule":"<circle cx=\"12\" cy=\"12\" r=\"8.5\"/><path d=\"M12 7v5l3 2\"/>","logs":"<rect x=\"5\" y=\"3\" width=\"14\" height=\"18\" rx=\"2\"/><path d=\"M9 7h6M9 11h6M9 15h6\"/>","settings":"<path d=\"M10 3h4l.5 3 2 .9 2.8-1.2 2 3.5-2.3 2 .1 2.2 2.2 2-2 3.5-2.9-1.1-1.8 1-.6 3h-4l-.6-3-1.8-1-2.9 1.1-2-3.5 2.2-2 .1-2.2-2.3-2 2-3.5L7.8 7l2-.9.2-3Z\"/><circle cx=\"12\" cy=\"12\" r=\"2.7\"/>","check":"<circle cx=\"12\" cy=\"12\" r=\"9\"/><path d=\"m8 12 3 3 5-6\"/>","layers":"<path d=\"m12 3 9 5-9 5-9-5 9-5ZM3 12l9 5 9-5M3 16l9 5 9-5\"/>","storage":"<rect x=\"3\" y=\"5\" width=\"18\" height=\"6\" rx=\"2\"/><rect x=\"3\" y=\"13\" width=\"18\" height=\"6\" rx=\"2\"/><path d=\"M16 8h2M16 16h2\"/>","sun":"<circle cx=\"12\" cy=\"12\" r=\"4\"/><path d=\"M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M19 5l-1.5 1.5m-11 11L5 19\"/>","moon":"<path d=\"M21 13.5a9 9 0 0 1-10.5-10.5A9 9 0 1 0 21 13.5Z\"/>","logout":"<path d=\"M10 4H4v16h6m5-4 5-4-5-4m-6 4h11\"/>","arrow":"<path d=\"M9 6l6 6-6 6\"/>","logo":"<path d=\"M5 7h9l-3 4H5a2 2 0 1 1 0-4ZM19 17h-9l3-4h6a2 2 0 1 1 0 4Z\"/><path d=\"m15 5 3 3-3 3M9 19l-3-3 3-3\"/>","menu":"<path d=\"M4 6h16M4 12h16M4 18h16\"/>","close":"<path d=\"m6 6 12 12M6 18 18 6\"/>"};
const icon=(name,cls="")=>'<svg class="'+cls+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+(paths[name]||paths.layers)+'</svg>';
const pages=[["home","home","仪表盘"],["accounts","accounts","账号管理"],["archive","archive","聊天记录"],["downloads","downloads","下载中心"],["forward","forward","自动转发"],["schedule","schedule","定时任务"],["ai","archive","AI 助手"],["logs","logs","运行日志"],["settings","settings","系统设置"]];
let csrf="",page="home",archiveTab="sources",logTab="all",timer=null,preview=null,listOffset=0,selectedFilter={},refreshVersion=0;
const workspaceId=(()=>{const id=new URLSearchParams(location.search).get("workspace")||localStorage.getItem("tghub-workspace")||"main";return /^(main|[0-9a-f]{16})$/.test(id)?id:"main"})();
const workspaceStatePrefix=workspaceId==="main"?"tghub:":"tghub:"+workspaceId+":";
let workspaceList=[],workspaceTimer=null,workspaceRefreshBusy=false,workspaceAdding=false;
let aiRequestState=null,aiRetry=null,aiViewCleanup=null,aiClearPromise=null;
function stopAiView(){if(aiViewCleanup){aiViewCleanup();aiViewCleanup=null}}
function apiPath(path){return (workspaceId==="main"||/^\/(login|logout|session|admin\/profile|workspaces)(?:\/|$)/.test(path)?"":"/w/"+workspaceId)+"/api"+path}
function workspaceName(r){return r.label||r.username||r.name||(r.id==="main"?"默认账号":"新账号")}
function orderedWorkspaces(){return [...workspaceList].sort((a,b)=>Number(b.id===workspaceId)-Number(a.id===workspaceId))}
async function copyValue(value,label="复制内容"){
 const text=String(value??"");if(!text||text==="—")return;
 try{await navigator.clipboard.writeText(text);toast("已复制");return}catch{}
 const el=document.createElement("textarea");el.value=text;el.className="download-copy-buffer";(document.querySelector("dialog[open]:last-of-type")||document.body).append(el);
 el.select();let ok=false;try{ok=document.execCommand("copy")}catch{}el.remove();
 if(ok){toast("已复制");return}
 const d=archiveModal(label,'<label class="field">请手动复制<input readonly value="'+esc(text)+'"></label>',"完成",async()=>{});
 d.querySelector("input").focus();d.querySelector("input").select()
}
function switchWorkspace(id,route="home"){if(!/^(main|[0-9a-f]{16})$/.test(id))return;localStorage.setItem("tghub-workspace",id);location.assign("/?workspace="+encodeURIComponent(id)+"#"+route)}
function renderWorkspaceSelect(){
 const s=$("#workspace-select");
 s.replaceChildren();
 for(const r of orderedWorkspaces().filter(x=>x.state==="active")){const opt=document.createElement("option");opt.value=r.id;opt.textContent=workspaceName(r);opt.dataset.avatar=[...workspaceName(r)][0]?.toUpperCase()||"T";s.append(opt)}
 s.value=workspaceId;
 const current=workspaceList.find(r=>r.id===workspaceId),id=String(current?.user_id||""),name=current?workspaceName(current):"读取中…";
 const nameElement=$("#workspace-name");nameElement.textContent=name;nameElement.title=name;
 $("#workspace-avatar").textContent=current?([...name.trim()][0]?.toUpperCase()||"T"):"T";
 const detail=$("#workspace-detail");detail.querySelector(".workspace-id-text").textContent=id?"ID "+id:"尚未登录 Telegram";detail.disabled=!id;detail.title=id?"点击复制 Telegram 用户 ID":"尚未登录 Telegram";detail.onclick=()=>copyValue(id,"复制 Telegram 用户 ID");
}
async function loadWorkspaces(){
 const list=await api("/workspaces");
 const labels=r=>JSON.stringify(r.map(x=>[x.id,x.state,workspaceName(x),x.user_id]));
 const changed=labels(workspaceList)!==labels(list);workspaceList=list;
 if(changed)renderWorkspaceSelect();
 return workspaceList
}
async function refreshWorkspaceLabels(){
 if(!csrf||workspaceRefreshBusy||document.visibilityState!=="visible"||isSelectMenuOpen()||document.activeElement?.closest(".profile-workspace .ui-select")||$("#workspace-dialog").open||$("#workspace-delete-dialog").open)return;
 workspaceRefreshBusy=true;try{await loadWorkspaces()}catch{}finally{workspaceRefreshBusy=false}
}
document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="visible")refreshWorkspaceLabels()});
async function openWorkspaces(){
 await loadWorkspaces();drawWorkspaces();if(!$("#workspace-dialog").open)$("#workspace-dialog").showModal();
}
function drawWorkspaces(){
 const list=$("#workspace-list");list.replaceChildren();
 for(const r of orderedWorkspaces()){
  const row=document.createElement("div");row.className="workspace-entry"+(r.id===workspaceId?" workspace-entry-current":"");
  const title=document.createElement("div");title.className="workspace-entry-text";
  const strong=document.createElement("strong");strong.textContent=workspaceName(r)+(r.id===workspaceId?"（当前）":"");
  const small=document.createElement("small");small.textContent=[r.username?"@"+r.username:"",r.user_id?"ID "+r.user_id:"",r.name&&r.name!==workspaceName(r)?r.name:"",r.status,r.folder?"目录："+r.folder:"",r.folder_sync?.message||""].filter(Boolean).join(" · ");
  title.append(strong,small);const actions=document.createElement("div");actions.className="row";
  const rename=document.createElement("button");rename.type="button";rename.textContent="重命名";rename.disabled=r.state!=="active";rename.onclick=()=>archiveModal("重命名 Telegram 账号",'<p class="hint">留空自动使用 Telegram 名称，不会修改 Telegram 本身的名称。</p>'+field("显示名称","label",r.label||"") ,"保存",async d=>{await api("/workspaces/"+r.id+"/rename",{label:d.label});await loadWorkspaces();drawWorkspaces();toast("名称已保存")});
  const choose=document.createElement("button");choose.type="button";choose.textContent=r.id===workspaceId?"当前账号":"切换";choose.disabled=r.id===workspaceId||r.status==="启动异常"||r.state!=="active";choose.onclick=()=>switchWorkspace(r.id);
  const del=document.createElement("button");del.type="button";del.className="danger";del.textContent=r.state==="deleting"?"重试删除":"删除";del.disabled=r.status==="删除处理中"||(r.state==="active"&&workspaceList.filter(x=>x.state==="active").length<=1);
  del.title=del.disabled&&r.state==="active"?"至少保留一个工作空间，请先添加其他账号":"删除该工作空间";
  del.onclick=()=>openWorkspaceDelete(r);
  actions.append(choose,rename,del);row.append(title,actions);list.append(row);
 }
}
let workspaceDeleting=null;
function openWorkspaceDelete(r){
 workspaceDeleting=r;const form=$("#workspace-delete-form");form.reset();$("#workspace-delete-name").textContent=workspaceName(r);$("#workspace-delete-error").textContent="";$("#workspace-delete-confirm").disabled=false;$("#workspace-delete-dialog").showModal();form.elements.password.focus();
}
$("#workspace-delete-close").onclick=()=>$("#workspace-delete-dialog").close();
$("#workspace-delete-cancel").onclick=()=>$("#workspace-delete-dialog").close();
$("#workspace-delete-dialog").addEventListener("close",()=>{$("#workspace-delete-form").reset();workspaceDeleting=null});
$("#workspace-delete-form").onsubmit=async e=>{
 e.preventDefault();if(!workspaceDeleting)return;const wid=workspaceDeleting.id,form=e.target,b=$("#workspace-delete-confirm");if(b.disabled)return;b.disabled=true;$("#workspace-delete-error").textContent="";
 try{const out=await api("/workspaces/"+wid+"/delete",{password:form.elements.password.value,delete_downloads:form.elements.delete_downloads.checked});form.reset();$("#workspace-delete-dialog").close();if(wid===workspaceId){switchWorkspace(out.remaining[0]);return}await loadWorkspaces();drawWorkspaces();toast("工作空间已删除")}
 catch(err){$("#workspace-delete-error").textContent=err.message;form.elements.password.value="";form.elements.password.focus()}
 finally{b.disabled=false}
};
$("#workspace-select").onchange=e=>{if(e.target.value!==workspaceId)switchWorkspace(e.target.value)};
$("#workspace-manage").onclick=()=>{closeProfileMenu();openWorkspaces().catch(e=>toast(e.message))};
$("#workspace-close").onclick=()=>$("#workspace-dialog").close();
async function addWorkspace(){
 if(workspaceAdding)return;workspaceAdding=true;const buttons=[$("#workspace-add"),$("#workspace-add-shortcut")];buttons.forEach(b=>b.disabled=true);
 try{const r=await api("/workspaces",{label:""});switchWorkspace(r.id,"accounts")}
 catch(err){toast(err.message);workspaceAdding=false;buttons.forEach(b=>b.disabled=false)}
}
$("#workspace-add-form").onsubmit=e=>{e.preventDefault();addWorkspace()};
$("#workspace-add-shortcut").onclick=()=>addWorkspace();
function stateGet(key,fallback){try{return JSON.parse(sessionStorage.getItem(workspaceStatePrefix+key))??fallback}catch{return fallback}}
function stateSet(key,value){try{sessionStorage.setItem(workspaceStatePrefix+key,JSON.stringify(value))}catch{}}
function logRouteType(value){if(["all","system","forward","schedule","download"].includes(value))return value;return ["account","archive","maintenance","workspace","auth","config","bot","telegram"].includes(value)?"system":"all"}
function readRoute(){const text=location.hash.slice(1)||stateGet("route","home");let [p,sub]=text.split("/");if(!pages.some(x=>x[0]===p))p="home";return [p,p==="logs"?logRouteType(sub||"all"):(["sources","history","records"].includes(sub)?sub:stateGet("archive-tab","sources"))]}
let toastTimer;
function toast(s){if(!s)return;const t=$("#toast");clearTimeout(toastTimer);t.textContent=s;t.classList.add("show");toastTimer=setTimeout(()=>t.classList.remove("show"),3000)}
function fmt(b){let v=Number(b||0),u=["B","KB","MB","GB","TB"];for(var i=0;v>=1024&&i<u.length-1;i++)v/=1024;return v.toFixed(i?1:0)+" "+u[i]}
let appTimezone="Asia/Shanghai";
function dt(s){if(!s)return "—";try{return new Intl.DateTimeFormat("zh-CN",{timeZone:appTimezone,year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"}).format(new Date(s))}catch{return "—"}}
function badge(s){return '<span class="badge '+(s==="已连接"||s==="complete"||s==="sent"?"ok":s==="failed"||s==="uncertain"?"bad":"")+'">'+esc(({complete:"已完成",queued:"排队中",running:"下载中",failed:"失败",paused:"暂停",finalizing:"校验文件",cancelled:"已取消",sent:"已发送",uncertain:"结果待确认"})[s]||s)+'</span>'}
function empty(s){return '<div class="empty"><span class="empty-icon">'+icon("layers")+'</span><span>'+esc(s)+'</span></div>'}
function card(title,body,header="",leading=""){return '<section class="card">'+(header||leading?'<div class="card-heading"><div class="card-heading-title"><h2>'+esc(title)+'</h2>'+leading+'</div>'+(header?'<div class="card-heading-actions">'+header+'</div>':"")+'</div>':'<h2>'+esc(title)+'</h2>')+'<div class="card-content">'+body+'</div></section>'}
function listBatchToggle(id){return '<button id="'+esc(id)+'" class="icon-action batch-mode-toggle" type="button" aria-label="进入批量选择" title="批量选择" aria-pressed="false">'+batchIcon()+'</button>'}
function field(label,name,value="",type="text",placeholder=""){return '<label class="field">'+esc(label)+'<input name="'+esc(name)+'" type="'+type+'" value="'+esc(value)+'" placeholder="'+esc(placeholder)+'"></label>'}
function checkbox(label,name,checked=false){return '<label class="check"><input name="'+esc(name)+'" type="checkbox" '+(checked?"checked":"")+'>'+esc(label)+'</label>'}
function formData(form){const out={};for(const e of form.elements){if(!e.name)continue;out[e.name]=e.type==="checkbox"?e.checked:e.value}return out}
// Route reads are cancellable; explicit POSTs and global account/profile
// requests remain independent of page navigation.
let routeController=new AbortController();
const ROUTE_READ_TIMEOUT_MS=15000;
function abortRouteReads(){routeController.abort();routeController=new AbortController()}
function routeCancelled(){return new DOMException("","AbortError")}
async function api(url,body,scope=null){
 let opt={credentials:"same-origin",headers:{}},deadline=null,controller=null,timedOut=false,abort=null;
 if(body!==undefined){opt.method="POST";opt.headers={"Content-Type":"application/json","X-CSRF-Token":csrf};opt.body=JSON.stringify(body)}
 else if(scope){
   if(scope.aborted)throw routeCancelled();
   controller=new AbortController();abort=()=>controller.abort();scope.addEventListener("abort",abort,{once:true});
   deadline=setTimeout(()=>{timedOut=true;controller.abort()},ROUTE_READ_TIMEOUT_MS);opt.signal=controller.signal;
 }
 try{
   const r=await fetch(apiPath(url),opt),data=await r.json();
   if(scope?.aborted)throw routeCancelled();
   if(!r.ok){if(r.status===401&&url!=="/login"){showLogin();throw new Error("登录已失效")}let e=data.detail;throw new Error(typeof e==="string"?e:"请检查输入内容")}
   return data;
 }catch(e){
   if(scope?.aborted)throw routeCancelled();
   if(timedOut)throw Error("读取超时，请重试");
   throw e;
 }finally{clearTimeout(deadline);if(abort)scope.removeEventListener("abort",abort)}
}
async function routeApi(n,url,body,requestScope=null){
 if(body!==undefined)return api(url,body);
 if(n!==refreshVersion)throw routeCancelled();
 const routeScope=routeController.signal;
 let combined=null,relay=null;
 if(requestScope){
   combined=new AbortController();relay=()=>combined.abort();
   if(routeScope.aborted||requestScope.aborted)relay();
   else{routeScope.addEventListener("abort",relay,{once:true});requestScope.addEventListener("abort",relay,{once:true})}
 }
 const scope=combined?.signal||routeScope;
 try{const result=await api(url,undefined,scope);if(n!==refreshVersion||scope.aborted)throw routeCancelled();return result}
 finally{if(relay){routeScope.removeEventListener("abort",relay);requestScope.removeEventListener("abort",relay)}}
}
function routeReader(n){return (url,body,scope)=>routeApi(n,url,body,scope)}
function loadingRegion(label="正在加载数据…"){return '<div class="route-loading" role="status" aria-busy="true"><span class="route-loading-label">'+esc(label)+'</span><div class="loading-line"></div><div class="loading-line shorter"></div></div>'}
function routeRegionError(region,n,error,retry){
 if(!region||n!==refreshVersion||error?.name==="AbortError")return;
 region.removeAttribute("aria-busy");region.innerHTML='<div class="route-error" role="alert"><span>'+esc(error?.message||"读取失败")+'</span><button type="button">重试</button></div>';
 region.querySelector("button").onclick=()=>{if(n===refreshVersion)retry()};
}
function routeShell(p){
 const loading=label=>loadingRegion("正在加载"+label+"…");
 const titles={home:["运行概况","账号连接","存储概况","最近活动"],accounts:["Telegram 个人账号","Telegram 机器人"],archive:archiveTab==="sources"?["添加采集来源","已添加来源"]:archiveTab==="history"?["创建历史同步任务","历史同步任务"]:["聊天记录"],downloads:["添加下载任务","下载队列"],forward:["自动转发","转发规则"],schedule:["定时任务","任务列表"],ai:["AI 助手"],logs:["实时日志"],settings:["聊天归档设置","AI 设置","MCP 设置","配置备份与迁移","数据清理","关于"]};
 return (p==="accounts"?'<div class="two account-columns">':"")+(titles[p]||["页面"]).map(title=>card(title,loading(title))).join("")+(p==="accounts"?"</div>":"");
}
function routeFailure(n,p,error){
 if(n!==refreshVersion||error?.name==="AbortError")return;
 const region=(p==="archive"&&$("#archive-body"))||$("#main"),retry=()=>navigate(p,p==="archive"?archiveTab:p==="logs"?logTab:null,false,undefined,downloadEntryFilter);
 if(p==="archive"&&$("#archive-projection-minutes")?.textContent==="…")$("#archive-projection-minutes").textContent="—";
 const placeholders=[...region.querySelectorAll(".route-loading")];
 if(placeholders.length){
   for(const el of placeholders)routeRegionError(el,n,error,retry);
 }else{
   const box=document.createElement("div");box.className="route-error-container";region.append(box);routeRegionError(box,n,error,retry);
 }
}
let profile={username:"root",avatar:"",password_is_default:false};
function showLogin(){abortRouteReads();stopAiView();aiRequestState=null;aiRetry=null;aiClearPromise=null;refreshVersion++;closeUnifiedSelect(false);for(const d of document.querySelectorAll("#main dialog[open]"))d.close();clearInterval(workspaceTimer);workspaceTimer=null;if($("#workspace-delete-dialog").open)$("#workspace-delete-dialog").close();if($("#workspace-dialog").open)$("#workspace-dialog").close();closeArchiveStream();drawer(false);closeProfileMenu();if($("#profile-dialog").open)$("#profile-dialog").close();$("#login").classList.remove("hidden");$("#layout").classList.add("hidden");$("#profile-form").reset();clearInterval(timer);csrf="";$("#login-form input[name=username]").value=localStorage.getItem("tghub-username")||"root"}
async function showApp(r){csrf=r.csrf;appTimezone=r.timezone||"Asia/Shanghai";try{const list=await loadWorkspaces();if(!list.some(x=>x.id===workspaceId&&x.state==="active")){const next=list.find(x=>x.state==="active");if(next){switchWorkspace(next.id);return}}localStorage.setItem("tghub-workspace",workspaceId);clearInterval(workspaceTimer);workspaceTimer=setInterval(refreshWorkspaceLabels,30000)}catch(e){toast(e.message)}profile={username:r.username,avatar:"",password_is_default:r.password_is_default};$("#login").classList.add("hidden");$("#layout").classList.remove("hidden");renderProfile();loadProfile().catch(()=>{});api("/account/state").then(statusPage).catch(()=>{});const [p,sub]=readRoute();navigate(p,sub,false)}
function bindForm(id,handler){const f=$(id);if(f)f.onsubmit=async e=>{e.preventDefault();try{await handler(formData(f));}catch(err){toast(err.message)}}}
function statusPage(data){const current=workspaceList.find(r=>r.id===workspaceId);if(current&&data.user_identity&&(current.user_id!==data.user_identity.id||current.username!==data.user_identity.username||current.name!==data.user_identity.name)){current.user_id=data.user_identity.id;current.username=data.user_identity.username;current.name=data.user_identity.name;renderWorkspaceSelect()}$("#status").textContent="Telegram 账号："+data.user;$("#status").className="badge "+(data.user==="已连接"?"ok":"")}
function bindButtons(sel,handler){document.querySelectorAll(sel).forEach(b=>b.onclick=async()=>{try{await handler(b.dataset)}catch(e){toast(e.message)}})}
const nav=$("#nav");
nav.innerHTML=pages.map(([id,key,t],i)=>(i===0?'<div class="nav-label">工作台</div>':i===1?'<div class="nav-label">Telegram 管理</div>':id==="logs"?'<div class="nav-label">系统</div>':'')+'<button class="nav-btn" data-page="'+id+'"><span class="nav-icon">'+icon(key)+'</span><span>'+t+'</span></button>').join("");
function drawer(open){document.body.classList.toggle("drawer-open",open);$("#menu-toggle").setAttribute("aria-expanded",String(open))}
$("#menu-toggle").onclick=()=>drawer(!document.body.classList.contains("drawer-open"));
$("#nav-backdrop").onclick=()=>drawer(false);
document.addEventListener("keydown",e=>{if(e.key==="Escape")drawer(false)});
nav.onclick=e=>{const b=e.target.closest("[data-page]");if(b){const target=b.dataset.page,same=target===page&&(target!=="logs"||logTab==="all");if(!same||!$("#main .route-loading[aria-busy=true]"))navigate(target,target==="logs"?"all":target==="archive"&&page!=="archive"?"sources":null);drawer(false)}};
$("#main").addEventListener("click",e=>{const b=e.target.closest("[data-go]");if(b){const sub=b.dataset.goTab||null;navigate(b.dataset.go,sub,true,sub==="records"?{scope:"all",range:"all",chat:"",sender:"",q:"",task:"",sort:"desc",offset:0}:undefined,b.dataset.jobStatus||"");}if(e.target.closest("[data-profile]"))openProfile()});
let downloadEntryFilter="",routeReady=false;
function navigate(p,sub=null,write=true,recordEntry=undefined,jobStatus=""){
 if(!pages.some(x=>x[0]===p))p="home";
 const previousPage=page,previousTab=archiveTab;
 if(p==="logs"){logTab=logRouteType(sub||"all");stateSet("logs-tab",logTab)}
 if(p==="archive"){archiveTab=["sources","history","records"].includes(sub)?sub:stateGet("archive-tab","sources");if(!["sources","history","records"].includes(archiveTab))archiveTab="sources";stateSet("archive-tab",archiveTab)}
 if(write||previousPage!==p||previousTab!==archiveTab){
  if(previousPage==="archive"&&previousTab==="records"&&(p!=="archive"||archiveTab!=="records"))stateSet("archive-records",{});
  if(p==="archive"&&archiveTab==="records"&&(previousPage!=="archive"||previousTab!=="records")&&(write||routeReady))stateSet("archive-records",{});
 }
 if(recordEntry!==undefined)stateSet("archive-records",recordEntry);
 if(p==="downloads")downloadEntryFilter=jobStatus;
 routeReady=true;
 const route=p==="archive"?p+"/"+archiveTab:p==="logs"?p+"/"+logTab:p;stateSet("route",route);if(write&&location.hash!=="#"+route)history.pushState(null,"","#"+route);
 abortRouteReads();stopAiView();page=p;$("#main").classList.toggle("ai-chat-page",p==="ai");closeUnifiedSelect(false);closeArchiveStream();clearInterval(timer);refreshVersion++;const n=refreshVersion;$("#title").textContent=pages.find(x=>x[0]===p)[2];document.querySelectorAll(".nav-btn").forEach(b=>{b.classList.toggle("active",b.dataset.page===p);if(b.dataset.page===p)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current")});$("#main").innerHTML=routeShell(p);window.scrollTo(0,0);render(p).catch(e=>routeFailure(n,p,e))
}
function onRouteChanged(){if(!csrf)return;const [p,sub]=readRoute();if(p!==page||(p==="archive"&&sub!==archiveTab)||(p==="logs"&&sub!==logTab))navigate(p,sub,false)}
window.addEventListener("popstate",onRouteChanged);window.addEventListener("hashchange",onRouteChanged);
async function render(p){const n=refreshVersion;const renderers={home,accounts,archive,downloads,forward,schedule,ai:aiChat,logs,settings};await renderers[p](n)}
function put(n,content){if(n!==refreshVersion)return false;$("#main").innerHTML=content;return true}
// Mobile tables use accessible row cards. Derive labels from actual column
// headers, preserving desktop table markup and all existing buttons.
function mobileTableLabels(){
 for(const table of document.querySelectorAll("#main .table-wrap:not(.record-table):not(.source-table) table")){
  const labels=[...table.querySelectorAll("thead th")].map(th=>th.textContent.trim());
  for(const row of table.querySelectorAll("tbody tr"))[...row.cells].forEach((cell,i)=>{if(cell.colSpan===1&&labels[i]&&labels[i]!=="操作")cell.dataset.label=labels[i]});
 }
}
new MutationObserver(mobileTableLabels).observe($("#main"),{childList:true,subtree:true});
let dashboardReadVersion=-1;
async function home(n){
 if(dashboardReadVersion===n)return;
 dashboardReadVersion=n;const api=routeReader(n);
 try{
 const d=await api("/dashboard");if(n!==refreshVersion||document.querySelector("#main dialog[open]"))return;statusPage(d.engine);
 const stats=[["采集来源",d.stats.sources,"个","layers","archive","blue","sources"],["归档消息",d.stats.messages,"条","archive","archive","violet","records"],["待处理下载",d.stats.queued,"项","downloads","downloads","orange","","pending"],["完成下载",d.stats.completed,"项","check","downloads","green","","complete"],["启用转发规则",d.stats.rules,"项","forward","forward","violet"],["启用定时任务",d.stats.schedules,"项","schedule","schedule","blue"]];
 const diskUsed=d.disk.total?Math.max(0,Math.min(100,Math.round((1-d.disk.free/d.disk.total)*100))):0;
 const metrics=stats.map(([l,v,u,i,target,tone,tab="",job=""])=>'<button class="dashboard-metric" data-go="'+target+'" data-go-tab="'+tab+'" data-job-status="'+job+'"><div class="metric-main"><div class="metric-label">'+l+'</div><strong>'+esc(v)+'<small>'+u+'</small></strong></div><span class="metric-icon '+tone+'">'+icon(i)+'</span></button>');
 const groups=["聊天归档","下载","自动化"].map((label,i)=>card(label,'<div class="dashboard-metric-pair">'+metrics.slice(i*2,i*2+2).join("")+'</div>')).join("");
 const accountsHtml='<div class="service-line"><span class="mini-icon violet">'+icon("accounts")+'</span><div><strong>Telegram 个人账号</strong><small>聊天归档 · 自动化任务</small></div><span class="spacer"></span>'+badge(d.engine.user)+'</div><div class="divider"></div><div class="service-line"><span class="mini-icon blue">'+icon("downloads")+'</span><div><strong>Telegram 机器人</strong><small>接收转发 · 分类下载</small></div><span class="spacer"></span>'+badge(d.engine.bot)+'</div><div class="card-footer"><button class="text-button" data-go="accounts">管理账号 '+icon("arrow")+'</button></div>';
 const files=d.stats.files_bytes===null?(d.stats.files_calculating?"计算中":"暂不可用"):fmt(d.stats.files_bytes??d.stats.bytes);
 const diskHtml='<div class="storage-head"><span class="mini-icon green">'+icon("storage")+'</span><div><span class="muted">磁盘可用空间</span><strong>'+fmt(d.disk.free)+'</strong></div><span class="spacer"></span><span class="badge">'+diskUsed+'% 已用</span></div><div class="progress storage-progress"><span id="disk-progress"></span></div><div class="storage-detail"><span>磁盘总容量 '+fmt(d.disk.total)+'</span><span>当前账号下载文件 '+files+'</span></div>';
 put(n,'<div class="hero dashboard-hero"><div><div class="hero-kicker"><span class="status-dot"></span> 本地服务运行中</div><h2>你的 Telegram 工作台</h2></div><div class="hero-art">'+icon("logo")+'</div></div><div class="section-heading"><h2>运行概况</h2></div><div class="dashboard-groups">'+groups+'</div><div class="two overview-panels dashboard-panels">'+card("账号连接",accountsHtml)+card("存储概况",diskHtml)+'</div>'+card("最近活动",'<div id="recent-activity-items">'+logRows(d.events)+'</div><div class="card-footer"><button class="text-button" data-go="logs" data-go-tab="all">查看运行日志 '+icon("arrow")+'</button></div>','<button id="recent-activity-clear" '+(!d.events.length?'disabled':'')+'>清空</button>'));
 $("#disk-progress").style.width=diskUsed+"%";
 $("#recent-activity-clear").onclick=()=>archiveModal("清空最近活动",'<p>仅删除当前账号的最近活动记录，运行日志、历史日志及任务数据不会受影响。</p>',"确认清空",async()=>{const r=await api("/dashboard/activity/clear",{});if(n!==refreshVersion)return;$("#recent-activity-items").innerHTML=empty("暂无重要事件");$("#recent-activity-clear").disabled=true;toast("已清空 "+Number(r.cleared||0)+" 条最近活动")},true);
 clearInterval(timer);timer=setInterval(()=>{if(page==="home"&&!document.querySelector("#main dialog[open]"))home(n).catch(()=>{})},15000)
 }finally{if(dashboardReadVersion===n)dashboardReadVersion=-1}
}
async function accounts(n){
 const api=routeReader(n);
  const config=api("/settings"),state=settledRead(api("/account/state"));
   let [c,outcome]=await Promise.all([config,state]);if(n!==refreshVersion)return;
   const s=outcome.error?{user:"连接状态读取失败",bot:"连接状态读取失败"}:outcome.data;statusPage(s);
  let current=s,testingUser=false,testingBot=false,statePolling=false;
  put(n,'<div class="two account-columns">'+card("Telegram 个人账号",'<p class="muted">在 <a class="inline-link" href="https://my.telegram.org/apps" target="_blank" rel="noopener noreferrer">Telegram 官方 API 管理</a> 查看或申请 API ID / Hash，已有凭据可直接填写。保存后扫码登录。</p><form id="account-form" class="account-config-form">'+field("API ID","api_id",c.api_id||"","number")+field("API Hash","api_hash","","password",c.api_hash_configured?"已配置，留空保持原值":"32 位 API Hash")+field("网络代理（可选）","proxy","","password",c.proxy_configured?"已配置，留空保持原值":"socks5://host:port")+checkbox("启用个人账号","user_enabled",c.user_enabled)+'<div class="toolbar"><button class="primary">保存设置</button></div></form><div class="divider"></div><div id="user-identity" class="info-strip hidden"></div><p id="user-folder-sync" class="hint"></p><div id="qr-box"></div><div class="account-bottom"><p id="user-test-result" class="hint" role="status"></p><div class="account-operation-buttons"><button id="qr-btn" type="button">生成登录二维码</button><button id="user-logout" type="button" class="danger">退出 TG 登录</button><span class="spacer"></span><button id="user-test" type="button">测试连接</button></div></div>','<span id="user-state">'+badge(s.user)+'</span>')+card("Telegram 机器人",'<p class="muted">在 <a class="inline-link" href="https://t.me/BotFather" target="_blank" rel="noopener noreferrer">BotFather</a> 创建自己的机器人，Token 只保存于本机。个人账户和机器人使用独立会话。</p><form id="bot-form" class="account-config-form">'+field("Bot Token","bot_token","","password",c.bot_token_configured?"已配置，留空保持原值":"输入 BotFather Token")+field("允许使用的用户 ID（逗号分隔）","allowed_ids",c.allowed_ids.join(","))+'<div class="account-id-helper"><span class="account-field-label">快捷填写</span><button id="use-personal-id" type="button">添加当前个人账号 ID</button></div>'+checkbox("启用 Telegram 机器人","bot_enabled",c.bot_enabled)+'<div class="toolbar"><button class="primary">保存设置</button></div></form><div class="divider"></div><div id="bot-identity" class="info-strip hidden"></div><p class="hint">启动机器人后将消息转发给它，确认文件、图片、视频或音频，再确认下载。</p><div class="account-bottom"><form id="bot-test-form"><p class="hint">测试消息会发给已保存的授权用户，请先在 Telegram 打开机器人并点击 Start。</p><p id="bot-test-result" class="hint" role="status"></p><div class="field-action-row"><label class="field">测试消息接收用户<select id="bot-test-user" name="user_id"></select></label><button id="bot-test" type="submit">测试连接</button></div></form></div>','<span id="bot-state">'+badge(s.bot)+'</span>')+'</div>');
  function showIdentity(id,identity,bot=false){
    const el=$(id);el.classList.toggle("hidden",!identity);
    if(!identity){el.textContent="";return}
    const user=identity.username?"@"+identity.username:"";
    const display=esc(identity.name||user||"已连接");
    el.innerHTML='<strong>'+display+'</strong>'+(user&&identity.name?' · '+esc(user):"")+'<br><span class="hint">'+(bot?"机器人 ID：":"用户 ID：")+'</span><strong>'+esc(identity.id)+'</strong> '+(bot&&/^[A-Za-z][A-Za-z0-9_]{3,31}$/.test(identity.username||"")?'<a class="inline-link" href="https://t.me/'+esc(identity.username)+'" target="_blank" rel="noopener noreferrer">打开机器人 ↗</a>':"")
  }
  function refreshRecipients(){
    const select=$("#bot-test-user"),old=select.value,ids=c.allowed_ids.map(String),me=String(current.user_identity?.id||"");
    select.innerHTML='<option value="">请选择接收用户</option>'+ids.map(id=>'<option value="'+esc(id)+'">'+esc(id+(id===me?"（当前个人账号）":""))+'</option>').join("");
    select.value=ids.includes(old)?old:ids.includes(me)?me:ids.length===1?ids[0]:"";updateButtons()
  }
  function updateButtons(){
    $("#user-test").disabled=testingUser||current.user!=="已连接";$("#user-logout").disabled=testingUser||!(current.user==="已连接"||current.user.startsWith("连接异常")||current.user.startsWith("登录失败"));
    $("#bot-test").disabled=testingBot||current.bot!=="已连接"||!$("#bot-test-user").value;
    $("#use-personal-id").disabled=!current.user_identity;
  }
  function result(id,text,ok=null){const el=$(id);el.textContent=text;el.className=ok===false?"error":ok===true?"success":"hint"}
  bindForm("#account-form",async d=>{d.api_id=Number(d.api_id||0);c=await api("/settings",d);if(n!==refreshVersion)return;result("#user-test-result","");toast("账号设置已保存")})
  bindForm("#bot-form",async d=>{
    const ids=d.allowed_ids.split(/[,，\s]+/).filter(Boolean);
    if(ids.some(v=>!/^\d+$/.test(v)||!Number.isSafeInteger(Number(v))||Number(v)<=0||Number(v)>=2**52))throw Error("请输入有效的数字用户 ID");
    d.allowed_ids=ids.map(Number);c=await api("/settings",d);if(n!==refreshVersion)return;result("#bot-test-result","");refreshRecipients();toast("机器人设置已保存")
  })
  $("#use-personal-id").onclick=()=>{const id=String(current.user_identity?.id||"");if(!id)return;const input=$("#bot-form [name=allowed_ids]");const ids=input.value.split(/[,，\s]+/).filter(Boolean);if(!ids.includes(id))input.value=[...ids,id].join(",");toast("已填入当前用户 ID，请点击保存设置")};
  $("#bot-test-user").onchange=updateButtons;
  $("#user-logout").onclick=()=>archiveModal("退出 Telegram 登录",'<p>确认退出当前工作空间的 Telegram 登录？</p><div class="info-strip">归档、下载记录和任务配置都会保留，其他账号不受影响。</div>',"确认退出",async()=>{await api("/account/logout-user",{});toast("已退出当前账号");if(n===refreshVersion)navigate("accounts")},true);
  $("#user-test").onclick=async()=>{
    if(testingUser)return;testingUser=true;updateButtons();result("#user-test-result","正在向 Telegram 验证账号…");
    try{const r=await api("/account/test-user",{});if(n!==refreshVersion)return;current.user_identity=r.identity;statusPage(current);showIdentity("#user-identity",r.identity);refreshRecipients();await loadWorkspaces();if(n!==refreshVersion)return;result("#user-test-result","验证成功 · "+r.elapsed_ms+" ms"+(r.folder_sync?.message?" · "+r.folder_sync.message:" · 名称及目录已同步"),true)}
    catch(e){if(n===refreshVersion)result("#user-test-result",e.message,false)}
    finally{testingUser=false;if(n===refreshVersion)updateButtons()}
  };
  $("#bot-test-form").onsubmit=async ev=>{
    ev.preventDefault();if(testingBot)return;const user_id=Number($("#bot-test-user").value);if(!user_id)return;
    testingBot=true;updateButtons();result("#bot-test-result","正在验证机器人并发送测试消息…");
    try{const r=await api("/account/test-bot",{user_id});if(n!==refreshVersion)return;current.bot_identity=r.identity;showIdentity("#bot-identity",r.identity,true);result("#bot-test-result","Telegram 已确认发送到 "+r.recipient_id+" · "+r.elapsed_ms+" ms，请查看机器人对话。",true)}
    catch(e){if(n===refreshVersion)result("#bot-test-result",e.message,false)}
    finally{testingBot=false;if(n===refreshVersion)updateButtons()}
  };
  $("#qr-btn").onclick=async()=>{try{updateQr(await api("/account/qr",{}))}catch(e){toast(e.message)}}
  function updateQr(v){
    if(n!==refreshVersion||page!=="accounts")return;
    const old=current.user_identity?.id;current=v;
    $("#user-state").innerHTML=badge(v.user);$("#bot-state").innerHTML=badge(v.bot);statusPage(v);showIdentity("#user-identity",v.user_identity);showIdentity("#bot-identity",v.bot_identity,true);
    const folder=v.folder_sync;$("#user-folder-sync").textContent=folder?.message?folder.message+(folder.target?" · 目标目录："+folder.target:""):folder?.folder?"本地目录："+folder.folder:"";
    if(old!==v.user_identity?.id)refreshRecipients();else updateButtons();
    const box=$("#qr-box");
    if(v.qr){if(!box.querySelector("img")||box.querySelector("img").src!==v.qr){box.innerHTML='<p class="hint">扫码确认后自动连接</p><img class="qr-image" alt="Telegram 登录二维码" src="'+esc(v.qr)+'">'}}else if(v.user==="需要两步验证密码"){if(!$("#twofa-form")){box.innerHTML='<form id="twofa-form">'+field("两步验证密码","password","","password")+'<button class="primary">确认</button></form>';bindForm("#twofa-form",async d=>updateQr(await api("/account/2fa",d)))}}else box.innerHTML=""
  }
  refreshRecipients();updateQr(s);timer=setInterval(async()=>{if(page==="accounts"&&n===refreshVersion&&!statePolling){statePolling=true;try{updateQr(await api("/account/state"))}catch{}finally{statePolling=false}}},3000)
}
async function downloads(n){
 const api=routeReader(n);
  const chosen=new Set(),samples=new Map();let rows=[],summary=null,serial=0,loading=false,jobPage=1,jobSize=Math.max(1,Math.min(200,Math.trunc(Number(stateGet("download-page-size",20)))||20)),jobPages=1,jobTotal=0,batchMode=false;
  put(n,card("添加下载任务",'<p class="muted">支持 Telegram 消息、HTTP/HTTPS 文件直链（安装包、图片、音视频等）；也可将附件或链接发给机器人。</p><form id="inspect-form"><div class="field-action-row">'+field("下载链接","url","","text","https://example.com/file.zip")+'<button class="primary">解析链接</button></div></form><div id="preview"></div>')+
    card("下载队列",'<div id="job-stats" class="download-stats">'+loadingRegion("正在加载下载统计…")+'</div><div class="toolbar download-toolbar"><select id="job-filter"><option value="">全部任务</option><option value="pending">待处理</option><option value="queued">排队中</option><option value="running">下载中</option><option value="complete">完成记录</option><option value="failed">失败</option><option value="paused">暂停</option><option value="cancelled">已取消</option></select><span id="job-live-state" class="hint hidden" aria-live="polite"></span><span class="spacer"></span><button id="job-clear-terminal" title="清除完成、失败和已取消的记录">清除已结束</button></div><div class="toolbar download-select-bar batch-mode-bar hidden" id="job-batch-bar"><label class="batch-select-all download-select-all"><input id="job-select-all" type="checkbox"><span>全选本页</span></label><span id="job-selected" class="muted">已选 0 项</span><button id="job-unselect" type="button">取消选择</button><button id="job-clear-selected" type="button" class="danger hidden" disabled>清除所选</button><button id="job-exit" type="button">退出</button></div><div id="job-result" class="hint" aria-live="polite"></div><div id="job-table">'+loadingRegion("正在加载下载任务…")+'</div>'+listPager("job",jobSize)+'<p class="hint">默认仅清除任务记录及其临时文件；可以在确认时选择同时删除已下载文件。正在下载、校验或暂停的任务需先取消或完成。</p>',"",listBatchToggle("job-batch-toggle"))+listScrollTools("job"));
  bindListScroll("job");
  async function copyText(value){return copyValue(value,"复制保存位置")}
  function eta(s){if(!Number.isFinite(s)||s<0)return "—";s=Math.ceil(s);if(s<60)return s+" 秒";if(s<3600)return Math.floor(s/60)+" 分 "+s%60+" 秒";return Math.floor(s/3600)+" 小时 "+Math.floor(s%3600/60)+" 分"}
  function statusInfo(x){const prev=samples.get(x.id),now=performance.now();let speed=0;if(x.status==="running"&&prev&&prev.status==="running"&&x.bytes>=prev.bytes&&now>prev.now)speed=(x.bytes-prev.bytes)*1000/(now-prev.now);samples.set(x.id,{bytes:x.bytes,now,status:x.status});return {speed,remain:speed>0&&x.total?eta(Math.max(0,x.total-x.bytes)/speed):"—"}}
  function selectedState(){
    const valid=rows.filter(x=>x.clearable);if(!batchMode)chosen.clear();for(const id of [...chosen])if(!valid.some(x=>x.id===id))chosen.delete(id);
    $("#job-batch-bar").classList.toggle("hidden",!batchMode);$("#job-selected").textContent="已选 "+chosen.size+" 项";
    const action=$("#job-clear-selected");action.disabled=!chosen.size;action.classList.toggle("hidden",!batchMode||!chosen.size);$("#job-unselect").disabled=!chosen.size;
    const toggle=$("#job-batch-toggle");toggle.setAttribute("aria-pressed",String(batchMode));toggle.setAttribute("aria-label",batchMode?"退出批量选择":"进入批量选择");toggle.title=batchMode?"退出批量选择":"批量选择";toggle.classList.toggle("active",batchMode);
    const box=$("#job-select-all");box.disabled=!valid.length;box.checked=valid.length>0&&valid.every(x=>chosen.has(x.id));box.indeterminate=chosen.size>0&&!box.checked;
    for(const el of document.querySelectorAll("[data-job-select]"))el.checked=chosen.has(el.dataset.jobSelect)
  }
  function setBatch(enabled){batchMode=enabled;chosen.clear();selectedState();refreshJobs(true).catch(e=>toast(e.message))}
  function renderSummary(){if(!summary)return;const v=summary.counts;const stats=[["全部",summary.total],["下载中",(v.running||0)+(v.finalizing||0)],["待下载",v.queued||0],["完成记录",v.complete||0],["失败",v.failed||0]];$("#job-stats").innerHTML=stats.map(([k,val])=>'<div><span>'+esc(k)+'</span><strong>'+esc(val)+'</strong></div>').join("");$("#job-clear-terminal").disabled=!summary.clearable}
  async function clear(scope,ids=[]){
    if(scope!=="selected"){const snapshot=await api("/jobs/clear-preview?"+new URLSearchParams({scope}));ids=snapshot.ids}
    const count=ids.length;if(!count){toast("没有可清除的任务");return}
    archiveModal("清除下载记录",'<p>确认清除 '+count+' 条下载任务记录？</p>'+(scope==="terminal"?'<p class="hint">包括已完成、失败和已取消的任务（单次最多 500 条）。不影响其他状态。</p>':"")+squareCheckbox("同时删除 NAS 中对应的原文件","delete_files",false)+'<div class="info-strip">默认保留已下载文件，仅清理记录和临时文件。勾选后尝试删除对应已完成文件；共享、已替换或无法安全核验的文件会保留。</div>',"确认清除",async d=>{
      const r=await api("/jobs/clear",{scope:"selected",ids,delete_files:!!d.delete_files});chosen.clear();
      let message="已清除 "+r.cleared+" 条"+(r.skipped?"，跳过 "+r.skipped+" 条":"");
      if(d.delete_files){message+=" · 删除文件 "+r.deleted_files+" 个";if(r.retained_shared)message+="，保留共用 "+r.retained_shared+" 个";if(r.missing_files)message+="，原文件缺失 "+r.missing_files+" 个";if(r.skipped_files)message+="，安全保留 "+r.skipped_files+" 个"}
      if(scope==="terminal"&&r.remaining)message+=" · 尚有 "+r.remaining+" 条结束记录";
      toast(message);await refreshJobs(true).catch(e=>toast("已清除，列表更新失败："+e.message))
    },true)
  }
  bindForm("#inspect-form",async d=>{const box=$("#preview");box.textContent="正在解析链接…";let v;try{v=await api("/download/inspect",d)}catch(e){box.textContent="";throw e}if(n!==refreshVersion)return;preview=v;if(!v.items.length){box.innerHTML=empty("没有可下载的附件");return}const single=v.items.length===1;
    const categories={files:"文件",photos:"图片",videos:"视频",audios:"音频"};
    box.innerHTML='<div class="info-strip">'+esc(v.title)+(v.mid?' · 消息 #'+v.mid:'')+'</div><form id="queue-form">'+v.items.map(x=>single?'<div class="download-preview"><strong>'+esc(x.name)+'</strong><span class="muted">'+esc(categories[x.kind]||x.kind)+' · '+(x.size?fmt(x.size):"大小未知")+'</span><span class="hint">保存至 '+esc((summary?.directory||"/downloads")+"/"+x.kind)+'</span></div>':'<div class="row">'+squareCheckbox(x.name+" · "+(x.size?fmt(x.size):"大小未知"),x.kind,false)+'</div>').join("")+'<div class="toolbar"><button class="primary">下载</button><button type="button" id="queue-cancel">取消</button></div></form>';
    $("#queue-cancel").onclick=()=>{box.innerHTML="";preview=null};
    bindForm("#queue-form",async vals=>{await api("/download/queue",{id:v.id,kinds:single?[v.items[0].kind]:Object.keys(vals).filter(k=>vals[k])});toast("已加入队列");box.innerHTML="";await refreshJobs(true)})})
  async function refreshJobs(force=false){if(page!=="downloads"||n!==refreshVersion||(!force&&loading))return;const req=++serial;loading=true;
    try{const v=$("#job-filter").value,r=await Promise.all([api("/jobs?"+new URLSearchParams({status:v,page:jobPage,page_size:jobSize})),api("/download/info")]);if(page!=="downloads"||n!==refreshVersion||req!==serial)return;rows=r[0].items;jobPage=r[0].page;jobPages=r[0].pages;jobTotal=r[0].total;summary=r[1];renderSummary();$("#job-live-state").textContent="";$("#job-live-state").classList.add("hidden");$("#job-result").textContent="共 "+jobTotal+" 条任务 · 当前页 "+rows.length+" 条";$("#job-page").textContent="第 "+jobPage+" / "+jobPages+" 页";$("#job-prev").disabled=jobPage<=1;$("#job-next").disabled=jobPage>=jobPages;$("#job-jump").max=jobPages;if(document.activeElement!==$("#job-jump"))$("#job-jump").value=jobPage;const nowIds=new Set(rows.map(x=>x.id));for(const key of samples.keys())if(!nowIds.has(key))samples.delete(key);selectedState();
    $("#job-table").innerHTML=rows.length?'<div class="table-wrap download-table"><table><thead><tr><th>'+(batchMode?"选择":"序号")+'</th><th>文件 / 保存位置</th><th>进度 / 速度</th><th>时间</th><th>状态</th><th>操作</th></tr></thead><tbody>'+rows.map((x,index)=>{
      const p=x.status==="complete"?100:Math.min(100,Math.max(0,Math.round(x.total?100*x.bytes/x.total:0))),t=statusInfo(x);
      const path=x.display_path||x.directory||"",ops=[],missing=x.status==="complete"&&x.file_state==="missing",unavailable=x.status==="complete"&&x.file_state==="unavailable",inactive=missing||x.status==="cancelled";
      if(["queued","running"].includes(x.status))ops.push(["pause","暂停"]);
      if(["paused","failed"].includes(x.status))ops.push(["resume",x.status==="failed"?"重试":"继续"]);
      if(["queued","running","paused","failed"].includes(x.status))ops.push(["cancel","取消"]);
      if(x.clearable)ops.push(["clear","清除记录"]);
      return '<tr class="'+(inactive?"download-inactive":"")+'"><td class="download-check">'+(batchMode?'<input type="checkbox" data-job-select="'+esc(x.id)+'" aria-label="选择任务 '+esc(x.name)+'" '+(chosen.has(x.id)?"checked":"")+' '+(x.clearable?"":"disabled")+'>':'<span class="list-row-number">'+((jobPage-1)*jobSize+index+1)+'</span>')+'</td><td class="wrap download-file" data-label="文件 / 保存位置"><strong class="download-filename">'+esc(x.name||"消息 "+x.mid)+'</strong><span class="download-origin">'+esc(x.source_label||"Telegram")+' · '+esc(x.kind_label||x.kind)+'</span><div class="download-path"><span title="'+esc(path)+'">'+esc(path)+'</span>'+(!missing&&!unavailable?'<button type="button" class="text-button" data-copy-job="'+esc(x.id)+'">复制</button>':"")+'</div>'+(x.error?'<div class="error">'+esc(x.error)+'</div>':'')+'</td><td class="download-progress" data-label="进度"><div class="job-progress-numbers"><span>'+fmt(x.bytes)+' / '+(x.total?fmt(x.total):"未知")+'</span><strong>'+(x.total||x.status==="complete"?p+"%":"—")+'</strong></div><div class="progress"><span data-pct="'+p+'"></span></div><div class="download-speed muted">'+(x.status==="running"?(t.speed>0?fmt(t.speed)+"/s":"—")+" · 剩余 "+t.remain:x.status==="finalizing"?"正在校验文件":"")+'</div></td><td data-label="时间" class="download-time"><span class="muted">添加</span><br>'+esc(dt(x.created))+'<br><span class="muted">'+(x.status==="complete"?"完成":"更新")+'</span><br>'+esc(dt(x.updated))+'</td><td data-label="状态">'+(missing?'<span class="badge download-missing" title="原保存位置不存在，文件可能已删除或移动">已删除</span>':unavailable?'<span class="badge" title="原保存位置暂时无法确认，请检查存储目录">文件不可访问</span>':badge(x.status))+'</td><td data-label="操作"><div class="row download-actions list-action-grid">'+ops.map(([a,label])=>'<button '+(["clear","cancel"].includes(a)?"class=\"danger\"":"")+' data-job="'+esc(x.id)+'" data-action="'+esc(a)+'">'+esc(label)+'</button>').join("")+'</div></td></tr>';
      }).join("")+'</tbody></table></div>':empty("暂无下载任务");
    document.querySelectorAll("#job-table [data-pct]").forEach(el=>el.style.width=el.dataset.pct+"%");
    document.querySelectorAll("[data-job-select]").forEach(el=>el.onchange=()=>{if(el.checked)chosen.add(el.dataset.jobSelect);else chosen.delete(el.dataset.jobSelect);selectedState()});
    bindButtons("[data-copy-job]",d=>{const x=rows.find(x=>x.id===d.copyJob);return copyText(x?.display_path||x?.directory)});
    bindButtons("[data-job]",async d=>{if(d.action==="clear"){await clear("selected",[d.job]);return}if(d.action==="cancel"){archiveModal("取消下载",'<p>确认取消此下载任务？</p><div class="info-strip">已保存的文件不会删除。</div>',"确认取消",async()=>{await api("/jobs/"+d.job,{action:d.action});await refreshJobs(true)},true);return}await api("/jobs/"+d.job,{action:d.action});await refreshJobs(true)});
    }catch(e){if(n===refreshVersion&&req===serial){$("#job-live-state").textContent="更新失败，正在重试";$("#job-live-state").classList.remove("hidden")}throw e}finally{if(req===serial)loading=false}
  }
  $("#job-select-all").onchange=e=>{chosen.clear();if(e.target.checked)rows.filter(x=>x.clearable).forEach(x=>chosen.add(x.id));document.querySelectorAll("[data-job-select]").forEach(el=>el.checked=chosen.has(el.dataset.jobSelect));selectedState()};
  $("#job-batch-toggle").onclick=()=>setBatch(!batchMode);$("#job-exit").onclick=()=>setBatch(false);$("#job-unselect").onclick=()=>{chosen.clear();selectedState()};
  $("#job-clear-selected").onclick=()=>clear("selected",[...chosen]).catch(e=>toast(e.message));
  $("#job-clear-terminal").onclick=()=>clear("terminal").catch(e=>toast(e.message));
  function jumpJobs(page){jobPage=Math.max(1,Math.min(jobPages,Math.trunc(Number(page))||1));chosen.clear();refreshJobs(true).then(()=>{if(n===refreshVersion)$("#job-result").scrollIntoView({block:"start",behavior:listScrollBehavior()})}).catch(e=>toast(e.message))}
  $("#job-prev").onclick=()=>jumpJobs(jobPage-1);$("#job-next").onclick=()=>jumpJobs(jobPage+1);
  $("#job-jump-form").onsubmit=e=>{e.preventDefault();jumpJobs($("#job-jump").value)};
  function changeJobSize(){const el=$("#job-size");if(!el.checkValidity())return;const value=Number(el.value);if(value===jobSize)return;jobSize=value;stateSet("download-page-size",jobSize);jumpJobs(1)}
  $("#job-size").onchange=changeJobSize;$("#job-size-form").onsubmit=e=>{e.preventDefault();changeJobSize()};
  $("#job-filter").value=downloadEntryFilter;$("#job-filter").onchange=()=>{jobPage=1;chosen.clear();refreshJobs(true).catch(e=>toast(e.message))};await refreshJobs().catch(e=>{if(n===refreshVersion&&e.name!=="AbortError"){const retry=()=>refreshJobs(true).catch(err=>routeRegionError($("#job-table"),n,err,retry));routeRegionError($("#job-table"),n,e,retry);routeRegionError($("#job-stats"),n,e,retry)}});if(n!==refreshVersion)return;timer=setInterval(()=>{if(document.visibilityState==="visible")refreshJobs().catch(()=>{})},2000)
}
function listScrollTools(prefix){
 return '<div class="record-scroll" aria-label="快捷滚动"><button id="'+prefix+'-scroll-top" title="返回顶部" aria-label="返回顶部" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 15 6-6 6 6"/></svg></button><button id="'+prefix+'-scroll-bottom" title="直达底部" aria-label="直达底部" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg></button></div>'
}
function listScrollBehavior(){return matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"}
function bindListScroll(prefix){
 $("#"+prefix+"-scroll-top").onclick=()=>window.scrollTo({top:0,behavior:listScrollBehavior()});
 $("#"+prefix+"-scroll-bottom").onclick=()=>window.scrollTo({top:document.documentElement.scrollHeight,behavior:listScrollBehavior()})
}
function listPager(prefix,size){
 return '<div class="record-pagination" aria-label="列表分页"><div class="record-page-controls"><button id="'+prefix+'-prev" type="button">上一页</button><span id="'+prefix+'-page" class="list-page-number" aria-live="polite"></span><button id="'+prefix+'-next" type="button">下一页</button></div><form id="'+prefix+'-jump-form" class="record-page-input"><label for="'+prefix+'-jump">跳至</label><input id="'+prefix+'-jump" type="number" min="1" max="1" step="1" value="1" required><span>页</span><button type="submit">跳转</button></form><form id="'+prefix+'-size-form" class="record-page-input"><label for="'+prefix+'-size">每页</label><input id="'+prefix+'-size" type="number" min="1" max="200" step="1" value="'+size+'" aria-label="每页条数" required><span>条</span></form></div>'
}
function autoStatus(x){
 const labels={paused:"已暂停",master_off:"总开关关闭",disconnected:"账号未连接",enabled:"已启用"};
 return '<span class="badge '+(x.effective_status==="enabled"?"ok":"")+'">'+esc(labels[x.effective_status]||"已暂停")+'</span>'
}
function autoPeer(id,title){return title?'<strong>'+esc(title)+'</strong><br><span class="muted">'+esc(id)+'</span>':esc(id)}
function autoLast(x){return x.last?badge(x.last.status)+'<br><span class="hint">'+esc(dt(x.last.created))+'</span>'+(x.last.error?'<br><span class="hint">'+esc(x.last.error)+'</span>':""):'<span class="muted">暂未运行</span>'}
function autoCron(cron){const m=/^(\d{1,2}) (\d{1,2}) \* \* \*$/.exec(cron||"");return m?"每天 "+m[2].padStart(2,"0")+":"+m[1].padStart(2,"0"):cron||"—"}
function dialogCacheSummary(data){
 return data.updated_at?"已缓存 "+(data.items||[]).length+" 个会话 · "+dt(data.updated_at):"尚未读取会话，点击刷新；也可手动填写 ID 或链接。";
}
function autoPeerField(name,label,id="",title=""){
 return '<div class="automation-peer"><label>'+esc(label)+'<select data-searchable="true" data-auto-peer="'+name+'" aria-label="选择'+esc(label)+'"><option value="">请选择会话</option></select></label>'+field("ID / 用户名 / 消息链接",name,id,"text","支持会话 ID 或 Telegram 链接")+(title?'<span class="hint">当前：'+esc(title)+'</span>':"")+'</div>'
}
function autoEditor(kind,x,onSaved){
 const api=routeReader(refreshVersion);
 const forward=kind==="forward",title=forward?"转发规则":"定时任务",v=x||{};
 const body=field(forward?"规则名称":"任务名称","name",v.name||"")+'<div class="toolbar automation-dialog-toolbar"><button type="button" data-auto-dialogs>刷新会话</button><span class="hint" data-auto-dialog-status>正在读取缓存…</span></div><div class="'+(forward?"two":"")+'">'+(forward?autoPeerField("source","来源",v.source||"",v.source_title||""):"")+autoPeerField("target","目标",v.target||"",v.target_title||"")+'</div>'+
 (forward?'<div class="two">'+field("包含正则（空=全部）","include",v.include||"")+field("排除正则","exclude",v.exclude||"")+'</div>'+field("命令前缀（可选）","prefix",v.prefix||"","text","留空正常转发")+'<details class="automation-test"><summary>测试匹配（不发送）</summary><label>模拟消息<textarea data-auto-test rows="3" placeholder="输入消息正文"></textarea></label><div class="toolbar"><button type="button" data-auto-preview>测试匹配</button><span data-auto-result class="hint" role="status"></span></div></details>':
 '<div class="two">'+field("每日时间快捷填充","daily",/^(\d{1,2}) (\d{1,2}) \* \* \*$/.test(v.cron||"")?autoCron(v.cron).slice(3):"","time")+field("Cron 五段时间","cron",v.cron||"0 9 * * *")+'</div><label>实际发送的消息<textarea name="message" rows="4" placeholder="例如 /checkin">'+esc(v.message||"")+'</textarea></label><div class="toolbar"><button type="button" data-auto-preview>预览执行时间</button><span class="hint">仅计算时间，不发送消息</span></div><div data-auto-result class="hint automation-next-times" role="status"></div>')+
 '<div class="toolbar automation-live-toolbar">'+(forward?'<input data-auto-test-ref type="text" maxlength="512" aria-label="指定测试消息链接或编号" placeholder="指定来源消息链接 / ID（可选）">':"")+'<button type="button" data-auto-live-test>实际测试</button><span class="hint">实际发送一次，确认后执行</span></div><p data-auto-live-result class="hint" role="status"></p>'+
 '<div class="toolbar">'+checkbox("启用此"+(forward?"规则":"任务"),"enabled",Boolean(v.enabled))+'<span class="hint">总开关打开时，启用后将自动执行。</span></div>';
 const d=archiveModal((x?"编辑":"新建")+title,body,"保存"+(forward?"规则":"任务"),async data=>{
   if(!data.name.trim()||!data.target.trim()||(forward&&!data.source.trim()))throw Error("请填写名称和会话");
   if(x)data.id=x.id;delete data.daily;
   await api(forward?"/rules":"/schedules",data);toast("已保存");await onSaved().catch(e=>toast("已保存，列表更新失败："+e.message))
 });
 d.classList.add("automation-editor");
 const form=d.querySelector("form"),loadBtn=d.querySelector("[data-auto-dialogs]"),result=d.querySelector("[data-auto-result]");
 let dialogSeq=0;
 const status=d.querySelector("[data-auto-dialog-status]");
 function applyDialogs(data){
   const list=data.items||[];
   for(const el of d.querySelectorAll("[data-auto-peer]")){const current=form.elements[el.dataset.autoPeer].value;el.replaceChildren(new Option("请选择会话",""));for(const r of list)el.add(new Option(r.title||r.chat,r.chat));el.value=list.some(r=>r.chat===current)?current:""}
   status.textContent=dialogCacheSummary(data);
 }
 async function loadDialogs(refresh=false){
   const seq=++dialogSeq;
   if(refresh){loadBtn.disabled=true;status.textContent="正在刷新会话…"}
   try{const data=refresh?await api("/dialogs/refresh",{}):await api("/dialogs");if(d.open&&seq===dialogSeq)applyDialogs(data)}
   catch(e){if(d.open&&seq===dialogSeq)status.textContent=e.message+"；可手动填写 ID 或链接。"}
   finally{if(refresh&&d.open&&seq===dialogSeq)loadBtn.disabled=false}
 }
 loadBtn.onclick=()=>loadDialogs(true);
 for(const el of d.querySelectorAll("[data-auto-peer]")){el.onchange=()=>{if(el.value)form.elements[el.dataset.autoPeer].value=el.value};form.elements[el.dataset.autoPeer].addEventListener("input",()=>{if(form.elements[el.dataset.autoPeer].value!==el.value)el.value=""})}
 loadDialogs();
 if(!forward)form.elements.daily.onchange=()=>{if(form.elements.daily.value){const [h,m]=form.elements.daily.value.split(":").map(Number);form.elements.cron.value=m+" "+h+" * * *"}};
 const previewBtn=d.querySelector("[data-auto-preview]");previewBtn.onclick=async()=>{previewBtn.disabled=true;result.textContent="正在检查…";try{if(forward){const r=await api("/rules/test",{include:form.elements.include.value,exclude:form.elements.exclude.value,text:d.querySelector("[data-auto-test]").value});result.textContent=r.matches?"匹配成功":"不匹配"}else{const r=await api("/schedules/preview",{cron:form.elements.cron.value});result.replaceChildren();const heading=document.createElement("div");heading.textContent="接下来执行时间";result.append(heading);for(const t of r.times){const line=document.createElement("div");line.textContent=dt(t);result.append(line)}}}catch(e){result.textContent=e.message}finally{previewBtn.disabled=false}}
 const liveBtn=d.querySelector("[data-auto-live-test]"),liveResult=d.querySelector("[data-auto-live-result]");
 liveBtn.onclick=async()=>{
   if(liveBtn.disabled)return;
   liveBtn.disabled=true;liveResult.classList.remove("error");liveResult.textContent="正在读取测试配置…";
   try{
     const data=formData(form);
     if(!data.name.trim()||!data.target.trim()||(forward&&!data.source.trim()))throw Error("请先填写名称和会话");
     const values={kind,name:data.name,target:data.target,source:data.source||"",include:data.include||"",exclude:data.exclude||"",prefix:data.prefix||"",message:data.message||"",cron:data.cron||"",message_ref:d.querySelector("[data-auto-test-ref]")?.value.trim()||""};
     const r=await api("/automation/test/prepare",values);
     if(!d.open)return;
     const source=r.source?'<div class="hint">来源：'+esc(r.source.title)+'（'+esc(r.source.id)+'） · 消息 #'+esc(r.source_message_id)+'</div>':"";
     const attachments=r.attachments?.length?'<div class="hint">'+r.attachments.map(x=>esc(x)).join("<br>")+'</div>':"";
     const content='<p>将通过当前 Telegram 个人账号实际'+(forward?"转发或发送":"发送")+'一次，目标如下：</p><div class="info-strip"><strong>'+esc(r.target.title)+'</strong>（'+esc(r.target.id)+'）</div>'+source+'<div class="hint">'+esc(r.mode)+'</div><pre class="automation-test-message">'+esc(r.text)+'</pre>'+attachments+'<p class="hint">不会保存当前表单或改变任务开关、执行时间。正常任务仍按计划运行，请确认这是一条可以真实发送的消息。</p>';
     liveResult.textContent="预览已准备，尚未发送";
     archiveModal(forward?"确认实际转发测试":"确认实际发送测试",content,forward?"确认测试转发":"确认测试发送",async()=>{
       liveResult.textContent="正在实际发送…";
       try{
         const outcome=await api("/automation/test/send",{token:r.token,confirm:true});
         if(!d.open)return;
         liveResult.classList.toggle("error",!outcome.ok);
         liveResult.textContent=outcome.message+(outcome.message_id?" · 目标消息 #"+outcome.message_id:"");
         toast(outcome.ok?"实际测试成功":outcome.message)
       }catch(e){if(d.open){liveResult.classList.add("error");liveResult.textContent=e.message;toast(e.message)}}
     })
   }catch(e){if(d.open){liveResult.classList.add("error");liveResult.textContent=e.message;toast(e.message)}}
   finally{if(d.open)liveBtn.disabled=false}
 };

}
async function automationManagement(n,kind){
 const api=routeReader(n);
 const forward=kind==="forward",prefix=forward?"fwd":"sched",endpoint=forward?"/rules":"/schedules",title=forward?"转发规则":"定时任务",setting=forward?"forward_enabled":"schedule_enabled";
 let size=Math.max(1,Math.min(200,Math.trunc(Number(stateGet(prefix+"-page-size",20)))||20)),current=1,pages=1,rows=[],summary=null,seq=0,busy=false,q="",state="",signature="",batchMode=false,batchBusy=false;const selected=new Set();
 const $a=id=>$("#"+prefix+"-"+id);
 put(n,card(forward?"自动转发":"定时任务",'<div class="automation-overview"><div><div class="row"><strong>总开关</strong><label class="switch automation-master-switch"><input id="'+prefix+'-master" type="checkbox" disabled><span id="'+prefix+'-master-state"></span></label><button class="text-button" data-go="logs" data-go-tab="'+(forward?"forward":"schedule")+'">查看执行日志 '+icon("arrow")+'</button></div><p class="hint">'+(forward?"只转发已启用规则匹配的新消息，不触发自己的发出消息。":"按配置的时间发送指定消息；执行结果不明时不会盲目重发。")+'</p></div><div class="automation-metrics" id="'+prefix+'-metrics"></div></div>')+
 card(title,'<div class="automation-toolbar"><input id="'+prefix+'-q" aria-label="搜索'+title+'" placeholder="搜索名称、会话、关键词"><select id="'+prefix+'-filter" aria-label="筛选状态"><option value="">全部状态</option><option value="enabled">已启用</option><option value="paused">已暂停</option></select><button id="'+prefix+'-search" type="button">搜索</button><button id="'+prefix+'-reset" type="button">重置</button><span class="spacer"></span><button class="primary" id="'+prefix+'-new" type="button">新建'+(forward?"规则":"任务")+'</button></div><div id="'+prefix+'-batch-bar" class="toolbar batch-mode-bar hidden"><label class="batch-select-all"><input id="'+prefix+'-select-all" type="checkbox"><span>全选本页</span></label><span id="'+prefix+'-selected" class="muted">已选 0 项</span><button id="'+prefix+'-unselect" type="button">取消选择</button><div id="'+prefix+'-batch-actions" class="toolbar source-batch-actions hidden"><select id="'+prefix+'-batch-action" aria-label="批量操作"><option value="enable">批量启用</option><option value="pause">批量暂停</option><option value="delete">批量删除</option></select><button id="'+prefix+'-batch-run" type="button">批量执行</button></div><button id="'+prefix+'-batch-exit" type="button">退出</button></div><div id="'+prefix+'-batch-result" class="hint" role="status"></div><div id="'+prefix+'-result" class="hint" aria-live="polite"></div><div id="'+prefix+'-table">'+loadingRegion("正在加载"+title+"…")+'</div>'+listPager(prefix,size),"",listBatchToggle(prefix+"-batch-toggle"))+listScrollTools(prefix));
 bindListScroll(prefix);
 function syncBatch(){
   const valid=new Set(rows.map(x=>x.id));if(!batchMode)selected.clear();for(const id of [...selected])if(!valid.has(id))selected.delete(id);
   $a("batch-bar").classList.toggle("hidden",!batchMode);$a("batch-actions").classList.toggle("hidden",!batchMode||!selected.size);
   $a("selected").textContent="已选 "+selected.size+" 项";
   const all=$a("select-all");all.checked=rows.length>0&&selected.size===rows.length;all.indeterminate=selected.size>0&&!all.checked;all.disabled=batchBusy||!rows.length;
   $a("unselect").disabled=batchBusy||!selected.size;$a("batch-run").disabled=batchBusy||!selected.size;$a("batch-action").disabled=batchBusy;$a("batch-exit").disabled=batchBusy;
   const toggle=$a("batch-toggle");toggle.classList.toggle("active",batchMode);toggle.setAttribute("aria-pressed",String(batchMode));toggle.title=batchMode?"退出批量选择":"批量选择";toggle.setAttribute("aria-label",batchMode?"退出批量选择":"进入批量选择");toggle.disabled=batchBusy;
   for(const box of document.querySelectorAll("[data-auto-select]")){box.checked=selected.has(box.dataset.autoSelect);box.disabled=batchBusy}
 }
 function setBatch(enabled){if(batchBusy)return;batchMode=enabled;selected.clear();draw()}
 function draw(){
   if(!summary)return;const stats=summary.stats;
   $a("master-state").innerHTML='<span class="badge '+(summary.master?"ok":"")+'">'+(summary.master?"已开启":"已关闭")+'</span>';
   $a("master").disabled=false;$a("master").checked=summary.master;
   $a("metrics").innerHTML=[["全部",stats.total],["已启用",stats.enabled],["已暂停",stats.total-stats.enabled]].map(([k,v])=>'<div><span class="muted">'+k+'</span><strong>'+v+'</strong></div>').join("");
   $a("result").textContent="共 "+summary.total+" 条"+title+" · 当前页 "+rows.length+" 条";
   $a("page").textContent="第 "+current+" / "+pages+" 页";$a("prev").disabled=current<=1;$a("next").disabled=current>=pages;$a("jump").max=pages;if(document.activeElement!==$a("jump"))$a("jump").value=current;
   const heads=forward?["名称","来源","目标","匹配 / 转发方式","状态","最近执行","操作"]:["名称 / 目标","执行计划","发送内容","下次计划","状态","最近执行","操作"];
   const cell=(label,content,cls="")=>'<td data-label="'+label+'" class="wrap '+cls+'">'+content+'</td>';
   $a("table").innerHTML=rows.length?'<div class="table-wrap automation-table '+(forward?"automation-forward-table":"automation-schedule-table")+'"><table><thead><tr>'+heads.map(h=>'<th>'+h+'</th>').join("")+'</tr></thead><tbody>'+rows.map(x=>{
    const problem=x.cron_error||["failed","uncertain"].includes(x.last?.status);
    const ops='<div class="row automation-actions list-action-grid"><button type="button" data-auto-edit="'+esc(x.id)+'">编辑</button><button type="button" data-auto-toggle="'+esc(x.id)+'">'+(x.enabled?"暂停":"启用")+'</button>'+(problem?'<button type="button" data-auto-validate="'+esc(x.id)+'">检查配置</button>':"")+'<button type="button" class="danger" data-auto-delete="'+esc(x.id)+'">删除</button></div>';
    const text=s=>'<div class="automation-snippet" title="'+esc(s)+'">'+esc(s)+'</div>';
    const name=content=>'<div class="automation-name">'+(batchMode?'<input type="checkbox" class="square-check" data-auto-select="'+esc(x.id)+'" aria-label="选择 '+esc(x.name)+'">':"")+'<div>'+content+'</div></div>';
    return '<tr>'+ (forward?cell("名称",name('<strong>'+esc(x.name)+'</strong>'))+cell("来源",autoPeer(x.source,x.source_title))+cell("目标",autoPeer(x.target,x.target_title))+cell("匹配 / 转发方式",text("包含："+(x.include||"全部"))+(x.exclude?text("排除："+x.exclude):"")+text(x.prefix?"方式：添加前缀":"方式：转发原消息")):cell("名称 / 目标",name('<strong>'+esc(x.name)+'</strong><br>'+autoPeer(x.target,x.target_title)))+cell("执行计划",esc(autoCron(x.cron))+(autoCron(x.cron)!==x.cron?'<br><span class="hint">'+esc(x.cron)+'</span>':""))+cell("发送内容",text(x.message))+cell("下次计划",esc(dt(x.next))+(x.cron_error?'<div class="error">'+esc(x.cron_error)+'</div>':"")))+cell("状态",autoStatus(x))+cell("最近执行",autoLast(x))+cell("操作",ops)+'</tr>'
   }).join("")+'</tbody></table></div>':empty("暂无"+title);
   document.querySelectorAll("[data-auto-select]").forEach(el=>el.onchange=()=>{if(!batchMode||batchBusy)return;if(el.checked)selected.add(el.dataset.autoSelect);else selected.delete(el.dataset.autoSelect);syncBatch()});
   syncBatch();
   bindButtons("[data-auto-edit]",d=>autoEditor(kind,rows.find(x=>x.id===d.autoEdit),()=>load(true)));
   bindButtons("[data-auto-validate]",d=>archiveModal("检查配置",'<p>重新检查会话权限与任务配置，不会发送消息或改变启停状态。</p>',"开始检查",async()=>{const r=await api(endpoint+"/"+encodeURIComponent(d.autoValidate)+"/validate",{});toast(r.message||"配置检查通过，未发送消息")}));

   bindButtons("[data-auto-toggle]",async d=>{const x=rows.find(r=>r.id===d.autoToggle);if(!x)return;const change=async()=>{await api(endpoint+"/"+x.id+"/toggle",{enabled:!x.enabled});await load(true)};if(!x.enabled&&summary.master){archiveModal("启用"+(forward?"规则":"任务"),'<p>启用「'+esc(x.name)+'」后，将按配置自动执行。</p>',"确认启用",change)}else await change()});
   bindButtons("[data-auto-delete]",d=>{const x=rows.find(r=>r.id===d.autoDelete);if(x)archiveModal("删除"+(forward?"规则":"任务"),'<p>确认删除「'+esc(x.name)+'」？此配置将停止后续执行，历史运行记录会保留。</p>',"确认删除",async()=>{await api(endpoint+"/"+x.id+"/delete",{});toast("已删除");await load(true)},true)})
 }
 async function load(force=false){if(n!==refreshVersion||(!force&&busy))return;const stamp=++seq;busy=true;
   try{const data=await api(endpoint+"?"+new URLSearchParams({page:current,page_size:size,state,q}));if(n!==refreshVersion||stamp!==seq)return;summary=data;current=data.page;pages=data.pages;rows=data.items;const next=JSON.stringify(data);if(force||signature!==next){signature=next;draw()}}
   finally{if(stamp===seq)busy=false}
 }
 $a("master").onchange=()=>{if(!summary)return;const enabled=$a("master").checked;$a("master").checked=summary.master;const change=async()=>{await api("/settings",{[setting]:enabled});toast(enabled?"已开启":"已暂停");await load(true)};if(enabled)archiveModal("开启"+(forward?"自动转发":"定时任务"),'<p>开启后，已启用的'+title+'将按照配置自动执行。暂停的项目不受影响。</p>',"确认开启",change);else archiveModal("暂停全部",'<p>暂停总开关后不再自动执行，已有配置和运行记录均保留。</p>',"确认暂停",change)};
 $a("new").onclick=()=>autoEditor(kind,null,()=>load(true));
 $a("batch-toggle").onclick=()=>setBatch(!batchMode);$a("batch-exit").onclick=()=>setBatch(false);
 $a("unselect").onclick=()=>{selected.clear();syncBatch()};
 $a("select-all").onchange=e=>{if(!batchMode||batchBusy)return;selected.clear();if(e.target.checked)rows.forEach(x=>selected.add(x.id));syncBatch()};
 $a("batch-run").onclick=()=>{
   if(!selected.size||batchBusy)return;
   const ids=[...selected],action=$a("batch-action").value,labels={enable:"批量启用",pause:"批量暂停",delete:"批量删除"},notes={enable:"仅启用选中的项目，总开关打开时才会自动执行，不会立刻主动发送测试消息。",pause:"停止选中任务后续执行，已经发送或正在发送的消息不可撤回。",delete:"删除选中的配置，正在执行的任务会跳过；历史日志和防重复发送记录保留。"};
   archiveModal(labels[action],'<p>确认处理 '+ids.length+' 条'+title+'？</p><div class="info-strip">'+notes[action]+'</div>',"确认"+labels[action].slice(2),async()=>{
     batchBusy=true;syncBatch();try{
      const result=await api(endpoint+"/batch",{action,ids});
      for(const item of result.items)if(item.ok)selected.delete(item.id);
      const text="成功 "+result.success+" 项 · 跳过 "+result.skipped+" 项 · 失败 "+result.failed+" 项";
      const issues=result.items.filter(x=>!x.ok).map(x=>(rows.find(r=>r.id===x.id)?.name||x.id)+"："+x.message);
      $a("batch-result").textContent=text+(issues.length?"；"+issues.join("；"):"");toast(text);await load(true).catch(e=>toast("操作已完成，列表更新失败："+e.message))
     }finally{batchBusy=false;syncBatch()}
   },action==="delete")
 };

 function jump(value){if(batchBusy)return;selected.clear();current=Math.max(1,Math.min(pages,Math.trunc(Number(value))||1));load(true).then(()=>{if(n===refreshVersion)$a("result").scrollIntoView({block:"start",behavior:listScrollBehavior()})}).catch(e=>toast(e.message))}
 $a("prev").onclick=()=>jump(current-1);$a("next").onclick=()=>jump(current+1);$a("jump-form").onsubmit=e=>{e.preventDefault();jump($a("jump").value)};
 function changeSize(){const el=$a("size");if(!el.checkValidity())return;const value=Number(el.value);if(value===size)return;size=value;stateSet(prefix+"-page-size",size);jump(1)}
 $a("size").onchange=changeSize;$a("size-form").onsubmit=e=>{e.preventDefault();changeSize()};
 function search(){if(batchBusy)return;selected.clear();q=$a("q").value.trim();state=$a("filter").value;current=1;load(true).catch(e=>toast(e.message))}
 $a("search").onclick=search;$a("filter").onchange=search;$a("q").onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();search()}};
 $a("reset").onclick=()=>{$a("q").value="";$a("filter").value="";search()};
 await load(true).catch(e=>{const retry=()=>load(true).catch(err=>routeRegionError($a("table"),n,err,retry));routeRegionError($a("table"),n,e,retry)});if(n!==refreshVersion)return;timer=setInterval(()=>{if(document.visibilityState==="visible"&&!batchBusy&&!document.querySelector("dialog[open]"))load().catch(()=>{})},5000)
}
async function forward(n){return automationManagement(n,"forward")}
async function schedule(n){return automationManagement(n,"schedule")}
function logRows(r){return r.length?r.map(x=>'<div class="log"><span class="muted">'+esc(dt(x.date))+'</span><span class="badge">'+esc(logKind(x.kind))+'</span><span>'+logStatus(x.level||"info")+' '+esc(x.detail)+'</span></div>').join(""):empty("暂无重要事件")}
async function logs(n){return renderLogs(n)}
async function settings(n){
 const api=routeReader(n);let c=null;
 if(!put(n,card("聊天归档设置",'<div id="archive-settings">'+loadingRegion("正在加载聊天归档设置…")+'</div>')+card("AI 设置",'<div id="ai-settings">'+loadingRegion("正在加载 AI 设置…")+'</div>')+card("MCP 设置",'<div id="mcp-settings">'+loadingRegion("正在加载 MCP 设置…")+'</div>')+card("配置备份与迁移",'<p>导出当前工作空间配置；含登录凭证的配置需妥善保存。</p><div class="toolbar"><button id="config-export">导出配置</button><button id="credential-backup">导出配置（包含登录凭证）</button></div><div class="divider"></div><p class="hint">自动识别普通配置、含登录凭证的配置及旧加密文件。所有导入项默认停用；含凭证的配置仅能导入空工作空间。</p><input type="file" id="config-file" accept=".yaml,.yml,.json,.txt,.tghub"><div class="toolbar"><button id="import-preview">预览导入</button><button id="import-apply" class="primary" disabled>确认导入</button></div><p id="import-result" class="hint"></p>')+card("数据清理",'<p class="hint">仅操作当前工作空间，清空前需要验证管理员密码。</p><div class="toolbar"><button id="clear-local-messages" class="danger">清空历史消息</button><button id="clear-local-logs" class="danger">清空本机日志</button></div>')+card("关于",'<p>TG Hub '+esc(document.querySelector('meta[name="tg-hub-version"]')?.content||"未知版本")+' · 自托管管理中心</p><p class="hint">请仅处理本人有权限保存、下载或转发的内容。系统不绕过 Telegram 内容保护。</p><p class="hint"><a href="'+esc(document.querySelector("#source-link")?.href||"https://github.com/yzpLan/tg-hub")+'" target="_blank" rel="noopener noreferrer">本版本源码 · AGPL-3.0</a></p>')))return;
 async function loadArchiveSettings(){
   const region=$("#archive-settings");if(n!==refreshVersion||!region)return;region.innerHTML=loadingRegion("正在加载聊天归档设置…");
   try{
     c=await api("/settings");if(n!==refreshVersion)return;
     region.innerHTML='<p class="muted">归档设置对所有工作空间生效。</p><div class="info-strip">各工作空间聊天记录独立保存，可按需导出。</div><form id="system-form">'+field("新来源默认实时归档保留天数（0=永久）","archive_default_retention",c.archive_default_retention??30,"number")+field("消息归档间隔（分钟）","archive_projection_minutes",c.archive_projection_minutes??5,"number")+'<p class="hint">1–60 分钟；普通实时消息按间隔批量写入数据库，所有工作空间生效，网页仍实时更新。也可在采集来源中点击立即归档。</p>'+'<p class="hint">系统日志仅手动清理；Docker 容器自身的控制台日志由 Docker 管理。</p><button class="primary">保存设置</button></form>';
     const archiveInterval=$("#system-form input[name=archive_projection_minutes]");archiveInterval.min="1";archiveInterval.max="60";archiveInterval.step="1";archiveInterval.required=true;
     bindForm("#system-form",async d=>{d.archive_projection_minutes=Number(d.archive_projection_minutes);d.archive_default_retention=Number(d.archive_default_retention);c=await api("/settings",d);toast("设置已保存")});
   }catch(e){routeRegionError(region,n,e,loadArchiveSettings)}
 }
 function loadAI(){const region=$("#ai-settings");if(n!==refreshVersion||!region)return;region.innerHTML=loadingRegion("正在加载 AI 设置…");renderAiSettings(n).catch(e=>routeRegionError(region,n,e,loadAI))}
 function loadMCP(){const region=$("#mcp-settings");if(n!==refreshVersion||!region)return;region.innerHTML=loadingRegion("正在加载 MCP 设置…");renderMcpSettings(n).catch(e=>routeRegionError(region,n,e,loadMCP))}
 loadArchiveSettings();loadAI();loadMCP();
 $("#config-export").onclick=()=>location.href=apiPath("/config/export");
 async function confirmLocalClear(messages){
   const button=$(messages?"#clear-local-messages":"#clear-local-logs");button.disabled=true;
   try{
     const count=await api("/settings/clear-summary");if(n!==refreshVersion)return;
     const description=messages?"将清空当前工作空间全部本地聊天记录（"+count.messages+" 条，包括实时和历史同步）及 "+count.history_tasks+" 个历史同步任务。采集来源、下载文件、Telegram 消息及账号配置不受影响，之后继续采集新消息。":"将清空当前工作空间保留的运行日志（约 "+count.logs+" 条），不影响最近活动、任务防重复发送记录或正在执行的任务。保留本次操作日志。";
     archiveModal(messages?"清空历史消息":"清空本机日志",'<p class="danger">'+esc(description)+' 此操作不可恢复。</p><label class="field">管理员密码<input type="password" name="password" autocomplete="current-password" required></label>',"确认清空",async d=>{
       const r=await api(messages?"/settings/clear-messages":"/settings/clear-logs",{password:d.password,confirm:true});
       if(n!==refreshVersion)return;
       toast(messages?"已清空 "+r.messages+" 条本地聊天记录":"已清空 "+r.total+" 条历史日志");
       if(!messages)stateSet("log-live-cursor",null);
     },true);
   }catch(e){if(n===refreshVersion)toast(e.message)}
   finally{if(n===refreshVersion)button.disabled=false}
 }
 $("#clear-local-messages").onclick=()=>confirmLocalClear(true);
 $("#clear-local-logs").onclick=()=>confirmLocalClear(false);
 let importText="",importKind="",importSeq=0,importBusy=false;
 function invalidateImport(){importSeq++;importText="";importKind="";$("#import-apply").disabled=true;$("#import-result").textContent=""}
 $("#config-file").onchange=invalidateImport;
 $("#import-preview").onclick=async()=>{
   if(importBusy)return;invalidateImport();const seq=importSeq;importBusy=true;$("#import-preview").disabled=true;
   try{
     const f=$("#config-file").files[0];if(!f||f.size>190000)throw Error("请选择有效且不超过 190 KB 的配置文件");
     const content=(await f.text()).trim();if(n!==refreshVersion||seq!==importSeq)return;
     let encrypted=false;try{encrypted=atob(content.slice(0,20)).startsWith("TGHUB-BACKUP"+String.fromCharCode(1))}catch{}
     let credentials=false;try{credentials=JSON.parse(content)?.format==="tg-hub-config-credentials"}catch{}
     if(encrypted){
       importText=content;importKind="encrypted";
       $("#import-result").textContent="已识别包含登录凭证的旧加密配置。确认导入时需验证管理员密码及原备份密码。";
     }else if(credentials){
       if(f.size>120000)throw Error("配置文件不得超过 120 KB");
       importText=content;importKind="credentials";
       $("#import-result").textContent="已识别包含登录凭证的配置。请确认导入空工作空间。";
     }else{
       if(/\.tghub$/i.test(f.name))throw Error("加密配置文件格式无效");
       if(f.size>120000)throw Error("普通配置文件不得超过 120 KB");
       const r=await api("/config/import/preview",{content});if(n!==refreshVersion||seq!==importSeq)return;
       importText=content;importKind="plain";
       $("#import-result").textContent="待导入："+r.sources+" 个来源，"+r.rules+" 条转发，"+r.schedules+" 个定时任务，跳过 "+r.skipped+" 项。";
     }
     $("#import-apply").disabled=false;
   }catch(e){if(n===refreshVersion&&seq===importSeq)toast(e.message)}
   finally{importBusy=false;if(n===refreshVersion)$("#import-preview").disabled=false}
 };
 $("#import-apply").onclick=async()=>{
   if(!importText||importBusy)return;
   const content=importText,seq=importSeq;
   if(importKind==="encrypted"||importKind==="credentials"){restoreCredentials(content,seq,importKind==="encrypted");return}
   importBusy=true;$("#import-apply").disabled=true;
   try{
     await api("/config/import/apply",{content});if(n!==refreshVersion||seq!==importSeq)return;
     $("#import-result").textContent="已导入，新增规则均处于关闭状态。";importText="";importKind="";toast("导入完成");
   }catch(e){if(n===refreshVersion&&seq===importSeq){$("#import-apply").disabled=false;toast(e.message)}}
   finally{importBusy=false}
 };

 const adminPasswordField='<label class="field">管理员密码<input type="password" name="password" autocomplete="current-password" required></label>';
 $("#credential-backup").onclick=()=>{
   if(!window.isSecureContext){toast("请通过 HTTPS 页面操作含登录凭证的配置");return}
   archiveModal("导出配置（包含登录凭证）",'<p class="danger">包含 Telegram 登录凭证和已绑定的登录会话，文件未加密。请妥善保存，不要分享给他人。</p>'+adminPasswordField,"确认导出",async d=>{
     const r=await api("/config/credentials/export",{confirm:true,password:d.password});
     const url=URL.createObjectURL(new Blob([JSON.stringify(r)],{type:"application/json"})),a=document.createElement("a");a.href=url;a.download="TG-Hub-credentials-"+new Date().toISOString().slice(0,10)+".json";a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);
     toast("配置已导出，请妥善保管");
   },true);
 };
 function restoreCredentials(content,seq,encrypted){
   if(!window.isSecureContext){toast("请通过 HTTPS 页面操作含登录凭证的配置");return}
   const fields=encrypted?adminPasswordField+'<label class="field">原备份密码<input type="password" name="backup_password" autocomplete="current-password" required></label>':"";
   archiveModal("导入配置（包含登录凭证）",'<p>请使用空工作空间，导入不会覆盖已有账号。所有导入项与 Telegram 连接默认关闭，请停止旧实例后再启用，避免两端同时登录。</p>'+fields,"确认导入",async values=>{
     if(n!==refreshVersion||seq!==importSeq)throw Error("配置文件已变化，请重新预览");
     const r=encrypted?await api("/config/backup/restore",{password:values.password,backup_password:values.backup_password,content}):await api("/config/credentials/restore",{confirm:true,content});
     if(n!==refreshVersion||seq!==importSeq)return;
     $("#import-result").textContent="已导入："+r.sources+" 个来源、"+r.rules+" 条转发、"+r.schedules+" 个定时任务"+(r.personal_session?"，包含个人登录会话":"")+"；连接及任务默认关闭。";
     importText="";importKind="";$("#import-apply").disabled=true;toast("导入完成");
   });
 }

}
let profileDraft=null,profileOpenSeq=0,avatarReadSeq=0;
function avatarInto(el,avatar=profile.avatar,username=profile.username){
 el.replaceChildren();if(avatar&&/^data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+$/.test(avatar)){const img=document.createElement("img");img.alt="管理员头像";img.src=avatar;el.append(img)}else el.textContent=(username||"R").charAt(0).toUpperCase()
}
function drawDraft(){if(!profileDraft)return;avatarInto($("#edit-avatar"),profileDraft.preview??profileDraft.originalAvatar,$("#profile-form input[name=username]").value)}
function renderProfile(){["#header-avatar","#menu-avatar"].forEach(sel=>avatarInto($(sel)));if(!profileDraft)avatarInto($("#edit-avatar"));$("#profile-name").textContent=profile.username;$("#default-warning").classList.toggle("hidden",!profile.password_is_default);$("#profile-warning").classList.toggle("hidden",!profile.password_is_default)}
async function loadProfile(){profile=await api("/admin/profile");renderProfile()}
function closeProfileMenu(){if(!$("#profile-menu").classList.contains("hidden"))closeUnifiedSelect(false);$("#profile-menu").classList.add("hidden");$("#profile-toggle").setAttribute("aria-expanded","false")}
function openProfileMenu(){$("#profile-menu").classList.remove("hidden");$("#profile-toggle").setAttribute("aria-expanded","true")}
$("#profile-toggle").onclick=()=>$("#profile-menu").classList.contains("hidden")?openProfileMenu():closeProfileMenu();
document.addEventListener("click",e=>{if(!e.target.closest("#profile-menu,#profile-toggle,.ui-select-popover"))closeProfileMenu()});
document.addEventListener("keydown",e=>{if(e.key==="Escape")closeProfileMenu()});
async function openProfile(){closeProfileMenu();const seq=++profileOpenSeq;try{await loadProfile();if(seq!==profileOpenSeq)return;$("#profile-form").reset();$("#profile-error").textContent="";profileDraft={username:profile.username,originalAvatar:profile.avatar,avatar:undefined,preview:undefined};$("#profile-form input[name=username]").value=profile.username;drawDraft();if(!$("#profile-dialog").open)$("#profile-dialog").showModal()}catch(e){toast(e.message)}}
$("#open-profile").onclick=openProfile;$("#default-warning").onclick=openProfile;
$("#profile-close").onclick=()=>$("#profile-dialog").close();$("#profile-dialog").addEventListener("close",()=>{if($("#profile-dialog").open)return;avatarReadSeq++;profileDraft=null;$("#profile-form").reset();$("#profile-error").textContent="";$("#profile-save").disabled=false});$("#profile-dialog").addEventListener("click",e=>{if(e.target===$("#profile-dialog"))$("#profile-dialog").close()});
$("#open-settings").onclick=()=>{closeProfileMenu();navigate("settings")};$("#open-about").onclick=()=>{closeProfileMenu();navigate("settings");setTimeout(()=>{const cards=[...document.querySelectorAll("#main .card")],c=cards.find(x=>x.querySelector("h2")?.textContent==="关于");if(c)c.scrollIntoView({block:"start"})},350)};
document.querySelectorAll("[data-icon]").forEach(el=>el.innerHTML=icon(el.dataset.icon));
async function saveProfile(d){
 if(!profileDraft)throw Error("请重新打开个人信息");
 if(d.new!==d.confirm)throw Error("两次输入的新密码不一致");
 const changes={};if(d.username!==profileDraft.username)changes.username=d.username;if(d.new)changes.password=d.new;if(profileDraft.avatar!==undefined)changes.avatar=profileDraft.avatar;
 if(!Object.keys(changes).length){$("#profile-dialog").close();toast("没有需要保存的修改");return}
 const r=await api("/admin/profile",changes);
 if(r.reauth){if(changes.username)localStorage.setItem("tghub-username",changes.username);showLogin();toast("账号信息已保存，请重新登录");return}
 profile={username:r.username,avatar:r.avatar,password_is_default:r.password_is_default};profileDraft=null;renderProfile();$("#profile-dialog").close();toast("账号信息已保存")
}
$("#login-form").onsubmit=async e=>{e.preventDefault();try{const r=await api("/login",formData(e.target));localStorage.setItem("tghub-username",r.username);$("#login-error").textContent="";e.target.reset();showApp(r)}catch(e){$("#login-error").textContent=e.message}};
$("#profile-form").onsubmit=async e=>{e.preventDefault();$("#profile-error").textContent="";$("#profile-save").disabled=true;try{await saveProfile(formData(e.target))}catch(err){$("#profile-error").textContent=err.message}finally{$("#profile-save").disabled=false}};
$("#profile-form input[name=username]").oninput=drawDraft;
$("#avatar-file").onchange=async e=>{const file=e.target.files[0];if(!file||!profileDraft)return;const seq=++avatarReadSeq;const draft=profileDraft;$("#profile-save").disabled=true;try{if(file.size>2*1024*1024)throw Error("头像不能超过 2MB");if(!["image/png","image/jpeg","image/webp"].includes(file.type))throw Error("请选择 PNG、JPEG 或 WebP 图片");const data=await new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(r.result);r.onerror=reject;r.readAsDataURL(file)});if(profileDraft!==draft||seq!==avatarReadSeq)return;draft.avatar=String(data).split(",")[1];draft.preview=String(data);drawDraft();toast("头像已预览，保存后生效")}catch(err){toast(err.message||"头像读取失败")}finally{e.target.value="";if(seq===avatarReadSeq)$("#profile-save").disabled=false}};
$("#avatar-clear").onclick=()=>{if(!profileDraft)return;avatarReadSeq++;profileDraft.avatar=profileDraft.originalAvatar?"":undefined;profileDraft.preview="";drawDraft();$("#profile-save").disabled=false};
$("#logout").onclick=async()=>{try{await api("/logout",{})}finally{showLogin()}};
const themeMedia=matchMedia("(prefers-color-scheme: light)");
function applyTheme(mode){document.body.classList.toggle("light",mode==="light"||(mode==="system"&&themeMedia.matches));$("#theme-select").value=mode}
const savedTheme=localStorage.getItem("tghub-theme");applyTheme(["light","dark","system"].includes(savedTheme)?savedTheme:"system");
$("#theme-select").onchange=e=>{localStorage.setItem("tghub-theme",e.target.value);applyTheme(e.target.value)};
themeMedia.addEventListener("change",()=>{if($("#theme-select").value==="system")applyTheme("system")});
api("/session").then(r=>showApp(r)).catch(()=>showLogin())

const mcpRoles={read:"查询",manage:"查询＋任务管理",send:"查询＋任务管理＋消息发送"};
const mcpPreset={read:["archive_read","telegram_read","status_read"],manage:["archive_read","telegram_read","status_read","downloads","archive_manage","automation_manage"],send:["archive_read","telegram_read","status_read","downloads","archive_manage","automation_manage","message_send","private_read","private_send"]};
const mcpRoleScope={
 read:"查询归档、Telegram 群组/频道、运行状态和日志。",
 manage:"包含查询，并可管理下载、归档及自动化任务配置。",
 send:"包含查询与任务管理，可读取已有私聊，并在明确请求时向群组/频道、已有个人或机器人发送消息。"
};
function roleFields(role,capabilities,prefix,{inlinePassword=true}={}){
 return '<label class="field">权限<select name="role" id="'+prefix+'-role">'+Object.entries(mcpRoles).map(([r,l])=>'<option value="'+r+'" '+(r===role?'selected':'')+'>'+esc(l)+'</option>').join("")+'</select></label><p class="hint" id="'+prefix+'-role-info"></p>'+(inlinePassword?'<label class="field hidden" id="'+prefix+'-password">新增最高权限需验证管理员密码<input type="password" name="password" autocomplete="current-password" disabled></label>':"");
}
function bindRole(container,prefix,role,capabilities,{saved=null,entries=[]}={}){
 const select=container.querySelector("#"+prefix+"-role"),password=container.querySelector("#"+prefix+"-password"),input=password?.querySelector("input");
 const info=container.querySelector("#"+prefix+"-role-info"),fields=entries.map(name=>[name,container.querySelector('input[name="'+name+'"]')]).filter(([,el])=>el);
 // The selected preset is applied only when the enclosing form is saved.
 // Existing keys/configurations are not mutated merely by rendering the form.
 const selection=()=>[...mcpPreset[select.value]];
 selection.needsPassword=()=>select.value==="send"&&(!saved||saved.role!=="send"||Boolean(password)&&(selection().some(c=>!(saved.capabilities||[]).includes(c))||fields.some(([name,el])=>el.checked&&(!saved[name]||saved.reauthorize_required))));
 selection.clearPassword=()=>{if(input)input.value=""};
 function describe(clear=false){
   const need=selection.needsPassword();
   info.textContent=mcpRoleScope[select.value]+" 保存后按所选档位生效。"+(need&&!password?" 新增最高权限将在保存时验证管理员密码。":"");
   if(password){password.classList.toggle("hidden",!need);input.required=need;input.disabled=!need}
   if(clear||!need)selection.clearPassword();
 }
 describe(true);select.onchange=()=>describe(true);
 fields.forEach(([,el])=>el.addEventListener("change",()=>describe(true)));
 return selection;
}
async function renderMcpSettings(n){
 const api=routeReader(n);
 const s=await api("/mcp/settings");if(n!==refreshVersion||!$("#mcp-settings"))return;
 const box=$("#mcp-settings");
 box.innerHTML='<p class="hint">当前 Telegram 工作空间独立授权。每个访问密钥拥有自己的权限，默认只读。消息发送权限允许直接发送、转发和启用发送任务，请仅授予信任的客户端。</p><label class="square-check"><input id="mcp-enabled" type="checkbox" '+(s.enabled?'checked':'')+'><span>启用 MCP 服务</span></label><form id="mcp-rate-form"><label class="field">每个密钥每分钟请求数<input name="requests_per_minute" type="number" min="0" max="6000" step="1" required value="'+esc(s.requests_per_minute??0)+'"></label><p class="hint">0 = 不限制；例如 60 或 120。每个密钥独立计数，Telegram 查询和并发保护仍保留。</p><button type="submit">保存请求速率</button></form><label class="field">连接地址<input id="mcp-url" readonly value="'+esc(location.origin+"/mcp")+'"></label><p class="hint">Streamable HTTP · Authorization: Bearer 密钥。请使用 HTTPS 或安全的本地网络，不要公开分享密钥。</p><div class="toolbar"><button id="mcp-add" class="primary">生成访问密钥</button><button id="mcp-refresh">刷新</button></div><div id="mcp-key-list"></div>';
 const refresh=async()=>{if(n===refreshVersion)await renderMcpSettings(n)};
 box.querySelector("#mcp-enabled").onchange=async e=>{try{await api("/mcp/settings",{enabled:e.target.checked});toast("MCP 已保存");await refresh()}catch(err){toast(err.message);await refresh()}};
 box.querySelector("#mcp-rate-form").onsubmit=async e=>{
   e.preventDefault();if(n!==refreshVersion)return;
   const f=e.currentTarget,button=f.querySelector("button"),value=Number(f.elements.requests_per_minute.value);
   if(!f.reportValidity()||!Number.isSafeInteger(value)||value<0||value>6000)return;
   if(button.disabled)return;button.disabled=true;
   try{await api("/mcp/settings",{requests_per_minute:value});toast("请求速率已保存");await refresh()}catch(err){toast(err.message)}finally{button.disabled=false}
 };
 box.querySelector("#mcp-refresh").onclick=()=>refresh().catch(e=>toast(e.message));
 function secret(result){
   if(n!==refreshVersion)return;
   const wrap=document.createElement("div");wrap.className="info-strip";wrap.innerHTML='<strong>密钥仅显示一次，请立即复制保存。</strong><label class="field"><input readonly aria-label="访问密钥" value="'+esc(result.token)+'"></label><button type="button">复制密钥</button> <button type="button">关闭</button>';
   wrap.querySelector("button").onclick=()=>copyValue(result.token,"访问密钥");
   wrap.querySelectorAll("button")[1].onclick=()=>wrap.remove();box.prepend(wrap);
 }
 function editor(key){
   const k=key||{name:"",role:"read",enabled:true,capabilities:mcpPreset.read};let selection;
   const modal=archiveModal(key?"编辑访问密钥":"生成访问密钥",'<label class="field">密钥名称<input name="name" maxlength="60" required value="'+esc(k.name)+'"></label>'+roleFields(k.role,k.capabilities,"mcp-edit")+'<p class="hint">新增最高权限、扩大权限或重新启用最高权限密钥需管理员密码。</p>'+(key?'<label class="square-check"><input type="checkbox" name="enabled" '+(k.enabled?'checked':'')+'><span>启用此密钥</span></label>':''),key?"保存":"生成",async d=>{
     if(n!==refreshVersion)throw new Error("工作空间已切换");
     const body={name:d.name,role:d.role,capabilities:selection()};if(selection.needsPassword())body.password=d.password;if(key)body.enabled=d.enabled;
     const result=await api("/mcp/keys"+(key?"/"+key.id:""),body);
     selection.clearPassword();if(n!==refreshVersion)return;await refresh();if(result.token)secret(result);toast(key?"密钥设置已保存":"密钥已生成")
   });
   selection=bindRole(modal,"mcp-edit",k.role,k.capabilities,{saved:key,entries:key?["enabled"]:[]});modal.querySelectorAll("[data-modal-close]").forEach(b=>b.addEventListener("click",selection.clearPassword,true));modal.addEventListener("cancel",selection.clearPassword);modal.addEventListener("close",selection.clearPassword,{once:true});
 }
 box.querySelector("#mcp-add").onclick=()=>editor(null);
 for(const k of s.keys){
   const row=document.createElement("div");row.className="info-strip";
   row.innerHTML='<strong>'+esc(k.name)+'</strong> · '+esc(mcpRoles[k.role])+' · '+(k.enabled?'已启用':'已停用')+(k.reauthorize_required?'<p class="hint">旧版消息发送权限已降为任务管理。请编辑并输入管理员密码重新授予。</p>':'')+'<div class="toolbar"><button>编辑</button><button>轮换密钥</button><button class="danger">删除</button></div>';
   const b=row.querySelectorAll("button");b[0].onclick=()=>editor(k);
   b[1].onclick=()=>archiveModal("轮换访问密钥",'<p>旧密钥立即失效，需更新所有客户端。</p>'+(k.role==="send"?'<label class="field">管理员密码<input type="password" name="password" autocomplete="current-password" required></label>':""),"确认轮换",async d=>{if(n!==refreshVersion)throw new Error("工作空间已切换");const result=await api("/mcp/keys/"+k.id+"/rotate",d.password?{password:d.password}:{});await refresh();secret(result)});
   b[2].onclick=()=>archiveModal("删除访问密钥",'<p>删除后该密钥立即失效。</p>',"确认删除",async()=>{if(n!==refreshVersion)throw new Error("工作空间已切换");await api("/mcp/keys/"+k.id+"/delete",{});await refresh()});
   box.querySelector("#mcp-key-list").append(row)
 }
 if(!s.keys.length)box.querySelector("#mcp-key-list").textContent="暂无访问密钥";
}
const aiProviders=[
 ["DeepSeek","https://api.deepseek.com"],["OpenAI","https://api.openai.com/v1"],["Google Gemini","https://generativelanguage.googleapis.com/v1beta/openai"],["Claude（兼容测试）","https://api.anthropic.com/v1"],["Grok","https://api.grok.com/v1"],
 ["通义千问（百炼）","https://dashscope.aliyuncs.com/compatible-mode/v1"],["Kimi（月之暗面）","https://api.moonshot.cn/v1"],["智谱 GLM","https://open.bigmodel.cn/api/paas/v4"],["MiniMax","https://api.minimax.cn/v1"],["豆包（火山方舟）","https://ark.cn-beijing.volces.com/api/v3"],["百度千帆","https://qianfan.baidubce.com/v2"],["腾讯云 TokenHub","https://tokenhub.tencentmaas.com/v1"],["硅基流动","https://api.siliconflow.cn/v1"],["OpenRouter","https://openrouter.ai/api/v1"],["Groq","https://api.groq.com/openai/v1"]
];
function aiEndpoint(v){try{const u=new URL(v.trim());return u.origin+u.pathname.replace(/\/+$/,"").replace(/\/chat\/completions$/,"")}catch{return v.trim()}}
function aiProviderLabel(url){
 const preset=aiProviders.find(([,v])=>aiEndpoint(v)===aiEndpoint(url));if(preset)return preset[0];
 try{return new URL(url).hostname}catch{return "自定义"}
}
async function renderAiSettings(n){
 const api=routeReader(n),s=await api("/ai/settings");if(n!==refreshVersion||!$("#ai-settings"))return;
 const box=$("#ai-settings"),profiles=Array.isArray(s.profiles)?s.profiles:[];
 box.innerHTML='<p class="hint">在此管理模型。网页 AI 和机器人 /model 共用当前选中的模型和权限；问题及查询结果发送给所选模型服务。</p>'+(s.migration_notice?'<div class="info-strip">'+esc(s.migration_notice)+'</div>':"")+
 '<div class="ai-profile-heading"><h3>模型管理</h3><button id="ai-profile-add" class="primary" type="button">新增模型</button></div><div id="ai-profile-list" class="ai-profile-list"></div>'+
 '<form id="ai-settings-form" autocomplete="off"><h3>AI 启用与权限</h3><div class="ai-entry-options"><label class="square-check"><input type="checkbox" name="web_enabled" '+(s.web_enabled?'checked':'')+'><span>启用网页 AI</span></label><label class="square-check"><input type="checkbox" name="bot_enabled" '+(s.bot_enabled?'checked':'')+'><span>启用 Telegram Bot AI（授权用户私聊 /ai）</span></label></div>'+
 roleFields(s.role,s.capabilities,"ai-shared",{inlinePassword:false})+'<p class="hint">两入口共用此权限。最高权限可在明确请求中直接发送、转发或启用任务，请谨慎授予。</p><div class="toolbar"><button type="submit" class="primary">保存 AI 设置</button></div></form>';
 const current=()=>n===refreshVersion&&box.isConnected;
 const refresh=async(message)=>{if(!current())return;await renderAiSettings(n);toast(message)};
 function editor(profile){
   if(!current())return;
   const k=profile||{base_url:"",model:"",has_key:false,max_output_tokens:0,question_timeout_seconds:300},ident=profile?profile.id:"new";
   const modal=archiveModal(profile?"编辑模型配置":"新增模型配置",
     (profile?'<p class="hint">正在编辑 '+esc(k.model)+'。保存只修改这一项；如需同时保留不同模型，请使用新增模型。</p>':'<p class="hint">新增独立模型，保存不会替换或切换已有模型。</p>')+
     '<label class="field">模型服务商<select id="ai-provider"><option value="">自定义（OpenAI 兼容）</option>'+aiProviders.map(([name,url])=>'<option value="'+esc(url)+'">'+esc(name)+'</option>').join("")+'</select></label>'+
     '<label class="field">API 基础地址<input name="base_url" type="url" autocomplete="off" autocapitalize="none" spellcheck="false" inputmode="url" required value="'+esc(k.base_url)+'" placeholder="https://api.example.com/v1"></label>'+
     '<label class="field">API 密钥<input type="password" name="api_key" autocomplete="new-password" autocapitalize="none" spellcheck="false"></label><p class="hint" id="ai-key-status"></p>'+
     '<div class="toolbar"><button type="button" id="ai-models">查询模型</button><span class="hint" id="ai-model-status">按需查询服务商可用模型</span></div><label class="field">模型选择<select id="ai-model-select"><option value="">手动填写模型</option></select></label>'+
     '<label class="field">模型名称<input name="model" type="text" autocomplete="off" autocapitalize="none" spellcheck="false" required value="'+esc(k.model)+'" placeholder="选择或手动填写模型"></label>'+
     '<details id="ai-advanced" class="ai-advanced"><summary>高级设置（可选）</summary><label class="field">单次模型响应最大输出 Token<input type="number" name="max_output_tokens" min="0" max="16384" step="1" value="'+esc(Number(k.max_output_tokens)>0?k.max_output_tokens:"")+'" placeholder="自动（留空或 0）"></label><p class="hint">留空或 0 为自动；手动范围 256–16384。</p><label class="field">单次问答总超时（秒）<input type="number" name="question_timeout_seconds" min="30" max="900" step="1" required value="'+esc(k.question_timeout_seconds??300)+'"></label></details>'+
     '<div class="toolbar"><button id="ai-test" type="button">测试模型连接</button></div>',profile?"保存修改":"添加模型",async d=>{
       if(!current())throw Error("工作空间已切换，请重新打开");
       await api("/ai/profile/save",{profile_id:ident,base_url:d.base_url,api_key:d.api_key||null,model:d.model,max_output_tokens:Number(d.max_output_tokens||0),question_timeout_seconds:Number(d.question_timeout_seconds)});
       await refresh(profile?"模型配置已保存":"新模型已添加");
     });
   const form=modal.querySelector("form");form.id="ai-model-form";form.autocomplete="off";
   const provider=modal.querySelector("#ai-provider"),modelSelect=modal.querySelector("#ai-model-select"),status=modal.querySelector("#ai-model-status"),base=form.elements.base_url,key=form.elements.api_key,model=form.elements.model,output=form.elements.max_output_tokens,deadline=form.elements.question_timeout_seconds,advanced=modal.querySelector("#ai-advanced");
   let revision=0;
   const matchingPreset=()=>aiProviders.find(([,url])=>aiEndpoint(url)===aiEndpoint(base.value))?.[1]||"";
   function keyStatus(){const same=Boolean(k.has_key&&aiEndpoint(base.value)===aiEndpoint(k.base_url));key.placeholder=same?"已保存 · 留空保持":"可留空（无认证的自建 API）";modal.querySelector("#ai-key-status").textContent=same?"此模型已保存密钥，输入新密钥可替换。":"不会沿用其他模型或地址的密钥。"}
   function resetModels(){revision++;modelSelect.replaceChildren(new Option("手动填写模型",""));status.textContent="按需查询服务商可用模型"}
   function validateOutput(){const v=Number(output.value);output.setCustomValidity(output.value!==""&&v!==0&&v<256?"请输入 0（自动）或 256–16384 的整数":"")}
   output.addEventListener("input",validateOutput);validateOutput();for(const el of [output,deadline])el.addEventListener("invalid",()=>{advanced.open=true});
   provider.value=matchingPreset();keyStatus();
   provider.onchange=()=>{if(provider.value){base.value=provider.value;key.value="";model.value="";resetModels();keyStatus()}else base.focus()};
   base.oninput=()=>{provider.value=matchingPreset();key.value="";resetModels();keyStatus()};
   key.oninput=resetModels;modelSelect.onchange=()=>{if(modelSelect.value)model.value=modelSelect.value;else model.focus()};
   model.oninput=()=>{modelSelect.value=[...modelSelect.options].some(x=>x.value===model.value)?model.value:""};
   const draft=()=>({profile_id:ident,base_url:base.value,api_key:key.value||null,model:model.value});
   modal.querySelector("#ai-models").onclick=async e=>{
     const b=e.currentTarget,rev=revision;b.disabled=true;status.textContent="查询中…";
     try{if(!base.value.trim())throw Error("请先填写 API 地址");const result=await api("/ai/models",draft());if(rev!==revision||!modal.open||!current())return;
       modelSelect.replaceChildren(new Option("手动填写模型",""),...result.models.map(v=>new Option(v,v)));if(model.value&&result.models.includes(model.value))modelSelect.value=model.value;
       status.textContent="已获取 "+result.models.length+" 个模型"+(result.truncated?"（部分结果）":"")+"，请选择或手动填写";
     }catch(err){if(rev===revision&&modal.open&&current()){status.textContent=err.message;toast(err.message)}}finally{b.disabled=false}
   };
   modal.querySelector("#ai-test").onclick=async e=>{const b=e.currentTarget;b.disabled=true;b.textContent="测试中…";try{if(!base.value.trim())throw Error("请先填写 API 地址");const result=await api("/ai/test",draft());if(modal.open&&current())toast("模型连接成功："+result.model)}catch(err){if(modal.open&&current())toast(err.message)}finally{b.disabled=false;b.textContent="测试模型连接"}};
 }
 box.querySelector("#ai-profile-add").onclick=()=>editor(null);
 const list=box.querySelector("#ai-profile-list");
 for(const profile of profiles){
   const active=profile.id===s.active_profile,row=document.createElement("div");row.className="ai-profile-row";
   row.innerHTML='<div class="ai-profile-info"><strong>'+esc(profile.model.replace(/^models\//,""))+'</strong>'+(active?'<span class="badge ok">当前</span>':"")+'<span class="hint">'+esc(aiProviderLabel(profile.base_url))+' · '+(profile.has_key?"已保存密钥":"无密钥")+'</span></div><div class="ai-profile-row-actions"><button type="button" data-ai-use '+(active?'disabled':'')+'>设为当前</button><button type="button" data-ai-edit>编辑</button><button type="button" data-ai-delete class="danger" '+(active?'disabled title="请先在 AI 助手切换到其他模型"':"")+'>删除</button></div>';
   row.querySelector("[data-ai-use]").onclick=async e=>{const b=e.currentTarget;b.disabled=true;try{await api("/ai/profile/activate",{profile_id:profile.id});await refresh("已切换："+profile.model)}catch(err){toast(err.message);b.disabled=false}};
   row.querySelector("[data-ai-edit]").onclick=()=>editor(profile);
   row.querySelector("[data-ai-delete]").onclick=()=>archiveModal("删除模型配置",'<p>确认删除 '+esc(profile.model)+' 及其已保存密钥？不影响聊天记录。</p>',"确认删除",async()=>{if(!current())throw Error("工作空间已切换");await api("/ai/profile/delete",{profile_id:profile.id});await refresh("模型已删除")},true);
   list.append(row)
 }
 if(!profiles.length)list.innerHTML='<p class="hint">暂无模型，请先新增。</p>';
 const f=box.querySelector("#ai-settings-form"),selection=bindRole(box,"ai-shared",s.role,s.capabilities,{saved:s,entries:["web_enabled","bot_enabled"]});
 let authorizationDraft=null;
 function authorizeAiSettings(payload,submit){
   if(!current()||authorizationDraft)return;
   authorizationDraft={...payload,capabilities:[...payload.capabilities]};submit.disabled=true;let inFlight=false;
   const modal=archiveModal("验证管理员密码",'<p>新增最高权限需要验证管理员密码。</p><label class="field">管理员密码<input type="password" name="admin_password" autocomplete="current-password" required autofocus></label>',"确认保存",async d=>{
      if(!current()||!authorizationDraft)throw Error("工作空间已切换，请重新打开设置");
      inFlight=true;const input=modal.querySelector('input[name="admin_password"]'),cancel=modal.querySelectorAll("[data-modal-close]");cancel.forEach(b=>b.disabled=true);
      try{await api("/ai/policy",{...authorizationDraft,password:d.admin_password});await refresh("AI 设置已保存")}
      finally{inFlight=false;input.value="";cancel.forEach(b=>b.disabled=false)}
   });
   modal.querySelector("form").autocomplete="off";modal.addEventListener("cancel",e=>{if(inFlight)e.preventDefault()});modal.addEventListener("close",()=>{authorizationDraft=null;submit.disabled=false},{once:true});
 }
 f.onsubmit=async e=>{
   e.preventDefault();if(!current())return;const submit=f.querySelector("button[type=submit]");if(submit.disabled||authorizationDraft)return;
   const d=formData(f),payload={web_enabled:d.web_enabled,bot_enabled:d.bot_enabled,role:d.role,capabilities:selection()};
   if(selection.needsPassword()){authorizeAiSettings(payload,submit);return}
   submit.disabled=true;try{await api("/ai/policy",payload);await refresh("AI 设置已保存")}
   catch(err){if(current()&&err.message.includes("新增最高权限")){submit.disabled=false;authorizeAiSettings(payload,submit)}else if(current())toast(err.message)}
   finally{if(!authorizationDraft)submit.disabled=false}
 }
}

// Safe, limited Markdown: all input enters the DOM as text, never raw HTML.
function aiMarkdown(text){
 const root=document.createDocumentFragment();
 function inline(parent,line){
   const re=/(!?\[[^\]\n]+\]\([^\s)]+\)|\x60[^\x60\n]+\x60|\*\*[^*\n]+\*\*|__[^_\n]+__)/g;let index=0;
   for(const m of line.matchAll(re)){
     parent.append(document.createTextNode(line.slice(index,m.index)));const token=m[0];let el;
     if(token.startsWith("**")||token.startsWith("__")){el=document.createElement("strong");el.textContent=token.slice(2,-2)}
     else if(token.charCodeAt(0)===96){el=document.createElement("code");el.textContent=token.slice(1,-1)}
     else if(!token.startsWith("!")){
       const link=token.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
       if(link&&/^https?:\/\//i.test(link[2]))try{const url=new URL(link[2]);if(["http:","https:"].includes(url.protocol)&&!url.username&&!url.password){el=document.createElement("a");el.href=url.href;el.target="_blank";el.rel="noopener noreferrer";el.textContent=link[1]}}catch{}
     }
     parent.append(el||document.createTextNode(token));index=m.index+token.length;
   }
   parent.append(document.createTextNode(line.slice(index)));
 }
 const lines=String(text??"").replace(/\r\n?/g,"\n").split("\n");let paragraph=null,list=null,code=null;
 for(const line of lines){
   if(/^\x60\x60\x60/.test(line)){if(code){code=null}else{const pre=document.createElement("pre");code=document.createElement("code");pre.append(code);root.append(pre)}paragraph=null;list=null;continue}
   if(code){code.append(document.createTextNode((code.textContent?"\n":"")+line));continue}
   if(!line.trim()){paragraph=null;list=null;continue}
   const heading=line.match(/^(#{1,6})\s+(.+)$/),item=line.match(/^\s*(?:([-+*])\s+|(\d+)\.\s+)(.+)$/);
   if(heading){const h=document.createElement("h"+Math.min(6,heading[1].length+2));inline(h,heading[2]);root.append(h);paragraph=null;list=null;continue}
   if(item){const tag=item[2]?"OL":"UL";if(!list||list.tagName!==tag){list=document.createElement(tag);root.append(list)}const li=document.createElement("li");inline(li,item[3]);list.append(li);paragraph=null;continue}
   list=null;
   if(!paragraph){paragraph=document.createElement("p");root.append(paragraph)}else paragraph.append(document.createElement("br"));
   inline(paragraph,line);
 }
 return root;
}
async function aiChat(n){
 const api=routeReader(n),PAGE_SIZE=30;
 // A clear started on the previous visit must finish before loading history.
 if(aiClearPromise){try{await aiClearPromise}catch{}if(n!==refreshVersion)return}
 const s=await api("/ai/chat");if(n!==refreshVersion)return;
 const disabled=!s.enabled;
 put(n,card("AI 助手",'<p class="hint">问答及查询结果会发送给已配置的模型服务。</p>'+(disabled?'<div class="info-strip">当前网页 AI 未启用，已保存的历史会话仍可查看或清空。 <button class="text-button" data-go="settings">前往系统设置</button></div>':"")+'<div id="ai-scroll" class="ai-scroll"><div id="ai-history-tools" class="ai-history-tools hidden"><button type="button" id="ai-history-more">加载更早会话</button><span id="ai-history-status" class="hint" role="status"></span></div><div id="ai-chat-list" role="log" aria-live="polite"></div></div><form id="ai-question-form"><label class="field">你的问题<textarea name="question" rows="2" maxlength="3000" required aria-controls="ai-slash-menu" placeholder="输入问题，或输入 / 查看命令" '+(disabled?"disabled":"")+'></textarea></label><div id="ai-slash-menu" class="ai-slash-menu hidden" role="listbox" aria-label="快捷命令"></div><div class="ai-composer-hints"><p class="hint ai-keyboard-hint">Enter 发送 · Shift + Enter 换行</p><span class="hint" id="ai-busy" role="status"></span></div><div class="toolbar ai-chat-toolbar"><button id="ai-clear" type="button">清空会话</button><div class="ai-model-bar hidden" id="ai-chat-model-bar"><select id="ai-chat-model" aria-label="当前模型"></select></div><button type="submit" class="primary" '+(disabled?"disabled":"")+'>发送</button></div></form>'));
 const list=$("#ai-chat-list"),scroller=$("#ai-scroll"),f=$("#ai-question-form"),clear=$("#ai-clear"),submit=f.querySelector("button[type=submit]"),question=f.elements.question,more=$("#ai-history-more");
 const modelSelect=$("#ai-chat-model"),modelBar=$("#ai-chat-model-bar"),slashMenu=$("#ai-slash-menu");
 const commands=(Array.isArray(s.commands)?s.commands:[]).filter(x=>x&&/^[a-z]+$/.test(x.name)&&typeof x.label==="string");
 let activeProfile=s.active_profile||"",switchingModel=false,modelSignature="",slashItems=[],slashIndex=0;
 function paintModels(data){
   if(!Array.isArray(data.profiles)||typeof data.active_profile!=="string")return;
   activeProfile=data.active_profile;
   const models=data.profiles.filter(x=>x&&/^[0-9a-f]{16}$/.test(x.id));
   const sig=JSON.stringify(models.map(x=>[x.id,x.model,x.provider||x.base_url]));
   if(sig!==modelSignature){
     modelSignature=sig;modelSelect.replaceChildren(...models.map(x=>{let host=x.provider||"";try{if(!host&&x.base_url)host=new URL(x.base_url).hostname}catch{}const service=aiProviders.find(([,url])=>new URL(url).hostname===host)?.[0]||host;return new Option(String(x.model||"")+(service?" · "+service:""),x.id)}));
   }
   modelSelect.value=activeProfile;modelBar.classList.toggle("hidden",!models.length||disabled);
 }
 function hideSlash(){slashItems=[];slashMenu.classList.add("hidden");question.setAttribute("aria-expanded","false");question.removeAttribute("aria-activedescendant")}
 function chooseSlash(item){if(!item)return;question.value="/"+item.name+(item.argument?" ":"");question.focus({preventScroll:true});question.setSelectionRange(question.value.length,question.value.length);hideSlash()}
 function highlightSlash(){
   const options=[...slashMenu.querySelectorAll("button")];options.forEach((b,i)=>b.setAttribute("aria-selected",String(i===slashIndex)));
   const selected=options[slashIndex];if(selected){question.setAttribute("aria-activedescendant",selected.id);selected.scrollIntoView({block:"nearest"})}
 }
 function refreshSlash(){
   const m=/^\/([a-z]*)$/i.exec(question.value);
   if(!m||disabled||switchingModel){hideSlash();return}
   slashItems=commands.filter(x=>x.name.startsWith(m[1].toLowerCase()));
   if(!slashItems.length){hideSlash();return}
   slashIndex=0;slashMenu.replaceChildren(...slashItems.map((item,i)=>{
     const b=document.createElement("button");b.type="button";b.id="ai-slash-"+i;b.className="ai-slash-option";b.setAttribute("role","option");b.tabIndex=-1;
     const name=document.createElement("strong");name.textContent="/"+item.name;const desc=document.createElement("span");desc.textContent=item.label;b.append(name,desc);
     b.addEventListener("mousedown",e=>e.preventDefault());b.onclick=()=>chooseSlash(item);return b;
   }));slashMenu.classList.remove("hidden");question.setAttribute("aria-expanded","true");highlightSlash();
 }
 paintModels(s);
 question.addEventListener("input",refreshSlash);question.addEventListener("blur",()=>{setTimeout(()=>{if(document.activeElement!==question&&!slashMenu.contains(document.activeElement))hideSlash()},180)});
 const entries=new Map(),questions=new Map();
 let nextBefore=null,hasMore=false,olderLoading=false,clearing=false,viewRecord=null,legacySequence=0,olderLoaded=false,historyRevision=s.revision,historyChecking=false,historyStateUnavailable=false,clearWebRevision=s.clear_web_revision,clearTelegramRevision=s.clear_telegram_revision,telegramScope=s.telegram_scope;
 const isCurrent=()=>n===refreshVersion;
 const requestId=m=>typeof m?.request_id==="string"&&m.request_id?m.request_id:"";
 function keyOf(m){const id=requestId(m);return id?"r:"+id+":"+m.role:Number.isSafeInteger(m.turn_id)?"t:"+m.turn_id+":"+m.role:"legacy:"+(++legacySequence)}
 function requestMessage(messages,id,role){return messages.find(m=>requestId(m)===id&&m.role===role)}
 function cleanStatus(value){return ["completed","failed","pending","interrupted"].includes(value)?value:"completed"}
 function setBusy(){
   const busy=Boolean(clearing||switchingModel||viewRecord&&!viewRecord.done);
   modelSelect.disabled=disabled||busy;submit.disabled=disabled||busy;clear.disabled=busy||(!entries.size&&!hasMore);more.disabled=olderLoading||clearing;
   $("#ai-busy").textContent=clearing?"正在清空…":switchingModel?"正在切换…":busy?"处理中…":"";
 }
 function cursorFrom(response){
   const before=response.next_before;
   nextBefore=Number.isSafeInteger(before)&&before>0?before:null;
   hasMore=Boolean(response.has_more&&nextBefore!==null);
   $("#ai-history-tools").classList.toggle("hidden",!hasMore);
   more.disabled=olderLoading;
   setBusy();
 }
 function makeEntry(role){
   const el=document.createElement("div");el.className="ai-chat-bubble "+(role==="user"?"ai-user":"ai-assistant");
   const name=document.createElement("strong");name.textContent=role==="user"?(s.display_name||"我"):"AI 助手";
   const body=document.createElement("div");body.className="ai-chat-text";el.append(name,body);return {el,body,name};
 }
 function retryButton(entry,id,text){
   if(!id||!text||disabled)return;
   const button=document.createElement("button");button.type="button";button.className="text-button ai-retry-turn";button.textContent="重试此问题";
   button.onclick=()=>{
     if(!isCurrent()||submit.disabled)return;
     // Reuse the durable request ID for an explicit retry. An interrupted
     // send may already have happened; a new ID would defeat reservation.
     aiRetry={id,question:text};question.value=text;question.focus();
     toast("已填入原问题，请核实先前操作结果后再发送")
   };
   entry.body.append(button);
 }
 function renderEntry(entry,m){
   const status=cleanStatus(m.status),id=requestId(m);
   entry.el.classList.remove("ai-pending","ai-response-error");entry.el.removeAttribute("aria-busy");entry.body.replaceChildren();
   entry.el.dataset.status=status;
   const source=m.source==="telegram"?"telegram":"web";
   entry.el.dataset.source=source;
   entry.name.textContent=(m.role==="user"?(source==="telegram"&&m.sender_name?String(m.sender_name):s.display_name||"我"):"AI 助手")+" · "+(source==="telegram"?"Telegram":"网页");
   if(id)entry.el.dataset.requestId=id;
   if(Number.isSafeInteger(m.turn_id))entry.el.dataset.turnId=String(m.turn_id);
   if(m.role==="user"){entry.body.textContent=String(m.content??"");return}
   if(status==="pending"){
     entry.body.textContent="正在处理…";entry.el.classList.add("ai-pending");entry.el.setAttribute("aria-busy","true");return;
   }
   if(status==="failed"||status==="interrupted"){
     entry.el.classList.add("ai-response-error");
     const text=document.createElement("div");text.textContent=String(m.content||(status==="interrupted"?"上次问答未完成，执行结果可能未确认，请核实后重新提问。":"问答未完成，请重试。"));
     entry.body.append(text);if(m.source!=="telegram")retryButton(entry,id,questions.get(id));return;
   }
   entry.body.append(aiMarkdown(String(m.content??"")));
 }
 function ensureEntry(m,fragment=null){
   if(!m||!["user","assistant"].includes(m.role))return null;
   const id=requestId(m);if(m.role==="user"&&id)questions.set(id,String(m.content??""));
   const key=keyOf(m);let entry=entries.get(key);
   if(!entry){entry=makeEntry(m.role);entries.set(key,entry);(fragment||list).append(entry.el)}
   // A polling snapshot may still show "pending" while the live progress
   // bubble is showing a more recent stage. Keep the active bubble in place.
   if(!(entry.el.classList.contains("ai-pending")&&entry.body.querySelector(".ai-progress-title")&&cleanStatus(m.status)==="pending"))renderEntry(entry,m);
   return entry;
 }
 function applyHistoryScope(snapshot){
   // Only an authoritative explicit-clear generation or owner scope change
   // can remove older paginated history. Missing latest rows prove nothing.
   const webChanged=Number.isSafeInteger(snapshot.clear_web_revision)&&Number.isSafeInteger(clearWebRevision)&&snapshot.clear_web_revision!==clearWebRevision;
   const telegramChanged=(Number.isSafeInteger(snapshot.clear_telegram_revision)&&Number.isSafeInteger(clearTelegramRevision)&&snapshot.clear_telegram_revision!==clearTelegramRevision)||(typeof snapshot.telegram_scope==="string"&&typeof telegramScope==="string"&&snapshot.telegram_scope!==telegramScope);
   if(Number.isSafeInteger(snapshot.clear_web_revision))clearWebRevision=snapshot.clear_web_revision;
   if(Number.isSafeInteger(snapshot.clear_telegram_revision))clearTelegramRevision=snapshot.clear_telegram_revision;
   if(typeof snapshot.telegram_scope==="string")telegramScope=snapshot.telegram_scope;
   if(webChanged||telegramChanged){
     for(const [key,entry] of entries){
       const source=entry.el.dataset.source;
       if((webChanged&&source==="web")||(telegramChanged&&source==="telegram")){
         if(entry.el.dataset.requestId)questions.delete(entry.el.dataset.requestId);
         entry.el.remove();entries.delete(key)
       }
     }
     if(webChanged&&telegramChanged){olderLoaded=false;cursorFrom({has_more:false})}
   }
   return webChanged||telegramChanged;
 }
 const nearBottom=()=>scroller.scrollHeight-scroller.clientHeight-scroller.scrollTop<100;
 const bottom=()=>{scroller.scrollTop=scroller.scrollHeight};
 function mergeMessages(messages,prepend=false){
   const values=(Array.isArray(messages)?messages:[]).filter(m=>m&&["user","assistant"].includes(m.role));
   // Record questions first, even when a response appears before it.
   for(const m of values)if(m.role==="user"&&requestId(m))questions.set(requestId(m),String(m.content??""));
   const follow=nearBottom(),anchor=prepend?list.firstElementChild:null,top=anchor?.getBoundingClientRect().top;
   const fragment=document.createDocumentFragment();for(const m of values)ensureEntry(m,fragment);
   if(prepend){
     list.insertBefore(fragment,list.firstChild);
     if(anchor&&Number.isFinite(top))scroller.scrollTop+=anchor.getBoundingClientRect().top-top;
   }else{list.append(fragment);if(follow)bottom()}
 }
 mergeMessages(s.messages);cursorFrom(s);
 more.onclick=async()=>{
   if(olderLoading||clearing||!hasMore||!isCurrent())return;
   const cursor=nextBefore,scopeAtStart=[clearWebRevision,clearTelegramRevision,telegramScope];olderLoading=true;more.disabled=true;$("#ai-history-status").textContent="正在加载…";
   try{
     const r=await api("/ai/chat?"+new URLSearchParams({before:cursor,limit:PAGE_SIZE}));if(!isCurrent()||cursor!==nextBefore||scopeAtStart.some((v,i)=>v!==[clearWebRevision,clearTelegramRevision,telegramScope][i]))return;
     applyHistoryScope(r);mergeMessages(r.messages,true);olderLoaded=true;
     // An invalid/non-decreasing cursor must never create a request loop.
     if(r.has_more&&(!Number.isSafeInteger(r.next_before)||r.next_before>=cursor))cursorFrom({has_more:false});
     else cursorFrom(r);
     $("#ai-history-status").textContent="";
   }catch(err){if(isCurrent()&&err.name!=="AbortError")$("#ai-history-status").textContent=err.message||"加载失败，请重试"}
   finally{olderLoading=false;if(isCurrent())more.disabled=clearing}
 };
 bottom();
 let composing=false,compositionEnded=0;
 question.addEventListener("compositionstart",()=>{composing=true});
 question.addEventListener("compositionend",()=>{composing=false;compositionEnded=performance.now()});
 question.addEventListener("keydown",e=>{
   if(!composing&&!e.isComposing&&e.keyCode!==229&&slashItems.length){
     if(e.key==="Escape"){e.preventDefault();e.stopPropagation();hideSlash();return}
     if(e.key==="ArrowDown"||e.key==="ArrowUp"){e.preventDefault();slashIndex=(slashIndex+(e.key==="ArrowDown"?1:slashItems.length-1))%slashItems.length;highlightSlash();return}
     if((e.key==="Enter"||e.key==="Tab")&&!e.shiftKey&&!e.ctrlKey&&!e.altKey&&!e.metaKey){e.preventDefault();chooseSlash(slashItems[slashIndex]);return}
   }
   if(e.key!=="Enter"||e.shiftKey||e.altKey||e.ctrlKey||e.metaKey)return;
   if(composing||e.isComposing||e.keyCode===229||(compositionEnded&&performance.now()-compositionEnded<80))return;
   e.preventDefault();
   if(e.repeat||submit.disabled||!question.value.trim()||!isCurrent())return;
   f.requestSubmit(submit);
 });
 function adoptTerminal(record,response){
   // During an explicit retry the previous failed row can still be visible
   // briefly. A confirmed active request always takes precedence.
   // Never replace a confirmed response with a stale durable row after a save failure.
   if(record.done&&record.historySaved===false)return false;
   if(response.active&&response.active_request_id===record.id)return false;
   const m=requestMessage(response.messages||[],record.id,"assistant"),status=m&&cleanStatus(m.status);
   if(!m||status==="pending")return false;
   record.turnId=m.turn_id;record.status=status;record.source=m.source||record.source;
   if(status==="failed"||status==="interrupted")record.error=String(m.content||"上次问答未完成，请核实执行结果后重试。");
   else record.answer=String(m.content??"");
   record.done=true;return true;
 }
 function remoteRecord(snapshot,id){
   const user=requestMessage(snapshot.messages||[],id,"user");
   return {id,question:String(user?.content||questions.get(id)||""),turnId:user?.turn_id,source:user?.source||snapshot.active_source,sender_name:user?.sender_name,started:performance.now(),stage:"正在确认处理状态",done:false,remote:true,notify:null};
 }
 function attach(record){
   stopAiView();viewRecord=record;
   const meta={request_id:record.id,turn_id:record.turnId,source:record.source||"web",sender_name:record.sender_name};
   const user=ensureEntry({...meta,role:"user",content:record.question,status:"pending"});
   const pending=ensureEntry({...meta,role:"assistant",content:"正在处理…",status:"pending"});
   pending.el.classList.add("ai-pending");pending.el.setAttribute("aria-busy","true");
   pending.body.innerHTML='<div class="ai-progress-title"><span class="ai-progress-spinner" aria-hidden="true"></span><strong>正在处理…</strong></div><div class="ai-progress-detail"><span class="ai-progress-stage"></span><span class="ai-progress-count hidden"></span><span class="ai-progress-elapsed"></span></div>';
   bottom();
   const stage=pending.body.querySelector(".ai-progress-stage"),count=pending.body.querySelector(".ai-progress-count"),elapsed=pending.body.querySelector(".ai-progress-elapsed");
   let pollTimer=null,clockTimer=null,stopped=false;
   setBusy();
   function renderStatus(){
     if(stopped||!isCurrent())return;
     const serverElapsed=record.elapsed===undefined?null:record.elapsed+Math.max(0,Math.floor((performance.now()-(record.elapsedAt??performance.now()))/1000));
     const seconds=Math.max(0,Math.floor((performance.now()-record.started)/1000),serverElapsed??0);
     const time=seconds>=60?Math.floor(seconds/60)+" 分 "+seconds%60+" 秒":seconds+" 秒";
     stage.textContent=record.stage||"正在提交请求";
     const done=Number(record.processed),total=Number(record.total),hasCount=Number.isFinite(done)&&Number.isFinite(total)&&total>0;
     count.classList.toggle("hidden",!hasCount);count.textContent=hasCount?"已处理 "+Math.max(0,Math.min(total,done))+"/"+total+" 条":"";elapsed.textContent=record.remote&&serverElapsed===null?"正在确认耗时":"已用时 "+time;
   }
   function cleanup(){stopped=true;clearTimeout(pollTimer);clearInterval(clockTimer);if(record.notify===complete)record.notify=null}
   function complete(){
     if(stopped||!isCurrent()||!record.done)return;
     cleanup();aiViewCleanup=null;
     const status=record.status||(record.error?"failed":"completed");
     const follow=nearBottom();
     renderEntry(user,{...meta,turn_id:record.turnId,role:"user",content:record.question,status});
     renderEntry(pending,{...meta,turn_id:record.turnId,role:"assistant",content:record.error||record.answer,status});
     if(record.error&&record.source!=="telegram"&&!disabled&&!question.value){question.value=record.question;aiRetry={id:record.id,question:record.question}}
     viewRecord=null;if(aiRequestState===record)aiRequestState=null;setBusy();if(follow)bottom();if(!disabled&&matchMedia("(pointer:fine)").matches)question.focus({preventScroll:true});
   }
   async function poll(){
     if(stopped||!isCurrent()||record.done)return;
     const reads=[api("/ai/progress?"+new URLSearchParams({request_id:record.id}))];
     if(record.remote)reads.push(api("/ai/chat"));
     const [progress,latest]=await Promise.allSettled(reads);
     if(stopped||!isCurrent()||record.done)return;
     if(progress.status==="fulfilled"){
       const r=progress.value;if(r.active&&r.request_id===record.id){record.stage=String(r.stage||"处理中");record.processed=r.processed;record.total=r.total;record.elapsed=Math.max(0,Math.floor(Number(r.elapsed_seconds)||0));record.elapsedAt=performance.now();renderStatus()}
     }
     if(latest?.status==="fulfilled"){
       const snapshot=latest.value;
       applyHistoryScope(snapshot);mergeMessages(snapshot.messages);if(typeof snapshot.revision==="string")historyRevision=snapshot.revision;
       if(adoptTerminal(record,snapshot)){
         complete();
         if(snapshot.active&&snapshot.active_request_id&&snapshot.active_request_id!==record.id)attach(remoteRecord(snapshot,snapshot.active_request_id));
         return;
       }
       if(!snapshot.active||snapshot.active_request_id!==record.id){
         record.status="interrupted";record.error="未找到这次问答的完成结果，请核实执行结果后重新提问。";record.done=true;complete();
         if(snapshot.active&&snapshot.active_request_id)attach(remoteRecord(snapshot,snapshot.active_request_id));
         return;
       }
     }
     if(!stopped&&isCurrent()&&!record.done)pollTimer=setTimeout(poll,2500);
   }
   aiViewCleanup=cleanup;record.notify=complete;renderStatus();
   if(record.done){complete();return}
   clockTimer=setInterval(renderStatus,1000);pollTimer=setTimeout(poll,500);
 }
 // Persisted rows and the in-memory POST use the same request ID. A terminal
 // durable response wins over an old pending placeholder after navigation.
 if(aiRequestState){
   const record=aiRequestState;
   if(adoptTerminal(record,s)){
     aiRequestState=null;viewRecord=null;setBusy();
     if(record.error&&record.source!=="telegram"&&!disabled&&!question.value){question.value=record.question;aiRetry={id:record.id,question:record.question}}
     if(s.active&&s.active_request_id&&s.active_request_id!==record.id)attach(remoteRecord(s,s.active_request_id));
   }else if(record.done&&s.active&&s.active_request_id&&s.active_request_id!==record.id){
     // The old local outcome is rendered, then follow the authoritative active turn.
     attach(record);attach(remoteRecord(s,s.active_request_id));
   }else attach(record);
 }else if(s.active&&s.active_request_id)attach(remoteRecord(s,s.active_request_id));
 // A pending row without a confirmed active request must not spin forever.
 if(!viewRecord){
   for(const m of s.messages||[])if(m.role==="assistant"&&m.status==="pending"){
     const e=entries.get(keyOf(m));if(e)renderEntry(e,{...m,status:"interrupted",content:"处理状态未确认，请核实执行结果后重试。"})
   }
   setBusy();
 }
 // Cheap revision check only while this view is visible and idle. A newly
 // received Telegram turn is merged without forgetting earlier loaded pages.
 async function checkHistory(){
   if(historyStateUnavailable||historyChecking||document.hidden||!isCurrent()||viewRecord||clearing||olderLoading||document.querySelector(".archive-dialog[open]"))return;
   historyChecking=true;
   try{
     const state=await api("/ai/history-state");
     if(!isCurrent()||viewRecord||clearing)return;
     if(typeof state.revision!=="string"){historyStateUnavailable=true;return}
     if(!switchingModel)paintModels(state);
     if(state.revision===historyRevision&&!applyHistoryScope(state))return;
     const snapshot=await api("/ai/chat");
     if(!isCurrent()||viewRecord||clearing)return;
     applyHistoryScope(snapshot);mergeMessages(snapshot.messages);if(!hasMore&&!nextBefore&&!olderLoaded)cursorFrom(snapshot);
     historyRevision=typeof snapshot.revision==="string"?snapshot.revision:state.revision;
     if(snapshot.active&&snapshot.active_request_id)attach(remoteRecord(snapshot,snapshot.active_request_id));
     setBusy();
   }catch(e){if(e.name!=="AbortError"&&["请检查输入内容","Not Found"].includes(e.message))historyStateUnavailable=true}
   finally{historyChecking=false}
 }
 timer=setInterval(checkHistory,8000);
 modelSelect.onchange=async()=>{
   if(switchingModel||disabled||viewRecord&&!viewRecord.done)return;
   const id=modelSelect.value;if(!id||id===activeProfile)return;
   switchingModel=true;hideSlash();setBusy();
   try{const r=await api("/ai/profile/activate",{profile_id:id});if(!isCurrent())return;paintModels(r);toast("已切换："+(r.model||"模型"))}
   catch(err){if(isCurrent()){modelSelect.value=activeProfile;toast(err.message)}}
   finally{switchingModel=false;if(isCurrent())setBusy()}
 };
 f.onsubmit=async e=>{
   e.preventDefault();if(!isCurrent()||submit.disabled||aiRequestState&&!aiRequestState.done)return;const q=question.value.trim();if(!q)return;
   if(q==="/"||q.toLowerCase()==="/search"){refreshSlash();toast(q==="/search"?"请在 /search 后填写关键词":"请选择快捷命令");return}
   hideSlash();const id=aiRetry?.question===q?aiRetry.id:Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,"0")).join("");aiRetry={question:q,id};
   const record={id,question:q,started:performance.now(),stage:"正在提交请求",done:false,notify:null};aiRequestState=record;
   question.value="";attach(record);
   try{
     const r=await api("/ai/chat",{question:q,request_id:id,...(activeProfile?{profile_id:activeProfile}:{})});if(aiRequestState!==record)return;
     if(r.request_id&&r.request_id!==id)throw Error("响应与当前请求不一致，请重新确认");
     record.turnId=r.turn_id;record.status=r.status||"completed";
     if(!["uncertain","executing"].includes(r.operation_status))aiRetry=null;
     record.answer=String(r.answer??"");
     record.historySaved=r.history_saved;if(typeof r.revision==="string")historyRevision=r.revision;
     if(r.history_saved===false)toast("本次答复已返回，但历史记录保存失败");
   }catch(err){if(aiRequestState!==record)return;record.status="failed";record.error=String(err.message||err)}
   finally{if(aiRequestState===record){record.done=true;record.notify?.()}}
 };
 clear.onclick=()=>{
   if(clear.disabled||clearing)return;
   archiveModal("清空 AI 会话",'<p>清空当前账号在网页和 Telegram 的 AI 会话历史。不会删除 Telegram 原始聊天消息。</p>',"确认清空",async()=>{
   if(clear.disabled||clearing)return;clearing=true;setBusy();
   const clearRequest=api("/ai/clear",{});aiClearPromise=clearRequest;
   try{
     const cleared=await clearRequest;if(aiClearPromise!==clearRequest)return;if(typeof cleared.revision==="string")historyRevision=cleared.revision;applyHistoryScope(cleared);
     aiRetry=null;aiRequestState=null;stopAiView();
     if(isCurrent()){entries.clear();questions.clear();list.replaceChildren();olderLoaded=false;cursorFrom({has_more:false});toast("已清空会话")}
   }catch(e){if(isCurrent())throw e}
   finally{if(aiClearPromise===clearRequest)aiClearPromise=null;clearing=false;if(isCurrent())setBusy()}
   },true)
 };
}
