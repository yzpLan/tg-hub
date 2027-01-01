"""Database-only archive. SQLite and bounded volatile intake are authoritative.
Existing TXT projections are legacy snapshots: never scan, write, move or delete
those files. Explicit export reads the database and returns a response.
"""
import hashlib,json,re,threading,time
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from . import db

from app.workspaces import locations
ROOT=locations(db.WORKSPACE_ID)[0]
LOCK=threading.Lock()
STAT_DEFAULT={"scanned":0,"count":0,"new":0,"existing":0,"skipped_keyword":0,"skipped_restricted":0,"latest_date":None,"limit_reached":False}

def zone():
    return ZoneInfo(db.settings().get("timezone","Asia/Shanghai"))

def day_for(stamp,tz=None):
    if isinstance(stamp,str):stamp=datetime.fromisoformat(stamp)
    if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(tz or zone()).date().isoformat()

def default_days():
    return int(db.settings().get("archive_default_retention",30))

def initialize(create_dirs=True):
    # The compatibility argument is retained, but archive storage is DB-only.
    cfg=db.settings()
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        cols={r["name"] for r in c.execute("PRAGMA table_info(sources)")}
        if "retention_days" not in cols:c.execute("ALTER TABLE sources ADD COLUMN retention_days INTEGER NOT NULL DEFAULT 30")
        if "archive_started_at" not in cols:c.execute("ALTER TABLE sources ADD COLUMN archive_started_at TEXT NOT NULL DEFAULT ''")
        if "last_error" not in cols:c.execute("ALTER TABLE sources ADD COLUMN last_error TEXT NOT NULL DEFAULT ''")
        if "last_checked_at" not in cols:c.execute("ALTER TABLE sources ADD COLUMN last_checked_at TEXT NOT NULL DEFAULT ''")
        if "last_ingested_at" not in cols:c.execute("ALTER TABLE sources ADD COLUMN last_ingested_at TEXT NOT NULL DEFAULT ''")
        if "last_ingest_method" not in cols:c.execute("ALTER TABLE sources ADD COLUMN last_ingest_method TEXT NOT NULL DEFAULT ''")
        if "last_ingest_lag_ms" not in cols:c.execute("ALTER TABLE sources ADD COLUMN last_ingest_lag_ms INTEGER")
        if "last_ingest_processing_ms" not in cols:c.execute("ALTER TABLE sources ADD COLUMN last_ingest_processing_ms INTEGER")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS archive_folders(chat TEXT PRIMARY KEY,folder TEXT NOT NULL UNIQUE);
        CREATE TABLE IF NOT EXISTS archive_records(scope TEXT NOT NULL CHECK(scope IN ('live','history')),batch TEXT NOT NULL DEFAULT '',chat TEXT NOT NULL,mid INTEGER NOT NULL,title TEXT NOT NULL,date TEXT NOT NULL,day TEXT NOT NULL,sender TEXT NOT NULL,body TEXT NOT NULL,kind TEXT NOT NULL,filename TEXT NOT NULL DEFAULT '',size INTEGER NOT NULL DEFAULT 0,reply_id INTEGER,PRIMARY KEY(scope,batch,chat,mid));
        CREATE INDEX IF NOT EXISTS archive_date ON archive_records(date);
        CREATE INDEX IF NOT EXISTS archive_source_day ON archive_records(scope,chat,day);
        DROP INDEX IF EXISTS archive_batch; -- covered by the primary key prefix
        CREATE TABLE IF NOT EXISTS archive_dirty(scope TEXT NOT NULL,batch TEXT NOT NULL,chat TEXT NOT NULL,day TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(scope,batch,chat,day));
        CREATE TABLE IF NOT EXISTS archive_file_stats(scope TEXT NOT NULL,batch TEXT NOT NULL,chat TEXT NOT NULL,day TEXT NOT NULL,count INTEGER NOT NULL,last_date TEXT NOT NULL,last_mid INTEGER NOT NULL,written_at TEXT NOT NULL,present INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(scope,batch,chat,day));
        CREATE INDEX IF NOT EXISTS archive_file_source ON archive_file_stats(scope,chat,present);
        CREATE TABLE IF NOT EXISTS archive_projection_signatures(scope TEXT NOT NULL,batch TEXT NOT NULL,chat TEXT NOT NULL,day TEXT NOT NULL,content_bytes INTEGER NOT NULL,content_digest TEXT NOT NULL,
            PRIMARY KEY(scope,batch,chat,day),FOREIGN KEY(scope,batch,chat,day) REFERENCES archive_file_stats(scope,batch,chat,day) ON DELETE CASCADE) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS archive_hidden(scope TEXT NOT NULL,batch TEXT NOT NULL,chat TEXT NOT NULL,mid INTEGER NOT NULL,PRIMARY KEY(scope,batch,chat,mid));
        CREATE TABLE IF NOT EXISTS archive_suppressed(chat TEXT NOT NULL,mid INTEGER NOT NULL,day TEXT NOT NULL,PRIMARY KEY(chat,mid));
        CREATE TABLE IF NOT EXISTS archive_tasks(id TEXT PRIMARY KEY,chat TEXT NOT NULL,title TEXT NOT NULL,keyword TEXT NOT NULL DEFAULT '',start TEXT NOT NULL,end TEXT NOT NULL,scan_limit INTEGER NOT NULL,status TEXT NOT NULL,result TEXT NOT NULL DEFAULT '{}',error TEXT NOT NULL DEFAULT '',created TEXT NOT NULL,updated TEXT NOT NULL);
        """)
        c.execute("BEGIN IMMEDIATE")
        c.execute("INSERT OR IGNORE INTO settings VALUES('archive_default_retention',?)",(json.dumps(30),))
        record_cols={r["name"] for r in c.execute("PRAGMA table_info(archive_records)")}
        for col in ("link","reply_sender","reply_text","reply_state","reply_retry_at"):
            if col not in record_cols:c.execute(f"ALTER TABLE archive_records ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        if "reply_attempts" not in record_cols:c.execute("ALTER TABLE archive_records ADD COLUMN reply_attempts INTEGER NOT NULL DEFAULT 0")
        c.execute("CREATE INDEX IF NOT EXISTS archive_reply_pending ON archive_records(reply_state,reply_retry_at,date) WHERE reply_state='pending'")
        # An old version had one table without a realtime/history discriminator.
        # Preserve those records as a dedicated legacy history task, never silently
        # enable a previously globally paused source or prune ambiguous data.
        if not c.execute("SELECT 1 FROM settings WHERE key='archive_schema_v2'").fetchone():
            if not cfg.get("archive_enabled",False):
                c.execute("UPDATE sources SET enabled=0")
            c.execute("UPDATE sources SET archive_started_at=CASE WHEN enabled=1 THEN ? ELSE '' END",(db.utcnow(),))
            tz=ZoneInfo(cfg.get("timezone","Asia/Shanghai"))
            for group in c.execute("SELECT chat,MAX(title) title,MIN(date) first,MAX(date) last,COUNT(*) n FROM messages GROUP BY chat").fetchall():
                chat=group["chat"];title=group["title"];jid="legacy-"+hashlib.sha256(chat.encode()).hexdigest()[:16]
                start=day_for(group["first"],tz);end=day_for(group["last"],tz)
                summary={**STAT_DEFAULT,"count":group["n"],"new":group["n"]}
                now=db.utcnow()
                c.execute("INSERT INTO archive_tasks(id,chat,title,keyword,start,end,scan_limit,status,result,error,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(jid,chat,title,"",start,end,group["n"],"complete",json.dumps(summary),"旧版记录未区分实时与历史，已保留为独立历史任务",now,now))
                rows=c.execute("SELECT * FROM messages WHERE chat=?",(chat,)).fetchall()
                for m in rows:
                    d=day_for(m["date"],tz)
                    c.execute("INSERT INTO archive_records(scope,batch,chat,mid,title,date,day,sender,body,kind,filename,size,reply_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",("history",jid,chat,m["mid"],m["title"],m["date"],d,m["sender"],m["body"],m["kind"],m["filename"],m["size"],m["reply_id"]))
            old=c.execute("SELECT count(*) FROM messages").fetchone()[0]
            copied=c.execute("SELECT count(*) FROM archive_records WHERE scope='history' AND batch LIKE 'legacy-%'").fetchone()[0]
            if old!=copied:raise RuntimeError("Legacy archive migration count mismatch")
            c.execute("DELETE FROM messages")
            c.execute("INSERT INTO settings VALUES('archive_schema_v2','true')")
        # Retire the derived TXT queue once. This never touches legacy files
        # or authoritative database rows, including previously hidden records.
        if not c.execute("SELECT 1 FROM settings WHERE key='archive_db_only_v1'").fetchone():
            c.execute("DELETE FROM archive_dirty")
            c.execute("INSERT INTO settings VALUES('archive_db_only_v1','true')")
        # Enrich older replies only from records still present in the same archive.
        if not c.execute("SELECT 1 FROM settings WHERE key='archive_context_v1'").fetchone():
            for m in c.execute("SELECT scope,batch,chat,mid,reply_id FROM archive_records WHERE reply_id IS NOT NULL AND reply_sender='' AND reply_text=''").fetchall():
                parent=local_reply(c,m["scope"],m["batch"],m["chat"],m["reply_id"])
                if parent:c.execute("UPDATE archive_records SET reply_sender=?,reply_text=? WHERE scope=? AND batch=? AND chat=? AND mid=?",(*parent,m["scope"],m["batch"],m["chat"],m["mid"]))
            c.execute("INSERT INTO settings VALUES('archive_context_v1','true')")
        c.execute("UPDATE archive_tasks SET status='interrupted',error='服务重启，同步已中断，可重新同步',updated=? WHERE status='running'",(db.utcnow(),))

def local_reply(c,scope,batch,chat,mid):
    row=c.execute("""SELECT sender,body,filename,kind FROM archive_records r WHERE scope=? AND batch=? AND chat=? AND mid=?
        AND NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=r.scope AND h.batch=r.batch AND h.chat=r.chat AND h.mid=r.mid)""",(scope,batch,str(chat),mid)).fetchone()
    if row:return (row["sender"],message_body(row))
    return None

def find_reply(scope,batch,chat,mid):
    with db.conn(visible=True) as c:return local_reply(c,scope,batch,chat,mid)

RECORD_FIELDS=("scope","batch","chat","mid","title","date","day","sender","body","kind","filename","size","reply_id","link","reply_sender","reply_text","reply_state","reply_attempts","reply_retry_at")
RECORD_COLUMNS=",".join(RECORD_FIELDS)
RECORD_KEY="scope=? AND batch=? AND chat=? AND mid=?"

def _durable_row(c,key):
    row=c.execute("SELECT "+RECORD_COLUMNS+" FROM archive_records WHERE "+RECORD_KEY,key).fetchone()
    return tuple(row) if row else None

def _buffer_item(c,key):
    item=db.pending_records.get(key)
    if item is not None:return item
    original=_durable_row(c,key)
    return {"original":original,"row":original,"receipt":None}

def _stage(key,item):
    # Updating a pending key does not consume another queue slot. For a new
    # key, drain first under pressure; a failed drain leaves old entries intact.
    if key not in db.pending_records and len(db.pending_records)+len(db.pending_events)>=db.BATCH_MAX-1:
        db.flush_pending()
    db.pending_records[key]=item
    db.flush_due()

def commit_buffer(c,records):
    """Commit accepted ordinary intake, edits, deletions and reply jobs together."""
    latest={}
    for key,item in records:
        scope,batch,chat,mid=key
        row,original=item["row"],item["original"]
        if row is None:
            if original is not None:
                c.execute("DELETE FROM archive_hidden WHERE "+RECORD_KEY,key)
                c.execute("DELETE FROM archive_records WHERE "+RECORD_KEY,key)
        elif original is None:
            c.execute("INSERT INTO archive_records("+RECORD_COLUMNS+") VALUES("+",".join(["?"]*19)+")",row)
        else:
            # Preserve unrelated indexed columns and never recreate a missing row.
            changes=[(name,v) for name,v,old in zip(RECORD_FIELDS[4:],row[4:],original[4:]) if v!=old]
            if changes:c.execute("UPDATE archive_records SET "+",".join(name+"=?" for name,_ in changes)+" WHERE "+RECORD_KEY,(*(v for _,v in changes),*key))
        receipt=item["receipt"]
        if receipt and (chat not in latest or receipt[0]>latest[chat][0]):
            latest[chat]=(receipt[0],"event",receipt[1],receipt[2],chat)
    c.executemany("UPDATE sources SET last_ingested_at=?,last_ingest_method=?,last_ingest_lag_ms=?,last_ingest_processing_ms=? WHERE chat=?",latest.values())

def stage_live(values,stamp,require_enabled,generation,started_at,method):
    """Validate receipt; ordinary mutations update the same overlay, not SQLite."""
    scope,batch,chat,mid,title,_,day=values[:7]
    key=values[:4]
    with db.BUFFER_LOCK:
        with db.conn() as c:
            if require_enabled:
                row=c.execute("SELECT enabled,archive_started_at FROM sources WHERE chat=?",(chat,)).fetchone()
                if not row or not row["enabled"] or (generation is not None and row["archive_started_at"]!=generation):return None
                if row["archive_started_at"]:
                    activated=datetime.fromisoformat(row["archive_started_at"])
                    if method=="event":activated=activated.replace(microsecond=0)
                    if stamp<activated:return None
            if c.execute("SELECT 1 FROM archive_suppressed WHERE chat=? AND mid=?",(chat,mid)).fetchone():return False
            if c.execute("SELECT 1 FROM archive_hidden WHERE "+RECORD_KEY,key).fetchone():return False
            item=_buffer_item(c,key)
        old=item["row"]
        if old is None and (method=="edit" or key in db.pending_records):return False
        if old is not None:
            link=values[13] or old[13]
            sender,body,state=values[14:17]
            if values[12]==old[12] and not (sender or body):
                sender,body=old[14:16]
                state="resolved" if sender or body else old[16] or state
            attempts,retry=old[17:19] if values[12]==old[12] else (0,"")
            updated=(*values[:13],link,sender,body,state,attempts,retry)
            if updated==old:return False
            replacement={**item,"row":updated}
            _stage(key,replacement)
            return False
        received=datetime.now(timezone.utc)
        lag=max(0,int((received-stamp).total_seconds()*1000))
        processing=max(0,round((time.monotonic()-started_at)*1000)) if started_at is not None else None
        _stage(key,{"original":None,"row":(*values,0,""),"receipt":(received.isoformat(),lag,processing)})
        return True

def put(scope,batch,chat,title,mid,stamp,sender,body,kind,filename="",size=0,reply_id=None,require_enabled=False,generation=None,ingest_method="",link="",reply_sender="",reply_text="",reply_state="",started_at=None,*,replayable=False):
    chat=str(chat)
    if scope=="live":batch=""
    if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
    stamp=stamp.astimezone(timezone.utc)
    day=day_for(stamp)
    if reply_sender or reply_text:reply_state="resolved"
    values=(scope,batch,chat,mid,title,stamp.isoformat(),day,sender,body,kind,filename,size,reply_id,link,reply_sender,reply_text,reply_state)
    if db.buffer_active and replayable and scope=="live" and ingest_method in ("event","edit"):
        return stage_live(values,stamp,require_enabled,generation,started_at,ingest_method)
    # Explicit/manual paths remain immediate, and missed-message backfill is
    # never performed automatically.
    with db.conn(replayable=replayable and scope=="live" and ingest_method=="event",barrier=True) as c:
        c.execute("BEGIN IMMEDIATE")
        if require_enabled:
            row=c.execute("SELECT enabled,archive_started_at FROM sources WHERE chat=?",(chat,)).fetchone()
            if not row or not row["enabled"] or (generation is not None and row["archive_started_at"]!=generation):return None
            if row["archive_started_at"]:
                activated=datetime.fromisoformat(row["archive_started_at"])
                if ingest_method=="event":activated=activated.replace(microsecond=0)
                if stamp<activated:return None
        if scope=="live" and c.execute("SELECT 1 FROM archive_suppressed WHERE chat=? AND mid=?",(chat,mid)).fetchone():return False
        existing=c.execute("SELECT day,title,date,sender,body,kind,filename,size,reply_id,link,reply_sender,reply_text,reply_state FROM archive_records WHERE scope=? AND batch=? AND chat=? AND mid=?",values[:4]).fetchone()
        if existing:
            hidden=c.execute("SELECT 1 FROM archive_hidden WHERE scope=? AND batch=? AND chat=? AND mid=?",values[:4]).fetchone()
            if hidden and scope=="live":return False
            if hidden:
                c.execute("DELETE FROM archive_hidden WHERE scope=? AND batch=? AND chat=? AND mid=?",values[:4])
            link=link or existing["link"]
            if reply_id==existing["reply_id"] and not (reply_sender or reply_text):
                reply_sender,reply_text=existing["reply_sender"],existing["reply_text"]
                reply_state="resolved" if reply_sender or reply_text else existing["reply_state"] or reply_state
            values=(*values[:13],link,reply_sender,reply_text,reply_state)
            # SQLite updates an index when any of its indexed columns appears
            # in SET, even when that value did not change. Edits ordinarily
            # touch the body only, not the date/day indexes.
            fields=("title","date","day","sender","body","kind","filename","size","reply_id","link","reply_sender","reply_text","reply_state")
            changes=[(field,value) for field,value in zip(fields,values[4:]) if existing[field]!=value]
            if changes:
                c.execute("UPDATE archive_records SET "+",".join(name+"=?" for name,_ in changes)+" WHERE scope=? AND batch=? AND chat=? AND mid=?",(*(value for _,value in changes),*values[:4]))
                if reply_id!=existing["reply_id"]:c.execute("UPDATE archive_records SET reply_attempts=0,reply_retry_at='' WHERE scope=? AND batch=? AND chat=? AND mid=?",values[:4])
            return bool(hidden)
        c.execute("INSERT INTO archive_records(scope,batch,chat,mid,title,date,day,sender,body,kind,filename,size,reply_id,link,reply_sender,reply_text,reply_state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",values)
        if scope=="live" and ingest_method=="event":
            received=datetime.now(timezone.utc)
            lag=max(0,int((received-stamp).total_seconds()*1000))
            processing=max(0,round((time.monotonic()-started_at)*1000)) if started_at is not None else None
            c.execute("UPDATE sources SET last_ingested_at=?,last_ingest_method=?,last_ingest_lag_ms=?,last_ingest_processing_ms=? WHERE chat=?",(received.isoformat(),ingest_method,lag,processing,chat))
        return True

def pending_replies(limit=12):
    return db.rows("""SELECT r.chat,r.mid,r.reply_id,r.reply_attempts,s.archive_started_at FROM archive_records r
      JOIN sources s ON s.chat=r.chat AND s.enabled=1
      WHERE r.scope='live' AND r.batch='' AND r.reply_state='pending' AND r.reply_retry_at<=?
      AND NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=r.scope AND h.batch=r.batch AND h.chat=r.chat AND h.mid=r.mid)
      ORDER BY r.reply_retry_at,r.date LIMIT ?""",(db.utcnow(),limit),visible=True)

def finish_reply(job,state,sender="",body="",delay=0):
    """Only enrich the still-existing exact record; never create or resurrect it."""
    # In a running worker, enrich the visible row in the ordinary queue.
    # Recheck the exact target and source generation after the network await.
    if db.buffer_active:
        key=("live","",str(job["chat"]),job["mid"])
        with db.BUFFER_LOCK:
            with db.conn() as c:
                source=c.execute("SELECT enabled,archive_started_at FROM sources WHERE chat=?",(key[2],)).fetchone()
                if not source or not source["enabled"] or ("archive_started_at" in job and source["archive_started_at"]!=job["archive_started_at"]):return False
                if c.execute("SELECT 1 FROM archive_hidden WHERE "+RECORD_KEY,key).fetchone():return False
                item=_buffer_item(c,key)
            old=item["row"]
            if old is None or old[12]!=job["reply_id"] or old[16]!="pending" or old[17]!=job["reply_attempts"]:return False
            if delay:
                retry=(datetime.now(timezone.utc)+timedelta(seconds=delay)).isoformat()
                updated=(*old[:17],old[17]+1,retry)
            else:
                updated=(*old[:14],sender,body,state,old[17],"")
            _stage(key,{**item,"row":updated})
            return True
    # A rolled-back background enrichment leaves its durable pending job
    # eligible for replay. It cannot revive deleted or hidden records.
    with db.conn(replayable=True) as c:
        c.execute("BEGIN IMMEDIATE")
        key=(str(job["chat"]),job["mid"],job["reply_id"])
        where="""scope='live' AND batch='' AND chat=? AND mid=? AND reply_id=? AND reply_state='pending'
          AND NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=archive_records.scope AND h.batch=archive_records.batch AND h.chat=archive_records.chat AND h.mid=archive_records.mid)"""
        row=c.execute("SELECT day FROM archive_records WHERE "+where,key).fetchone()
        if not row:return False
        if delay:
            retry=(datetime.now(timezone.utc)+timedelta(seconds=delay)).isoformat()
            c.execute("UPDATE archive_records SET reply_attempts=reply_attempts+1,reply_retry_at=? WHERE "+where,(retry,*key))
        else:
            c.execute("UPDATE archive_records SET reply_state=?,reply_sender=?,reply_text=?,reply_retry_at='' WHERE "+where,(state,sender,body,*key))
        return True

def has_live(chat,mid):
    return bool(db.rows("SELECT 1 FROM archive_records WHERE scope='live' AND chat=? AND mid=?",(str(chat),mid)))

def delete_where(c,where,args):
    c.execute("DELETE FROM archive_hidden WHERE EXISTS(SELECT 1 FROM archive_records r WHERE ("+where+") AND r.scope=archive_hidden.scope AND r.batch=archive_hidden.batch AND r.chat=archive_hidden.chat AND r.mid=archive_hidden.mid)",args)
    n=c.execute("DELETE FROM archive_records WHERE "+where,args).rowcount
    return n

def purge_live(c,where,args):
    # A manually removed message must not return via the catch-up worker.
    c.execute("INSERT OR IGNORE INTO archive_suppressed SELECT chat,mid,day FROM archive_records WHERE "+where,args)
    return delete_where(c,where,args)

def clear_live(chat,start="",end=""):
    where="scope='live' AND chat=?"
    args=[chat]
    if start:where+=" AND day>=?";args.append(start)
    if end:where+=" AND day<=?";args.append(end)
    with db.conn(barrier=True) as c:
        c.execute("BEGIN IMMEDIATE")
        return purge_live(c,where,args)

def clear_all_messages():
    """Reset this workspace's local archive; future messages still collect."""
    with db.conn(barrier=True) as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM archive_tasks WHERE status='running' LIMIT 1").fetchone():
            raise ValueError("历史同步正在运行，请等待完成后再清空")
        live=purge_live(c,"scope='live'",())
        history=delete_where(c,"scope='history'",())
        tasks=c.execute("DELETE FROM archive_tasks").rowcount
        # Old in-flight callbacks must not repopulate a cleared archive.
        c.execute("UPDATE sources SET archive_started_at=? WHERE enabled=1",(db.utcnow(),))
        return {"live":live,"history":history,"tasks":tasks,"messages":live+history}

def delete_live_message(chat,mid,*,replayable=False):
    # Telegram sends deletions for unrelated chats too. Check source and
    # actual visible key before any barrier, so a no-op never drains the queue.
    chat=str(chat);key=("live","",chat,mid)
    with db.BUFFER_LOCK:
        with db.conn() as c:
            src=c.execute("SELECT enabled FROM sources WHERE chat=?",(chat,)).fetchone()
            if not src or not src["enabled"]:return 0
            item=_buffer_item(c,key)
        old=item["row"]
        if old is None:return 0
        if db.buffer_active and replayable:
            # A tombstone shadows a durable row until the same ordinary batch.
            # New-then-deleted rows need not be written at all.
            _stage(key,{**item,"row":None})
            return 1
        with db.conn(barrier=True) as c:
            return delete_where(c,"scope='live' AND chat=? AND mid=?",(chat,mid))


def retention_day(now=None):
    tz=zone()
    return (datetime.now(tz) if now is None else now.astimezone(tz)).date()


def clean_retention(*,today=None):
    today=today or retention_day()
    # Read the combined durable + buffered records under the same lock. In
    # the normal no-expired-record case, a daily check must not flush the
    # ordinary queue or mutate any tables.
    with db.BUFFER_LOCK:
        with db.conn(visible=True) as c:
            expired=[]
            for row in c.execute("SELECT chat,retention_days FROM sources WHERE retention_days>0").fetchall():
                cutoff=(today-timedelta(days=row["retention_days"]-1)).isoformat()
                args=(row["chat"],cutoff)
                if c.execute("SELECT 1 FROM archive_records WHERE scope='live' AND chat=? AND day<? LIMIT 1",args).fetchone():
                    expired.append(args)
        if not expired:return 0
        with db.conn(barrier=True) as c:
            c.execute("BEGIN IMMEDIATE")
            count=sum(delete_where(c,"scope='live' AND chat=? AND day<?",args) for args in expired)
        if count:db.log("archive",f"实时归档过期清理：{count} 条")
        return count

def remove_source(chat,erase=False):
    with db.conn(barrier=True) as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM sources WHERE chat=?",(chat,)).fetchone():return None
        if erase and c.execute("SELECT 1 FROM archive_tasks WHERE chat=? AND status='running'",(chat,)).fetchone():return "busy"
        c.execute("DELETE FROM sources WHERE chat=?",(chat,))
        n=0
        if erase:
            n=purge_live(c,"scope='live' AND chat=?",(chat,))
            n+=delete_where(c,"scope='history' AND chat=?",(chat,))
            c.execute("DELETE FROM archive_tasks WHERE chat=?",(chat,))
        return n

def source_rows():
    # Query authoritative rows with the same realtime overlay as the message
    # search. Legacy file index is never consulted.
    with db.BUFFER_LOCK:
        rows=db.rows("""WITH visible AS (
            SELECT chat,COUNT(*) n,MAX(date) last_capture FROM archive_records r
            WHERE scope='live' AND NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=r.scope AND h.batch=r.batch AND h.chat=r.chat AND h.mid=r.mid)
            GROUP BY chat)
            SELECT s.*,COALESCE(v.n,0) live_count,v.last_capture
            FROM sources s LEFT JOIN visible v ON s.chat=v.chat ORDER BY s.title""")
        latest={};pending={}
        for key,item in db.pending_records.items():
            pending[key[2]]=pending.get(key[2],0)+1
            receipt=item["receipt"]
            if receipt and (key[2] not in latest or receipt[0]>latest[key[2]][0]):latest[key[2]]=receipt
        for row in rows:
            row["pending_messages"]=pending.get(row["chat"],0)
            if row["chat"] in latest:
                received,lag,processing=latest[row["chat"]]
                row.update(last_ingested_at=received,last_ingest_method="event",last_ingest_lag_ms=lag,last_ingest_processing_ms=processing)
        return rows

def available_sources():
    return db.rows("""SELECT chat,COALESCE(MAX(current_title),MAX(title)) AS title FROM (
       SELECT chat,title,title AS current_title FROM sources
       UNION ALL SELECT chat,title,NULL AS current_title FROM archive_records
       UNION ALL SELECT chat,title,NULL AS current_title FROM archive_tasks
    ) GROUP BY chat ORDER BY title""")

def create_task(chat,title,keyword,start,end,limit):
    import secrets
    jid=secrets.token_hex(8);now=db.utcnow()
    db.write("INSERT INTO archive_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(jid,chat,title,keyword,start,end,limit,"running",json.dumps(STAT_DEFAULT),"",now,now))
    return task(jid)

def create_task_once(chat,title,keyword,start,end,limit):
    import secrets
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT id FROM archive_tasks WHERE chat=? AND keyword=? AND start=? AND end=? AND scan_limit=? ORDER BY created DESC LIMIT 1",(chat,keyword,start,end,limit)).fetchone()
        if row:jid=row["id"];created=False
        else:
            jid=secrets.token_hex(8);now=db.utcnow()
            c.execute("INSERT INTO archive_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",(jid,chat,title,keyword,start,end,limit,"running",json.dumps(STAT_DEFAULT),"",now,now))
            created=True
    return task(jid),created

def task(jid):
    rows=db.rows("SELECT * FROM archive_tasks WHERE id=?",(jid,))
    if not rows:return None
    row=rows[0];row.update(json.loads(row.pop("result")));return row

def tasks():
    out=db.rows("SELECT * FROM archive_tasks ORDER BY created DESC,id DESC LIMIT 500")
    for row in out:row.update(json.loads(row.pop("result")))
    return out

def retry_task(jid):
    n=db.write("UPDATE archive_tasks SET status='running',result=?,error='',updated=? WHERE id=? AND status!='running'",(json.dumps(STAT_DEFAULT),db.utcnow(),jid))
    return task(jid) if n else None

def update_task(jid,result,status=None,error=""):
    if status:
        db.write("UPDATE archive_tasks SET result=?,status=?,error=?,updated=? WHERE id=?",(json.dumps(result),status,error[:300],db.utcnow(),jid))
    else:
        db.write("UPDATE archive_tasks SET result=?,updated=? WHERE id=? AND status='running'",(json.dumps(result),db.utcnow(),jid))

def delete_task(jid):
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT status FROM archive_tasks WHERE id=?",(jid,)).fetchone()
        if not row:return None
        if row["status"]=="running":return "busy"
        n=delete_where(c,"scope='history' AND batch=?",(jid,))
        c.execute("DELETE FROM archive_tasks WHERE id=?",(jid,))
        return n

def pending(batch=None):
    """Number of distinct ordinary message changes awaiting DB commit."""
    with db.BUFFER_LOCK:
        return sum(1 for key in db.pending_records if batch is None or key[1]==batch)

def flush(*,durable=True):
    """Commit only accepted local message/log changes, never project files."""
    with db.BUFFER_LOCK:
        messages=len(db.pending_records)
        db.flush_pending(durable=durable)
        return messages

def message_link(chat,mid,username=""):
    if str(chat).startswith("-100") and str(chat)[4:].isdigit():
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}",username or ""):return f"https://t.me/{username}/{mid}"
        return f"https://t.me/c/{str(chat)[4:]}/{mid}"
    return ""

def record_link(m):
    link=m.get("link","")
    if re.fullmatch(r"https://t\.me/(?:c/[0-9]+|[A-Za-z][A-Za-z0-9_]{3,31})/[0-9]+",link):return link
    return message_link(m["chat"],m["mid"])

def message_body(m):
    parts=[m["body"]] if m["body"] else []
    if m["filename"]:parts.append(m["filename"])
    return "\n".join(parts) or f"[{m['kind']}]"

def reply_line(m):
    if not m.get("reply_id"):return ""
    context=(m.get("reply_sender","")+"："+m.get("reply_text","")) if m.get("reply_sender") else m.get("reply_text","")
    return f"↳ 回复 #{m['reply_id']} "+(context or ("正在补齐原消息" if m.get("reply_state")=="pending" else "原消息未归档或不可访问"))

def display_text(m):
    body=message_body(m)
    link=record_link(m)
    if m["filename"]:body+=" 【"+(link or "消息 ID："+str(m["mid"]))+"】"
    reply=reply_line(m)
    return body+("\n    "+reply if reply else "")

def log_text(m,tz,include_date=True):
    stamp=datetime.fromisoformat(m["date"])
    if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=timezone.utc)
    day=stamp.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S" if include_date else "%H:%M:%S")
    link=record_link(m)
    header=(link or "消息 ID："+str(m["mid"]))+"\n" if not m["filename"] else ""
    return f"{header}{day}｜{m['sender']}：{display_text(m)}\n\n"
