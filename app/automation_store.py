"""Workspace-scoped automation management, pagination and safe schedule preview."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from croniter import croniter
from . import db

def validate_cron(value):
    expression=" ".join(str(value).split())
    if len(expression.split())!=5 or re.search(r"\b[RH]\b",expression,re.I) or not croniter.is_valid(expression):
        raise ValueError("请输入固定的五段 Cron 表达式")
    expanded=croniter.expand(expression)[0]
    def values(xs,limit):
        return range(limit) if xs==["*"] else [int(x) for x in xs]
    times=sorted(h*60+m for h in values(expanded[1],24) for m in values(expanded[0],60))
    # Check all minute/hour combinations, including the midnight boundary.
    # Conservatively disallow any possible daily interval below five minutes.
    if not times or min(b-a for a,b in zip(times,times[1:]+[times[0]+1440]))<5:
        raise ValueError("定时发送间隔不得少于五分钟")
    return expression

def next_runs(expression,tz,count=3):
    expression=validate_cron(expression)
    try:
        it=croniter(expression,datetime.now(ZoneInfo(tz)))
        return [it.get_next(datetime).isoformat() for _ in range(count)]
    except (ValueError,OverflowError) as e:raise ValueError("无法计算下次执行时间，请检查日期与 Cron") from e

def dispatch_meta(kind,rid):
    prefix=("fwd:" if kind=="forward" else "sched:")+rid+":"
    rows=db.rows("SELECT status,created,error FROM dispatch WHERE key>=? AND key<? AND kind=? ORDER BY created DESC LIMIT 1",(prefix,prefix+"\uffff",kind))
    return rows[0] if rows else None

def decorate(kind,rows,cfg,connected):
    master=bool(cfg["forward_enabled" if kind=="forward" else "schedule_enabled"])
    known={r["chat"]:r["title"] for r in db.rows("SELECT chat,title FROM sources")}
    for row in rows:
        row["target_title"]=row.get("target_title") or known.get(row["target"],"")
        if kind=="forward":row["source_title"]=row.get("source_title") or known.get(row["source"],"")
        row["last"]=dispatch_meta(kind,row["id"])
        row["effective_status"]="paused" if not row["enabled"] else "master_off" if not master else "disconnected" if not connected else "enabled"
        if kind=="schedule":
            row["next"]=None;row["cron_error"]=""
            if row["enabled"] and master:
                try:row["next"]=next_runs(row["cron"],cfg["timezone"],1)[0]
                except ValueError as e:row["cron_error"]=str(e)
    return rows

def page(kind,page,page_size,state="",q="",connected=False):
    table="rules" if kind=="forward" else "schedules"
    page_size=max(1,min(200,int(page_size)));clauses=[];args=[]
    if state in ("enabled","paused"):clauses.append("enabled=?");args.append(int(state=="enabled"))
    if q.strip():
        cols=["name","target","target_title"]+(["source","source_title","include","exclude","prefix"] if kind=="forward" else ["message","cron"])
        clauses.append("("+" OR ".join("instr(lower("+c+"),lower(?))>0" for c in cols)+")");args.extend([q.strip()[:200]]*len(cols))
    where=" WHERE "+" AND ".join(clauses) if clauses else ""
    count=db.rows("SELECT COUNT(*) n FROM "+table+where,args)[0]["n"]
    pages=max(1,(count+page_size-1)//page_size);page=max(1,min(pages,int(page)))
    rows=db.rows("SELECT * FROM "+table+where+" ORDER BY name COLLATE NOCASE,id LIMIT ? OFFSET ?",(*args,page_size,(page-1)*page_size))
    stats=db.rows("SELECT COUNT(*) total,COALESCE(SUM(enabled),0) enabled FROM "+table)[0]
    cfg=db.settings()
    return {"items":decorate(kind,rows,cfg,connected),"total":count,"page":page,"page_size":page_size,"pages":pages,
            "stats":stats,"master":bool(cfg["forward_enabled" if kind=="forward" else "schedule_enabled"]),"connected":connected,"timezone":cfg["timezone"]}

def delete(kind,rid):
    table="rules" if kind=="forward" else "schedules"
    prefix=("fwd:" if kind=="forward" else "sched:")+rid+":"
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM dispatch WHERE key>=? AND key<? AND status='sending' AND kind=? LIMIT 1",(prefix,prefix+"\uffff",kind)).fetchone():
            raise ValueError("任务正在执行，请结束后再删除")
        if not c.execute("DELETE FROM "+table+" WHERE id=?",(rid,)).rowcount:raise ValueError("任务不存在或已删除")
    db.log(kind,"删除 1 条自动化配置（保留执行记录）")
