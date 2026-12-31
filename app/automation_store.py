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


_BATCH_KINDS={"forward":("forward","rules"),"rules":("forward","rules"),
              "schedule":("schedule","schedules"),"schedules":("schedule","schedules")}
_BATCH_ACTIONS={"enable":"启用","pause":"暂停","delete":"删除"}
_BATCH_ID=re.compile(r"[A-Za-z0-9_-]{1,64}")

def _batch_result(rid,ok,changed,message):
    return {"id":rid,"ok":ok,"changed":changed,"message":message}

def _inflight(conn,kind,rid):
    prefix=("fwd:" if kind=="forward" else "sched:")+rid+":"
    return bool(conn.execute("SELECT 1 FROM dispatch WHERE key>=? AND key<? AND status='sending' AND kind=? LIMIT 1",(prefix,prefix+"\uffff",kind)).fetchone())

def _enable_validation(kind,row,tz):
    if not isinstance(row.get("name"),str) or not row["name"].strip() or len(row["name"])>100:
        raise ValueError("请先填写有效的任务名称")
    if kind=="forward":
        for field in ("include","exclude"):
            value=row[field]
            if not isinstance(value,str) or len(value)>200:raise ValueError("正则表达式格式错误")
            try:re.compile(value)
            except re.error:raise ValueError("正则表达式格式错误") from None
        if not isinstance(row["prefix"],str) or len(row["prefix"])>300:
            raise ValueError("命令前缀过长，请先修改")
        if row["source"].strip().lstrip("@").lower()==row["target"].strip().lstrip("@").lower():
            raise ValueError("来源与目标不能相同")
    else:
        if not isinstance(row["message"],str) or not row["message"].strip() or len(row["message"])>4096:
            raise ValueError("请先填写有效的发送内容")
        validate_cron(row["cron"])
        next_runs(row["cron"],tz,1)

async def batch(kind,action,ids,engine):
    """Apply explicit checked selections, without contacting peers to send.

    Enable resolves/validates the selected off-configs first, then atomically
    compares and applies only unchanged configurations; pause/delete do not
    await Telegram. The global master switch and durable dispatch rows are
    intentionally untouched. Never include message bodies/peer credentials
    or raw Telegram/SQL exception text in results or event logs.
    """
    import asyncio
    if not isinstance(kind,str) or kind not in _BATCH_KINDS:raise ValueError("未知任务类型")
    if not isinstance(action,str) or action not in _BATCH_ACTIONS:raise ValueError("未知批量操作")
    if not isinstance(ids,(list,tuple)) or not ids or len(ids)>500 or any(not isinstance(i,str) or not _BATCH_ID.fullmatch(i) for i in ids):
        raise ValueError("请选择有效任务（每次最多 500 条）")
    ids=list(dict.fromkeys(ids))
    kind,table=_BATCH_KINDS[kind]
    selection=",".join("?" for _ in ids)
    snapshots={j["id"]:j for j in db.rows("SELECT * FROM "+table+" WHERE id IN ("+selection+")",ids)}
    outcomes={rid:_batch_result(rid,False,False,"任务不存在或已删除") for rid in ids if rid not in snapshots}
    updates={}
    tz=None;client=None;identity=None

    if action=="enable":
        tz=db.settings()["timezone"]
        client=getattr(engine,"user",None)
        identity=(getattr(engine,"user_identity",None) or {}).get("id")
        def connected():
            return (getattr(engine,"user_status",None)=="已连接" and
                    getattr(engine,"user",None) is client and
                    (getattr(engine,"user_identity",None) or {}).get("id")==identity)
        cache={}
        async def resolve(ref):
            if not isinstance(ref,str) or not ref.strip() or len(ref)>1024:
                return None
            if ref not in cache:
                try:
                    result=await asyncio.wait_for(engine.resolve(ref),timeout=15)
                    if (not isinstance(result,dict) or not isinstance(result.get("chat"),str) or
                            not re.fullmatch(r"-?[1-9][0-9]{0,19}",result["chat"]) or not isinstance(result.get("title"),str)):
                        cache[ref]=None
                    else:cache[ref]=(result["chat"],result["title"][:512])
                except asyncio.CancelledError:raise
                except Exception:cache[ref]=None
            return cache[ref]
        for rid in ids:
            row=snapshots.get(rid)
            if not row or row["enabled"]:continue
            try:_enable_validation(kind,row,tz)
            except ValueError as e:
                safe={"请先填写有效的任务名称","正则表达式格式错误","命令前缀过长，请先修改","来源与目标不能相同","请先填写有效的发送内容",
                      "请输入固定的五段 Cron 表达式","定时发送间隔不得少于五分钟","无法计算下次执行时间，请检查日期与 Cron"}
                message=str(e) if str(e) in safe else "任务配置无效，请先检查"
                outcomes[rid]=_batch_result(rid,False,False,message);continue
            except (TypeError,KeyError,AttributeError,OverflowError):
                outcomes[rid]=_batch_result(rid,False,False,"任务配置无效，请先检查");continue
            if not connected():
                outcomes[rid]=_batch_result(rid,False,False,"请先连接 Telegram 个人账号");continue
            if kind=="forward":
                source=await resolve(row["source"])
                if not source:
                    outcomes[rid]=_batch_result(rid,False,False,"无法解析来源会话，请检查连接及会话权限");continue
                # Do not make more Telegram calls if the user account switched
                # while a previous resolution was awaiting the network.
                if not connected():
                    outcomes[rid]=_batch_result(rid,False,False,"个人账号连接已变化，请重试");continue
            target=await resolve(row["target"])
            if not target:
                outcomes[rid]=_batch_result(rid,False,False,"无法解析目标会话，请检查连接及会话权限");continue
            if kind=="forward":
                if source[0]==target[0]:
                    outcomes[rid]=_batch_result(rid,False,False,"来源与目标不能相同");continue
                updates[rid]={"source":source[0],"source_title":source[1],"target":target[0],"target_title":target[1],"enabled":1}
            else:
                updates[rid]={"target":target[0],"target_title":target[1],"enabled":1}
        # A network lookup might have raced a reconnect or time zone change.
        # There is no await from this check through the final transaction.
        if not connected():
            for rid in updates:outcomes[rid]=_batch_result(rid,False,False,"个人账号连接已变化，请重试")
        elif kind=="schedule" and db.settings()["timezone"]!=tz:
            for rid in updates:outcomes[rid]=_batch_result(rid,False,False,"系统时区已变化，请重试")

    with db.conn(barrier=True) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for rid in ids:
            if rid in outcomes:continue
            current=conn.execute("SELECT * FROM "+table+" WHERE id=?",(rid,)).fetchone()
            if not current:
                outcomes[rid]=_batch_result(rid,False,False,"任务不存在或已删除");continue
            row=dict(current)
            if action=="enable" and row!=snapshots[rid]:
                outcomes[rid]=_batch_result(rid,False,False,"任务配置已变化，请重新选择");continue
            if action=="enable":
                if row["enabled"]:
                    outcomes[rid]=_batch_result(rid,True,False,"已经启用");continue
                values=updates.get(rid)
                if not values:
                    outcomes[rid]=_batch_result(rid,False,False,"任务未通过启用校验");continue
                # Fixed allow-list keys above, all values bound; never SQL
                # interpolation of IDs or input field values.
                conn.execute("UPDATE "+table+" SET "+",".join(key+"=?" for key in values)+" WHERE id=?",(*values.values(),rid))
                outcomes[rid]=_batch_result(rid,True,True,"已启用")
            elif action=="pause":
                running=_inflight(conn,kind,rid)
                message="已暂停（当前执行不受影响）" if running else "已暂停"
                if not row["enabled"]:
                    outcomes[rid]=_batch_result(rid,True,False,"已经暂停（当前执行不受影响）" if running else "已经暂停");continue
                conn.execute("UPDATE "+table+" SET enabled=0 WHERE id=?",(rid,))
                outcomes[rid]=_batch_result(rid,True,True,message)
            else:
                if _inflight(conn,kind,rid):
                    outcomes[rid]=_batch_result(rid,False,False,"任务正在执行，请结束后再删除");continue
                conn.execute("DELETE FROM "+table+" WHERE id=?",(rid,))
                outcomes[rid]=_batch_result(rid,True,True,"已删除（保留执行记录）")
        items=[outcomes[rid] for rid in ids]
        success=sum(item["ok"] and item["changed"] for item in items)
        skipped=sum(item["ok"] and not item["changed"] for item in items)
        failed=len(items)-success-skipped
        # Persist the controlled summary in the same transaction as the
        # configuration changes, including failures and no-op batches.
        detail=f"批量{_BATCH_ACTIONS[action]}配置：变更 {success} 条，跳过 {skipped} 条，失败 {failed} 条"
        if action=="delete":detail+="（保留执行记录）"
        conn.execute("INSERT INTO events(date,level,kind,detail) VALUES(?,?,?,?)",(db.utcnow(),"warning" if failed else "info",kind,detail))
        conn.execute("DELETE FROM events WHERE id < (SELECT COALESCE(MAX(id),0)-5000 FROM events)")
    return {"total":len(ids),"success":success,"failed":failed,"skipped":skipped,"items":items}
