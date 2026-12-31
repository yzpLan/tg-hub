"use strict";
// A single select adapter preserves the native control's value, form name,
// validation and change events, while giving every list the same UI.
const unifiedSelects=new WeakMap();
let unifiedOpen=null,unifiedSeq=0;
function batchIcon(){return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 6 2 2 3-4M11 6h10M3 12l2 2 3-4m3 2h10M3 18h5m3 0h10"/></svg>'}
function squareCheckbox(label,name,checked=false){return '<label class="square-check"><input type="checkbox" name="'+esc(name)+'" '+(checked?"checked":"")+'><span>'+esc(label)+'</span></label>'}
function isSelectMenuOpen(){return !!unifiedOpen}
function closeUnifiedSelect(restore=false){
 if(!unifiedOpen)return;const c=unifiedOpen;unifiedOpen=null;
 c.trigger.setAttribute("aria-expanded","false");c.menu?.remove();c.menu=null;c.signature="";
 if(restore&&c.trigger.isConnected&&!c.trigger.disabled)c.trigger.focus({preventScroll:true})
}
function unifiedAvatar(option){const a=document.createElement("span");a.className="ui-option-avatar";a.textContent=option.dataset.avatar;return a}
function unifiedLabel(select){
 if(select.getAttribute("aria-label"))return select.getAttribute("aria-label");
 const l=select.labels?.[0]||select.closest("label");
 if(l){const text=[...l.childNodes].filter(x=>x.nodeType===3).map(x=>x.textContent.trim()).filter(Boolean).join(" ");if(text)return text}
 return "选择选项"
}
function unifiedPosition(c){
 if(!c.menu)return;
 const b=c.trigger.getBoundingClientRect();if(!c.trigger.isConnected||b.bottom<0||b.top>innerHeight){closeUnifiedSelect(false);return}
 const width=Math.min(Math.max(b.width,150),innerWidth-16),below=innerHeight-b.bottom-10,above=b.top-10;
 const up=below<180&&above>below,max=Math.max(70,Math.min(320,up?above:below));
 c.menu.style.width=width+"px";c.menu.style.maxHeight=max+"px";c.menu.style.left=Math.max(8,Math.min(b.left,innerWidth-width-8))+"px";
 if(up){c.menu.style.top="auto";c.menu.style.bottom=Math.max(8,innerHeight-b.top+5)+"px"}
 else{c.menu.style.bottom="auto";c.menu.style.top=Math.min(innerHeight-75,b.bottom+5)+"px"}
}
function unifiedChoice(c,index){
 const option=c.select.options[index];if(!option||option.disabled||option.parentElement?.disabled)return;
 const changed=c.select.selectedIndex!==index;c.select.selectedIndex=index;
 closeUnifiedSelect(true);syncUnifiedSelect(c);
 if(changed){c.select.dispatchEvent(new Event("input",{bubbles:true}));c.select.dispatchEvent(new Event("change",{bubbles:true}))}
}
function buildUnifiedOptions(c,focus=false){
 if(!c.menu)return;const options=[...c.select.options],sig=JSON.stringify(options.map(o=>[o.value,o.text,o.disabled,!!o.parentElement?.disabled,o.dataset.avatar||""]));
 if(c.signature===sig&&!focus)return;c.signature=sig;c.menu.replaceChildren();
 options.forEach((o,i)=>{
  const b=document.createElement("button");b.type="button";b.className="ui-select-option";b.setAttribute("role","option");b.setAttribute("aria-selected",String(i===c.select.selectedIndex));b.disabled=o.disabled||!!o.parentElement?.disabled;b.tabIndex=-1;b.dataset.index=String(i);
  if(o.dataset.avatar)b.append(unifiedAvatar(o));
  const text=document.createElement("span");text.className="ui-option-text";text.textContent=o.textContent;b.append(text);
  const mark=document.createElement("span");mark.className="ui-option-mark";mark.setAttribute("aria-hidden","true");mark.textContent="✓";b.append(mark);
  b.onclick=e=>{e.preventDefault();e.stopPropagation();unifiedChoice(c,i)};c.menu.append(b)
 });
 if(!options.length){const no=document.createElement("div");no.className="ui-select-empty";no.textContent="没有可选项";c.menu.append(no)}
 unifiedPosition(c);if(focus){const target=c.menu.querySelector('[aria-selected="true"]:not(:disabled)')||c.menu.querySelector("button:not(:disabled)");target?.focus({preventScroll:true});target?.scrollIntoView({block:"nearest"})}
}
function openUnifiedSelect(c){
 if(c.trigger.disabled)return;if(unifiedOpen===c){closeUnifiedSelect(true);return}closeUnifiedSelect(false);
 unifiedOpen=c;c.trigger.setAttribute("aria-expanded","true");const menu=document.createElement("div");c.menu=menu;
 menu.id=c.id+"-menu";menu.className="ui-select-popover";menu.setAttribute("role","listbox");menu.setAttribute("aria-label",unifiedLabel(c.select));
 (c.select.closest("dialog[open]")||document.body).append(menu);
 menu.addEventListener("keydown",e=>{
  const enabled=[...menu.querySelectorAll("button:not(:disabled)")],i=enabled.indexOf(document.activeElement);
  if(e.key==="Escape"){e.preventDefault();e.stopImmediatePropagation();closeUnifiedSelect(true);return}
  if(e.key==="Tab"){closeUnifiedSelect(true);return}
  let next=-1;
  if(e.key==="ArrowDown")next=Math.min(enabled.length-1,i+1);
  else if(e.key==="ArrowUp")next=Math.max(0,i-1);
  else if(e.key==="Home")next=0;
  else if(e.key==="End")next=enabled.length-1;
  else if(e.key.length===1&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&e.key!==" "){const ch=e.key.toLocaleLowerCase();const search=[...enabled.slice(i+1),...enabled.slice(0,i+1)].find(x=>x.querySelector(".ui-option-text").textContent.toLocaleLowerCase().startsWith(ch));if(search)next=enabled.indexOf(search)}
  if(next>=0){e.preventDefault();e.stopPropagation();enabled[next]?.focus({preventScroll:true});enabled[next]?.scrollIntoView({block:"nearest"})}
 });
 buildUnifiedOptions(c,true)
}
function syncUnifiedSelect(c){
 const s=c.select,o=s.options[s.selectedIndex],label=o?.textContent||"请选择",avatar=o?.dataset.avatar||"";
 const sig=JSON.stringify([label,avatar]);
 if(c.displaySig!==sig){c.displaySig=sig;c.value.replaceChildren();if(avatar)c.value.append(unifiedAvatar(o));const t=document.createElement("span");t.className="ui-option-text";t.textContent=label;c.value.append(t)}
 const disabled=s.matches(":disabled");if(c.trigger.disabled!==disabled)c.trigger.disabled=disabled;
 const aria=unifiedLabel(s)+"："+label;if(c.trigger.getAttribute("aria-label")!==aria)c.trigger.setAttribute("aria-label",aria);
 if(unifiedOpen===c){if(disabled){closeUnifiedSelect(false);return}buildUnifiedOptions(c);for(const b of c.menu.querySelectorAll("[role=option]"))b.setAttribute("aria-selected",String(Number(b.dataset.index)===s.selectedIndex))}
}
function setupUnifiedSelect(s){
 if(unifiedSelects.has(s)||s.multiple||s.size>1)return;
 const wrap=document.createElement("span");wrap.className="ui-select";if(s.id)wrap.dataset.selectId=s.id;
 s.before(wrap);wrap.append(s);s.classList.add("ui-select-native");s.tabIndex=-1;s.setAttribute("aria-hidden","true");
 const trigger=document.createElement("button");trigger.type="button";trigger.className="ui-select-trigger";trigger.setAttribute("aria-haspopup","listbox");trigger.setAttribute("aria-expanded","false");
 const id="unified-select-"+(++unifiedSeq);trigger.setAttribute("aria-controls",id+"-menu");
 const value=document.createElement("span");value.className="ui-select-value";trigger.append(value);trigger.insertAdjacentHTML("beforeend",'<svg class="ui-select-chevron" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 8 5 5 5-5"/></svg>');wrap.append(trigger);
 const c={select:s,trigger,value,id,menu:null,displaySig:"",signature:""};unifiedSelects.set(s,c);
 for(const key of ["value","selectedIndex"]){const desc=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,key);if(desc?.get&&desc?.set)Object.defineProperty(s,key,{configurable:true,get(){return desc.get.call(this)},set(v){desc.set.call(this,v);syncUnifiedSelect(c)}})}
 trigger.onclick=e=>{e.preventDefault();e.stopPropagation();openUnifiedSelect(c)};
 trigger.onkeydown=e=>{if(["ArrowDown","ArrowUp","Home","End"].includes(e.key)){e.preventDefault();openUnifiedSelect(c)}else if(e.key==="Escape"&&unifiedOpen===c){e.preventDefault();e.stopPropagation();closeUnifiedSelect(true)}};
 s.addEventListener("change",()=>syncUnifiedSelect(c));s.addEventListener("input",()=>syncUnifiedSelect(c));s.addEventListener("invalid",e=>{e.preventDefault();trigger.focus();trigger.setAttribute("aria-invalid","true")});
 syncUnifiedSelect(c)
}
function refreshUnifiedSelects(){
 if(unifiedOpen&&!unifiedOpen.select.isConnected)closeUnifiedSelect(false);
 for(const s of document.querySelectorAll("select")){setupUnifiedSelect(s);const c=unifiedSelects.get(s);if(c)syncUnifiedSelect(c)}
}
let unifiedRefreshQueued=false;
function queueUnifiedRefresh(){if(unifiedRefreshQueued)return;unifiedRefreshQueued=true;queueMicrotask(()=>{unifiedRefreshQueued=false;refreshUnifiedSelects()})}
document.addEventListener("DOMContentLoaded",()=>{
 refreshUnifiedSelects();
 new MutationObserver(queueUnifiedRefresh).observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:["disabled","selected","label","aria-label"]});
 document.addEventListener("reset",()=>setTimeout(refreshUnifiedSelects,0),true);
 document.addEventListener("pointerdown",e=>{if(unifiedOpen&&!unifiedOpen.trigger.contains(e.target)&&!unifiedOpen.menu?.contains(e.target))closeUnifiedSelect(false)},true);
 window.addEventListener("resize",()=>{if(unifiedOpen)unifiedPosition(unifiedOpen)});
 window.addEventListener("scroll",e=>{if(unifiedOpen&&!unifiedOpen.menu?.contains(e.target))unifiedPosition(unifiedOpen)},true);
});
