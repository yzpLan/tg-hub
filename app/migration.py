import hashlib,json,re
from croniter import croniter
from datetime import datetime
import yaml
from .engine import UserError, peer_ref, source_ref
from . import db, archive_store, automation_store

def stable_id(kind,value):
    return hashlib.sha256((kind+json.dumps(value,sort_keys=True,ensure_ascii=True)).encode()).hexdigest()[:20]
def as_ref(value):
    return str(peer_ref(str(value)))
def cron_time(v):
    v=str(v).strip()
    if re.fullmatch(r"\d{1,2}:\d{2}",v):
        h,m=map(int,v.split(":"))
        if not 0<=h<=23 or not 0<=m<=59:raise UserError("时间无效")
        v=f"{m} {h} * * *"
    try:return automation_store.validate_cron(v)
    except ValueError as e:raise UserError(str(e))
def parse(raw):
    if not isinstance(raw,str) or not 1<=len(raw.encode())<=120000:raise UserError("配置文件大小应小于 120 KB")
    try:
        if any(isinstance(t,(yaml.tokens.AliasToken,yaml.tokens.AnchorToken)) for t in yaml.scan(raw)):raise UserError("不支持 YAML 引用")
        obj=yaml.safe_load(raw)
    except yaml.YAMLError:raise UserError("无法解析 JSON/YAML")
    if not isinstance(obj,dict):raise UserError("配置必须是对象")
    sources=[];rules=[];schedules=[];invalid=0
    # Native JSON export or legacy tg-message and scheduled-message YAML.
    for v in (obj.get("sources") or [])[:300] if isinstance(obj.get("sources"),list) else []:
        try:
            if isinstance(v,dict):
                ref=str(source_ref(v["chat"]));title=str(v.get("title",ref))[:150];key=str(v.get("keyword",""))[:200]
                days=v.get("retention_days")
                if days is not None:
                    # Legacy YAML/JSON may use numeric strings; preserve
                    # those without silently truncating fractions or booleans.
                    if isinstance(days,str) and re.fullmatch(r"[0-9]+",days.strip()):days=int(days)
                    if type(days) is not int or not 0<=days<=3650:raise UserError("保留天数无效")
            else:ref=str(source_ref(v));title=ref;key="";days=None
            sources.append((ref,title,key,days))
        except (KeyError,ValueError,TypeError,UserError):invalid+=1
    data=obj.get("rules",obj.get("transfer_message",[]))
    for v in data[:300] if isinstance(data,list) else []:
        try:
            src=as_ref(v.get("source",v.get("source_chat")));dst=as_ref(v.get("target",v.get("target_chat")))
            if src==dst:raise UserError("来源与目标相同")
            inc=v.get("include","")
            if not inc and isinstance(v.get("include_keywords"),list):inc="|".join(re.escape(str(k)) for k in v["include_keywords"])
            exc=str(v.get("exclude",""))[:200];inc=str(inc)[:200];pre=str(v.get("prefix",""))[:300]
            re.compile(inc);re.compile(exc);name=str(v.get("name",f"{src} → {dst}"))[:100]
            rules.append((stable_id("rule",[src,dst,inc,exc,pre]),name,src,dst,inc,exc,pre))
        except (AttributeError,ValueError,UserError,re.error):invalid+=1
    data=obj.get("schedules",obj.get("scheduled_messages",[]))
    for v in data[:300] if isinstance(data,list) else []:
        try:
            dst=as_ref(v.get("target",v.get("chat_id")));msg=str(v.get("message",""));cron=cron_time(v.get("cron",v.get("time")))
            if not 1<=len(msg)<=4096:raise UserError("消息无效")
            name=str(v.get("name",f"签到 {dst}"))[:100]
            schedules.append((stable_id("schedule",[dst,msg,cron]),name,dst,msg,cron))
        except (AttributeError,ValueError,UserError,KeyError):invalid+=1
    return sources,rules,schedules,invalid
def preview(raw):
    s,r,t,i=parse(raw)
    return {"sources":len(s),"rules":len(r),"schedules":len(t),"skipped":i,"credentials_imported":False}
def apply(raw):
    s,r,t,i=parse(raw)
    default=archive_store.default_days()
    with db.conn() as c:
        c.executemany("INSERT OR IGNORE INTO sources(chat,title,keyword,retention_days,enabled) VALUES(?,?,?,?,0)",[(ref,title,key,default if days is None else days) for ref,title,key,days in s])
        c.executemany("INSERT OR IGNORE INTO rules(id,name,source,target,include,exclude,prefix,enabled) VALUES(?,?,?,?,?,?,?,0)",r)
        c.executemany("INSERT OR IGNORE INTO schedules(id,name,target,message,cron,enabled) VALUES(?,?,?,?,?,0)",t)
    db.log("config","导入配置，所有新增任务默认关闭")
    return preview(raw)
