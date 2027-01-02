"""Durable Web administrator conversations, one stable owner per workspace.

The app currently has one administrator account. Its login sessions and
mutable username are not identities: authenticated sessions share the same
owner namespace within their separate workspace DB. No unrelated Bot/MCP/tool results
or internal reasoning are stored here. Linked Telegram owner turns have a separate source and verified owner ID. Runtime actor revision controls only
what prior context a new model request may see.
"""
import hashlib,json,re,time
from app import db as shared_db,workspaces
OWNER="local-web-administrator-v1"

def authorized(storage,wid,subject):
    if storage.WORKSPACE_ID!=wid or not re.fullmatch(r"[0-9a-f]{64}",subject or ""):return False
    row=workspaces.get(wid)
    if not row or row["state"]!="active":return False
    with shared_db.conn() as c:
        return bool(c.execute("SELECT 1 FROM sessions WHERE token=? AND expires>?",(subject,time.time())).fetchone())

def init(c):
    c.execute("""
        CREATE TABLE IF NOT EXISTS ai_web_history(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner TEXT NOT NULL,request_id TEXT NOT NULL,actor_id TEXT NOT NULL,
            actor_revision INTEGER NOT NULL,question TEXT NOT NULL,answer TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL CHECK(status IN ('pending','completed','failed','interrupted')),
            created TEXT NOT NULL,updated TEXT NOT NULL,response_meta TEXT NOT NULL DEFAULT '{}',
            UNIQUE(owner,request_id))
    """)
    cols={r["name"] for r in c.execute("PRAGMA table_info(ai_web_history)")}
    if "source" not in cols:c.execute("ALTER TABLE ai_web_history ADD COLUMN source TEXT NOT NULL DEFAULT 'web'")
    if "telegram_owner_id" not in cols:c.execute("ALTER TABLE ai_web_history ADD COLUMN telegram_owner_id TEXT NOT NULL DEFAULT ''")
    c.execute("CREATE INDEX IF NOT EXISTS ai_web_history_owner_id ON ai_web_history(owner,id)")
    c.execute("""CREATE TABLE IF NOT EXISTS ai_history_clear_generation(
        owner TEXT NOT NULL,source TEXT NOT NULL,telegram_owner_id TEXT NOT NULL DEFAULT '',
        revision INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(owner,source,telegram_owner_id))""")
    # A previous process cannot still be answering. Its unfinished action
    # may have an uncertain external outcome; never invent a response.
    c.execute("UPDATE ai_web_history SET status='interrupted' WHERE status='pending'")

def telegram_owner(wid):
    row=workspaces.get(wid)
    value=str(row.get("user_id") or "") if row and row["state"]=="active" else ""
    return value if re.fullmatch(r"[1-9][0-9]{0,18}",value) else ""

def _scope(wid,owner):
    return hashlib.sha256((wid+"|"+owner).encode()).hexdigest()[:24] if owner else ""

def _record_owner(source,telegram_owner_id=""):
    # The previous dev.4 reader selects OWNER only. A separate row namespace
    # ensures rolling back cannot expose Telegram history to that old reader.
    return OWNER if source=="web" else "telegram-owner:"+telegram_owner_id

def _visible_where(owner):
    if owner:return "((owner=? AND source='web') OR (owner=? AND source='telegram' AND telegram_owner_id=?))",(OWNER,_record_owner("telegram",owner),owner)
    return "(owner=? AND source='web')",(OWNER,)

def _state(c,wid,owner):
    where,args=_visible_where(owner)
    r=c.execute("SELECT count(*) n,COALESCE(MAX(id),0) mid,COALESCE(MAX(updated),'') updated FROM ai_web_history WHERE "+where,args).fetchone()
    def generation(source,tg=""):
        value=c.execute("SELECT revision FROM ai_history_clear_generation WHERE owner=? AND source=? AND telegram_owner_id=?",(OWNER,source,tg)).fetchone()
        return int(value[0]) if value else 0
    web_rev=generation("web");tg_rev=generation("telegram",owner) if owner else 0
    scope=_scope(wid,owner)
    revision=f"{r['n']}:{r['mid']}:{r['updated']}:{web_rev}:{tg_rev}:{scope}"
    return {"revision":revision,"clear_web_revision":web_rev,"clear_telegram_revision":tg_rev,"telegram_scope":scope}

def state(storage,wid,owner):
    with storage.read_snapshot() as c:return _state(c,wid,owner)

def trusted_context(value):
    if not isinstance(value,dict):return {}
    if value.get("workflow") not in ("overview","archive_digest","schedule_replies","telegram_query","archive_query"):return {}
    result={"workflow":value["workflow"],"state":value.get("state") if value.get("state") in ("queried","partial","empty","scope","failed") else "queried"}
    for key,pattern,n in (("refs",r"-?[1-9]\d{0,18}",300),("task_ids",r"[A-Za-z0-9_-]{1,64}",50),("topics",r"[a-z_]{1,32}",12)):
        rows=value.get(key)
        if isinstance(rows,list):result[key]=list(dict.fromkeys(x for x in rows[:n] if isinstance(x,str) and re.fullmatch(pattern,x)))
    for key in ("start","end"):
        stamp=value.get(key)
        if isinstance(stamp,str) and len(stamp)<=40 and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T[0-9:.+-]+)?",stamp):result[key]=stamp
    if value.get("mode") in ("highlights","full"):result["mode"]=value["mode"]
    if type(value.get("all_sources")) is bool:result["all_sources"]=value["all_sources"]
    # New explicit provenance marker, never inferred from legacy refs alone.
    target=value.get("reply_target")
    if result["workflow"]=="telegram_query" and result["state"]=="queried" and isinstance(target,str) and result.get("refs")==[target] and re.fullmatch(r"-?[1-9]\d{0,18}",target):result["reply_target"]=target
    return result

def latest_context(storage,actor,turn_id,source="web",telegram_owner_id=""):
    rows=storage.rows("""SELECT status,response_meta FROM ai_web_history
        WHERE owner=? AND actor_id=? AND actor_revision=? AND id<? AND source=? AND telegram_owner_id=? ORDER BY id DESC LIMIT 1""",
        (_record_owner(source,telegram_owner_id),actor["id"],actor["revision"],turn_id,source,telegram_owner_id))
    if not rows or rows[0]["status"]!="completed":return {}
    try:return trusted_context(json.loads(rows[0]["response_meta"]).get("trusted_context"))
    except (ValueError,TypeError,AttributeError):return {}

def _meta(response):
    result={}
    if type(response.get("tool_calls")) is int:result["tool_calls"]=response["tool_calls"]
    state=response.get("operation_status")
    if state in ("done","executing","uncertain","failed","sent"):result["operation_status"]=state
    cover=response.get("coverage")
    if isinstance(cover,dict):
        result["coverage"]={k:v for k,v in cover.items() if k in ("processed","total","model_calls") and type(v) is int and v>=0}
    usage=response.get("usage")
    if isinstance(usage,dict) and usage.get("usage_status") in ("not_used","complete","partial","unknown"):
        keys=("model_calls","usage_reported_calls","usage_complete_calls","elapsed_ms","model_elapsed_ms","prompt_tokens","completion_tokens","total_tokens","tool_search","tool_fetch","tool_image_search")
        result["usage"]={"usage_status":usage["usage_status"],**{k:usage[k] for k in keys if k in usage and (usage[k] is None or type(usage[k]) is int and usage[k]>=0)}}
    context=trusted_context(response.get("trusted_context"))
    if context:result["trusted_context"]=context
    return result

def start(storage,request_id,actor,question,source="web",telegram_owner_id=""):
    assert source in ("web","telegram") and (source=="web" or telegram_owner_id)
    stamp=storage.utcnow();record_owner=_record_owner(source,telegram_owner_id)
    with storage.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        previous=c.execute("SELECT * FROM ai_web_history WHERE owner=? AND request_id=?",(record_owner,request_id)).fetchone()
        if previous:
            if previous["question"]!=question or previous["source"]!=source or previous["telegram_owner_id"]!=telegram_owner_id:raise ValueError("请求标识已用于其他问题，请重新提交")
            if previous["status"]=="completed" or source=="telegram":
                # Telegram retries of the same incoming message are duplicate
                # updates, not explicit user retries, even after interruption.
                return int(previous["id"]),{"answer":previous["answer"],"prior_status":previous["status"],**json.loads(previous["response_meta"])}
            # Same logical Web retry updates its own turn. The actual send
            # reservation still uses the original request ID; no duplicate.
            c.execute("""UPDATE ai_web_history SET status='pending',actor_id=?,actor_revision=?,answer='',response_meta='{}',updated=?
                        WHERE owner=? AND id=?""",(actor["id"],actor["revision"],stamp,record_owner,previous["id"]))
            return int(previous["id"]),None
        cur=c.execute("""INSERT INTO ai_web_history(owner,request_id,actor_id,actor_revision,question,status,created,updated,source,telegram_owner_id)
                         VALUES(?,?,?,?,?,'pending',?,?,?,?)""",(record_owner,request_id,actor["id"],actor["revision"],question,stamp,stamp,source,telegram_owner_id))
        return int(cur.lastrowid),None

def finish(storage,turn_id,status,answer,response=None,source="web",telegram_owner_id=""):
    assert status in ("completed","failed","interrupted")
    with storage.conn() as c:
        return c.execute("""UPDATE ai_web_history SET status=?,answer=?,updated=?,response_meta=?
                     WHERE owner=? AND id=? AND status='pending'""",
                  (status,answer,storage.utcnow(),json.dumps(_meta(response or {}),ensure_ascii=False),_record_owner(source,telegram_owner_id),turn_id)).rowcount==1

def context(storage,actor,turn_id,max_turns=3,max_bytes=8192,source="web",telegram_owner_id=""):
    # A new provider/permission revision must not obtain old higher-privilege
    # context. Visible history still belongs to the same authenticated admin.
    rows=storage.rows("""SELECT question,answer FROM ai_web_history
                         WHERE owner=? AND actor_id=? AND actor_revision=? AND id<? AND status='completed' AND source=? AND telegram_owner_id=?
                         ORDER BY id DESC LIMIT ?""",(_record_owner(source,telegram_owner_id),actor["id"],actor["revision"],turn_id,source,telegram_owner_id,max_turns))
    result=[]
    for row in reversed(rows):
        result.extend(({"role":"user","content":row["question"]},{"role":"assistant","content":row["answer"]}))
    while len(result)>2 and len(json.dumps(result,ensure_ascii=False).encode())>max_bytes:result=result[2:]
    if len(json.dumps(result,ensure_ascii=False).encode())>max_bytes:
        # Keep whole previously visible answers in the DB. Do not send an
        # oversized historical pair to a model as hidden context.
        return []
    return result

def recent_questions(storage,actor,turn_id,source="web",telegram_owner_id="",limit=12):
    """Local scope resolution only: user text, not assistant answers or tool data."""
    rows=storage.rows("""SELECT question FROM ai_web_history
                         WHERE owner=? AND actor_id=? AND actor_revision=? AND id<? AND status='completed' AND source=? AND telegram_owner_id=?
                         ORDER BY id DESC LIMIT ?""",(_record_owner(source,telegram_owner_id),actor["id"],actor["revision"],turn_id,source,telegram_owner_id,max(1,min(12,int(limit)))))
    return tuple(row["question"] for row in reversed(rows))

def page(storage,before=None,limit=30,active_request_id=None,owner=""):
    limit=max(1,min(100,int(limit)))
    visible,params=_visible_where(owner)
    where=visible;args=list(params)
    if before is not None:
        where+=" AND id<?";args.append(int(before))
    with storage.read_snapshot() as c:
        rows=[dict(r) for r in c.execute("SELECT id,request_id,question,answer,status,source,response_meta FROM ai_web_history WHERE "+where+" ORDER BY id DESC LIMIT ?",(*args,limit+1))]
        state=_state(c,storage.WORKSPACE_ID,owner)
    more=len(rows)>limit;rows=rows[:limit]
    messages=[]
    for row in reversed(rows):
        status=row["status"]
        if status=="pending" and row["request_id"]!=active_request_id:status="interrupted"
        meta={"turn_id":row["id"],"request_id":row["request_id"],"status":status,"source":row["source"]}
        answer=row["answer"]
        if status=="pending":answer="正在处理…"
        elif status=="interrupted":answer="上次问答未完成，执行结果可能未确认，请核实后重新提问。"
        elif status=="failed" and not answer:answer="AI 问答未完成，请稍后重试。"
        try:usage=_meta(json.loads(row["response_meta"])).get("usage")
        except (ValueError,TypeError,AttributeError):usage=None
        messages.extend(({"role":"user","content":row["question"],**meta},{"role":"assistant","content":answer,**meta,**({"usage":usage} if usage is not None else {})}))
    return {"messages":messages,"next_before":rows[-1]["id"] if more and rows else None,"has_more":more,**state}

def clear(storage,source="web",telegram_owner_id=""):
    assert source in ("web","telegram")
    targets=[]
    if source=="web":targets.append(("web",""))
    if telegram_owner_id:targets.append(("telegram",telegram_owner_id))
    with storage.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        for kind,tg in targets:
            c.execute("DELETE FROM ai_web_history WHERE owner=? AND source=? AND telegram_owner_id=?",(_record_owner(kind,tg),kind,tg))
            c.execute("""INSERT INTO ai_history_clear_generation(owner,source,telegram_owner_id,revision) VALUES(?,?,?,1)
                         ON CONFLICT(owner,source,telegram_owner_id) DO UPDATE SET revision=revision+1""",(OWNER,kind,tg))
