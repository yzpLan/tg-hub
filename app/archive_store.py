"""Durable, independently managed live and manual-history archives.

SQLite plus the bounded volatile intake queue form the searchable index.
A transactionally maintained dirty queue projects each source/day to TXT.
A crash during projection leaves a pending job; retry atomically reconstructs
a damaged file rather than appending duplicates. Use the management UI to remove local data.
"""
import hashlib,json,os,re,tempfile,threading,time
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from . import db

from app.workspaces import locations, writes_allowed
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

def folder(c,chat,title):
    row=c.execute("SELECT folder FROM archive_folders WHERE chat=?",(str(chat),)).fetchone()
    if row:return row["folder"]
    slug=re.sub(r'[\x00-\x1f<>:"/\\|?*]',"_",str(title or "会话")).strip(". ")
    slug=(slug[:60] or "会话")+" ["+re.sub(r'[^0-9A-Za-z_-]',"_",str(chat))+"]"
    c.execute("INSERT OR IGNORE INTO archive_folders VALUES(?,?)",(str(chat),slug))
    return c.execute("SELECT folder FROM archive_folders WHERE chat=?",(str(chat),)).fetchone()["folder"]

def dirty(c,scope,batch,chat,day):
    # Concurrent mutation while a file snapshot is being written must
    # change its revision. Otherwise a pending key already represents all
    # unprojected records; avoid dirtying the same SQLite page again.
    if LOCK.locked():
        c.execute("INSERT INTO archive_dirty(scope,batch,chat,day,revision) VALUES(?,?,?,?,1) ON CONFLICT(scope,batch,chat,day) DO UPDATE SET revision=revision+1",(scope,batch,str(chat),day))
    else:
        c.execute("INSERT OR IGNORE INTO archive_dirty(scope,batch,chat,day,revision) VALUES(?,?,?,?,1)",(scope,batch,str(chat),day))

def initialize(create_dirs=True):
    if create_dirs:
        ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
        for item in ("live","history"):(ROOT/item).mkdir(mode=0o700,exist_ok=True)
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
                folder(c,chat,title)
                rows=c.execute("SELECT * FROM messages WHERE chat=?",(chat,)).fetchall()
                for m in rows:
                    d=day_for(m["date"],tz)
                    c.execute("INSERT INTO archive_records(scope,batch,chat,mid,title,date,day,sender,body,kind,filename,size,reply_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",("history",jid,chat,m["mid"],m["title"],m["date"],d,m["sender"],m["body"],m["kind"],m["filename"],m["size"],m["reply_id"]))
                    dirty(c,"history",jid,chat,d)
            old=c.execute("SELECT count(*) FROM messages").fetchone()[0]
            copied=c.execute("SELECT count(*) FROM archive_records WHERE scope='history' AND batch LIKE 'legacy-%'").fetchone()[0]
            if old!=copied:raise RuntimeError("Legacy archive migration count mismatch")
            c.execute("DELETE FROM messages")
            c.execute("INSERT INTO settings VALUES('archive_schema_v2','true')")
        # One-time index migration: count existing clean projections without
        # recreating externally deleted files or touching their contents.
        if not c.execute("SELECT 1 FROM settings WHERE key='archive_file_stats_v1'").fetchone():
            groups=c.execute("""SELECT r.scope,r.batch,r.chat,r.day,count(*) n,max(r.date) last_date,max(r.mid) last_mid,f.folder
                FROM archive_records r JOIN archive_folders f ON f.chat=r.chat
                WHERE NOT EXISTS(SELECT 1 FROM archive_dirty d WHERE d.scope=r.scope AND d.batch=r.batch AND d.chat=r.chat AND d.day=r.day)
                GROUP BY r.scope,r.batch,r.chat,r.day""").fetchall()
            for item in groups:
                r=dict(item);path=file_path(r,r["folder"])
                try:
                    present=int(path.is_file());written=datetime.fromtimestamp(path.stat().st_mtime,timezone.utc).isoformat() if present else ""
                except FileNotFoundError:present=0;written=""
                c.execute("INSERT OR IGNORE INTO archive_file_stats(scope,batch,chat,day,count,last_date,last_mid,written_at,present) VALUES(?,?,?,?,?,?,?,?,?)",(r["scope"],r["batch"],r["chat"],r["day"],r["n"],r["last_date"],r["last_mid"],written,present))
                if not present:hide_projection(c,r,r["last_mid"])
            c.execute("INSERT INTO settings VALUES('archive_file_stats_v1','true')")
        # Enrich older replies only from records still present in the same archive.
        if not c.execute("SELECT 1 FROM settings WHERE key='archive_context_v1'").fetchone():
            for m in c.execute("SELECT scope,batch,chat,mid,reply_id FROM archive_records WHERE reply_id IS NOT NULL AND reply_sender='' AND reply_text=''").fetchall():
                parent=local_reply(c,m["scope"],m["batch"],m["chat"],m["reply_id"])
                if parent:c.execute("UPDATE archive_records SET reply_sender=?,reply_text=? WHERE scope=? AND batch=? AND chat=? AND mid=?",(*parent,m["scope"],m["batch"],m["chat"],m["mid"]))
            for r in c.execute("SELECT scope,batch,chat,day FROM archive_file_stats WHERE present=1").fetchall():
                dirty(c,r["scope"],r["batch"],r["chat"],r["day"])
            c.execute("INSERT INTO settings VALUES('archive_context_v1','true')")
        c.execute("UPDATE archive_tasks SET status='interrupted',error='服务重启，同步已中断，可重新同步',updated=? WHERE status='running'",(db.utcnow(),))
        verify_projection_signatures(c)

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
    return {"original":original,"row":original,"receipt":None,"dirty":set()}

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
            folder(c,chat,row[4])
            c.execute("INSERT INTO archive_records("+RECORD_COLUMNS+") VALUES("+",".join(["?"]*19)+")",row)
        else:
            # Preserve unrelated indexed columns and never recreate a missing row.
            changes=[(name,v) for name,v,old in zip(RECORD_FIELDS[4:],row[4:],original[4:]) if v!=old]
            if changes:c.execute("UPDATE archive_records SET "+",".join(name+"=?" for name,_ in changes)+" WHERE "+RECORD_KEY,(*(v for _,v in changes),*key))
        for day in item["dirty"]:dirty(c,scope,batch,chat,day)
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
            replacement={**item,"row":updated,"dirty":item["dirty"]|{old[6],day}}
            _stage(key,replacement)
            return False
        received=datetime.now(timezone.utc)
        lag=max(0,int((received-stamp).total_seconds()*1000))
        processing=max(0,round((time.monotonic()-started_at)*1000)) if started_at is not None else None
        _stage(key,{"original":None,"row":(*values,0,""),"receipt":(received.isoformat(),lag,processing),"dirty":{day}})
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
        folder(c,chat,title)
        existing=c.execute("SELECT day,title,date,sender,body,kind,filename,size,reply_id,link,reply_sender,reply_text,reply_state FROM archive_records WHERE scope=? AND batch=? AND chat=? AND mid=?",values[:4]).fetchone()
        if existing:
            hidden=c.execute("SELECT 1 FROM archive_hidden WHERE scope=? AND batch=? AND chat=? AND mid=?",values[:4]).fetchone()
            if hidden and scope=="live":return False
            if hidden:
                c.execute("DELETE FROM archive_hidden WHERE scope=? AND batch=? AND chat=? AND mid=?",values[:4])
                dirty(c,scope,batch,chat,day)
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
                dirty(c,scope,batch,chat,existing["day"])
                if existing["day"]!=day:dirty(c,scope,batch,chat,day)
            return bool(hidden)
        c.execute("INSERT INTO archive_records(scope,batch,chat,mid,title,date,day,sender,body,kind,filename,size,reply_id,link,reply_sender,reply_text,reply_state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",values)
        if scope=="live" and ingest_method=="event":
            received=datetime.now(timezone.utc)
            lag=max(0,int((received-stamp).total_seconds()*1000))
            processing=max(0,round((time.monotonic()-started_at)*1000)) if started_at is not None else None
            c.execute("UPDATE sources SET last_ingested_at=?,last_ingest_method=?,last_ingest_lag_ms=?,last_ingest_processing_ms=? WHERE chat=?",(received.isoformat(),ingest_method,lag,processing,chat))
        dirty(c,scope,batch,chat,day)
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
                days=item["dirty"]
            else:
                updated=(*old[:14],sender,body,state,old[17],"")
                days=item["dirty"]|{old[6]}
            _stage(key,{**item,"row":updated,"dirty":days})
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
            dirty(c,"live","",job["chat"],row["day"])
        return True

def has_live(chat,mid):
    return bool(db.rows("SELECT 1 FROM archive_records WHERE scope='live' AND chat=? AND mid=?",(str(chat),mid)))

def delete_where(c,where,args):
    groups=c.execute("SELECT DISTINCT scope,batch,chat,day FROM archive_records WHERE "+where,args).fetchall()
    c.execute("DELETE FROM archive_hidden WHERE EXISTS(SELECT 1 FROM archive_records r WHERE ("+where+") AND r.scope=archive_hidden.scope AND r.batch=archive_hidden.batch AND r.chat=archive_hidden.chat AND r.mid=archive_hidden.mid)",args)
    n=c.execute("DELETE FROM archive_records WHERE "+where,args).rowcount
    for g in groups:dirty(c,g["scope"],g["batch"],g["chat"],g["day"])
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
            days=item["dirty"]|({old[6]} if item["original"] is not None else set())
            _stage(key,{**item,"row":None,"dirty":days if item["original"] is not None else set()})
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
    # ordinary queue, create dirty work or mutate any tables.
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
    # Clean days use the small file index. Dirty days read authoritative
    # records immediately; delaying TXT projection never delays the UI count.
    # File counts still describe actual projected files, not pending files.
    with db.BUFFER_LOCK:
        rows=db.rows("""WITH visible_days AS (
          SELECT f.chat,f.count n,f.last_date last_capture FROM archive_file_stats f
          WHERE f.scope='live' AND f.present=1 AND NOT EXISTS (
            SELECT 1 FROM archive_dirty d WHERE d.scope=f.scope AND d.batch=f.batch AND d.chat=f.chat AND d.day=f.day)
          UNION ALL
          SELECT r.chat,COUNT(*) n,MAX(r.date) last_capture FROM archive_dirty d
          JOIN archive_records r ON r.scope=d.scope AND r.batch=d.batch AND r.chat=d.chat AND r.day=d.day
          WHERE d.scope='live' AND NOT EXISTS(
            SELECT 1 FROM archive_hidden h WHERE h.scope=r.scope AND h.batch=r.batch AND h.chat=r.chat AND h.mid=r.mid)
          GROUP BY d.scope,d.batch,d.chat,d.day
        ), visible AS (SELECT chat,SUM(n) n,MAX(last_capture) last_capture FROM visible_days GROUP BY chat)
        SELECT s.*,COALESCE(v.n,0) live_count,v.last_capture,COALESCE(f.files,0) live_files,COALESCE(f.missing,0) missing_live_files
        FROM sources s LEFT JOIN (
          SELECT chat,SUM(CASE WHEN present=1 THEN 1 ELSE 0 END) files,SUM(CASE WHEN present=0 THEN 1 ELSE 0 END) missing
          FROM archive_file_stats WHERE scope='live' GROUP BY chat
        ) f ON s.chat=f.chat LEFT JOIN visible v ON s.chat=v.chat ORDER BY s.title""")
        latest={}
        for key,item in db.pending_records.items():
            receipt=item["receipt"]
            if receipt and (key[2] not in latest or receipt[0]>latest[key[2]][0]):latest[key[2]]=receipt
        for row in rows:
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
    where=" WHERE batch=?" if batch is not None else ""
    return db.rows("SELECT count(*) n FROM archive_dirty"+where,(batch,) if batch is not None else ())[0]["n"]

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

def file_path(row,folder_name):
    # Folder names are generated from source metadata and stable IDs, while task
    # IDs / dates are internal values; still validate the final resolved path.
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",row["day"]):raise ValueError("invalid archive day")
    base=ROOT.resolve()
    if row["scope"]=="live":path=base/"live"/folder_name/(row["day"]+".txt")
    elif row["scope"]=="history" and re.fullmatch(r"[A-Za-z0-9_-]{1,100}",row["batch"]):
        path=base/"history"/folder_name/row["batch"]/(row["day"]+".txt")
    else:raise ValueError("invalid archive scope")
    resolved=path.resolve()
    if not resolved.is_relative_to(base) or resolved!=path:raise ValueError("unsafe archive path")
    return path

def hide_projection(c,row,last_mid):
    # Manual removal affects queries and future projections, not the durable
    # source data. Hidden records remain until normal retention/explicit cleanup.
    c.execute("""INSERT OR IGNORE INTO archive_hidden SELECT scope,batch,chat,mid FROM archive_records
        WHERE scope=? AND batch=? AND chat=? AND day=? AND mid<=?""",(row["scope"],row["batch"],row["chat"],row["day"],last_mid))
    c.execute("UPDATE archive_file_stats SET present=0 WHERE scope=? AND batch=? AND chat=? AND day=?",(row["scope"],row["batch"],row["chat"],row["day"]))

PROJECTION_COMPARE_LIMIT=8*1024*1024
PROJECTION_CLONE_MIN=64*1024
# Process-local identity cache: after restart the first changed file is rebuilt.
# This also prevents a partial append retry from using an incomplete prefix.
_APPEND_STATES={}
# Recently changed automatic files are settled only on explicit archive-now
# or graceful exit. Ordinary running uses OS writeback, not global sync.
_WRITEBACK_PATHS={}

def _file_identity(st):
    return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)

def _snapshot_signature(messages,tz):
    digest=hashlib.sha256();size=0
    for m in messages:
        chunk=log_text(m,tz,False).encode("utf-8")
        digest.update(chunk);size+=len(chunk)
    return size,digest.hexdigest()

def _file_signature(path):
    import stat
    flags=os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
    with os.fdopen(os.open(path,flags),"rb") as fp:
        before=os.fstat(fp.fileno())
        if not stat.S_ISREG(before.st_mode):raise OSError("archive path is not a regular file")
        digest=hashlib.sha256()
        while True:
            chunk=fp.read(1024*1024)
            if not chunk:break
            digest.update(chunk)
        after=os.fstat(fp.fileno())
        if _file_identity(after)!=_file_identity(before) or _file_identity(path.stat(follow_symlinks=False))!=_file_identity(before):
            raise OSError("archive changed during verification")
        return before.st_size,digest.hexdigest()

def verify_projection_signatures(c):
    """Requeue tracked, existing live files that differ from committed bytes.

    Missing files remain governed by the manual-delete/hide policy. Only
    surviving local records are used on retry, never Telegram history.
    """
    rows=c.execute("""SELECT f.*,a.folder,s.content_bytes,s.content_digest FROM archive_file_stats f
        JOIN archive_projection_signatures s ON s.scope=f.scope AND s.batch=f.batch AND s.chat=f.chat AND s.day=f.day
        JOIN archive_folders a ON a.chat=f.chat
        WHERE f.scope='live' AND f.present=1 AND s.content_digest<>''
        AND NOT EXISTS(SELECT 1 FROM archive_dirty d WHERE d.scope=f.scope AND d.batch=f.batch AND d.chat=f.chat AND d.day=f.day)""").fetchall()
    for row in rows:
        try:
            path=file_path(row,row["folder"])
            if not path.is_file():continue
            if path.stat().st_size==row["content_bytes"] and _file_signature(path)==(row["content_bytes"],row["content_digest"]):continue
        except FileNotFoundError:
            continue
        except (OSError,ValueError):
            # Retry via the normal safe path; errors are reported by projection.
            pass
        dirty(c,row["scope"],row["batch"],row["chat"],row["day"])

def _note_writeback(path,durable):
    if durable:
        _WRITEBACK_PATHS.pop(path,None)
        return
    _WRITEBACK_PATHS[path]=_file_identity(path.stat(follow_symlinks=False))
    if len(_WRITEBACK_PATHS)>512:_WRITEBACK_PATHS.pop(next(iter(_WRITEBACK_PATHS)))

def _settle_writeback():
    """Called under LOCK: sync only recent unchanged files, no global fsync."""
    import stat
    failed=0
    for path,identity in list(_WRITEBACK_PATHS.items()):
        try:
            if path.resolve()!=path or not path.is_relative_to(ROOT.resolve()):
                _WRITEBACK_PATHS.pop(path,None);continue
            flags=os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
            with os.fdopen(os.open(path,flags),"rb") as fp:
                current=os.fstat(fp.fileno())
                if not stat.S_ISREG(current.st_mode) or _file_identity(current)!=identity:
                    _WRITEBACK_PATHS.pop(path,None);continue
                os.fsync(fp.fileno())
            _WRITEBACK_PATHS.pop(path,None)
        except FileNotFoundError:
            _WRITEBACK_PATHS.pop(path,None)
        except OSError:
            failed+=1
    return failed

def _sync_removed_parent(path):
    # Deletion of the last projected record is rare, but a resurrected
    # directory entry after a filesystem crash must not retain old text.
    fd=os.open(path.parent,os.O_RDONLY|getattr(os,"O_DIRECTORY",0)|getattr(os,"O_NOFOLLOW",0))
    try:os.fsync(fd)
    finally:os.close(fd)

def _projection_payload(messages,tz):
    """Bound memory use; large/history projections keep the streaming path."""
    out=bytearray()
    for m in messages:
        chunk=log_text(m,tz,False).encode("utf-8")
        if len(out)+len(chunk)>PROJECTION_COMPARE_LIMIT:return None
        out.extend(chunk)
    return bytes(out)

def _remember_projection(path,count):
    try:
        _APPEND_STATES[path]=(_file_identity(path.stat(follow_symlinks=False)),count)
        if len(_APPEND_STATES)>512:_APPEND_STATES.pop(next(iter(_APPEND_STATES)))
    except OSError:
        _APPEND_STATES.pop(path,None)


def _append_projection(path,before,old,payload,*,durable=True):
    """Append only a verified suffix to the exact file observed before opening.

    The caller has durably committed the dirty row before opening this file.
    A partial write or failed fsync is intentionally left dirty; a subsequent
    projection has no cached identity and atomically rewrites the full file.
    """
    flags=os.O_RDWR|os.O_APPEND|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)
    with os.fdopen(os.open(path,flags),"r+b",buffering=0) as fp:
        if _file_identity(os.fstat(fp.fileno()))!=_file_identity(before):
            raise OSError("archive changed before append")
        if _file_identity(path.stat(follow_symlinks=False))!=_file_identity(before):
            raise OSError("archive path changed before append")
        tail=memoryview(payload)[len(old):]
        while tail:
            n=fp.write(tail)
            if not n:raise OSError("incomplete archive append")
            tail=tail[n:]
        if durable:os.fsync(fp.fileno())
        written=os.fstat(fp.fileno())
        fp.seek(0)
        content=fp.read(len(payload)+1)
        if (content!=payload or _file_identity(os.fstat(fp.fileno()))!=_file_identity(written)
                or _file_identity(path.stat(follow_symlinks=False))!=_file_identity(written)):
            raise OSError("archive changed during append")


def write_projection(path,messages,tz,allow_clone=True,append_count=None,*,durable=True):
    """Write exactly the desired snapshot; ordinary files may use OS writeback.

    A verified identical projection needs no file write. A live-only,
    complete suffix can append directly after a durable dirty checkpoint,
    but only to an exact previous projection from this process. All edits,
    deletes, out-of-order arrivals, external changes and interrupted appends
    fall back to the atomic replacement path.
    """
    import stat
    src=None;temp=None;payload=None;prefix=None;mode="rewrite"
    cached=_APPEND_STATES.pop(path,None)
    try:
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if allow_clone:
            try:
                fd=os.open(path,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0))
                src=os.fdopen(fd,"rb")
                before=os.fstat(src.fileno())
                if stat.S_ISREG(before.st_mode) and before.st_size<=PROJECTION_COMPARE_LIMIT:
                    old=src.read(PROJECTION_COMPARE_LIMIT+1)
                    after=os.fstat(src.fileno())
                    if len(old)==before.st_size and _file_identity(after)==_file_identity(before):
                        payload=_projection_payload(messages,tz)
                        if payload is not None:
                            if payload==old and _file_identity(path.stat(follow_symlinks=False))==_file_identity(before):
                                _remember_projection(path,len(messages))
                                return "unchanged"
                            if (append_count is not None and 0<append_count<len(messages)
                                    and cached==(_file_identity(before),append_count)
                                    and payload.startswith(old)
                                    and _projection_payload(messages[:append_count],tz)==old):
                                # Do not catch an append failure as an ordinary
                                # read error: retain the durable dirty row and
                                # retry with the cache entry invalidated.
                                prefix=(before,old)
                            elif len(old)>=PROJECTION_CLONE_MIN and payload.startswith(old) and len(payload)>len(old):
                                prefix=old
            except OSError:
                pass
        if isinstance(prefix,tuple):
            before,old=prefix
            _append_projection(path,before,old,payload,durable=durable)
            _remember_projection(path,len(messages))
            _note_writeback(path,durable)
            return "append"
        with tempfile.NamedTemporaryFile(mode="w+b",dir=path.parent,prefix=".archive-",delete=False) as fp:
            temp=Path(fp.name)
            if src is not None and prefix is not None:
                try:
                    import fcntl
                    # Linux FICLONE (linux/fs.h); use the Python constant when available.
                    fcntl.ioctl(fp.fileno(),getattr(fcntl,"FICLONE",0x40049409),src.fileno())
                    fp.seek(0,os.SEEK_END)
                    if fp.tell()==len(prefix):
                        fp.seek(0)
                        if fp.read(len(prefix))==prefix:
                            fp.seek(0,os.SEEK_END)
                            fp.write(payload[len(prefix):])
                            mode="clone"
                except (ImportError,OSError,ValueError):
                    mode="rewrite"
            if mode!="clone":
                fp.seek(0);fp.truncate(0)
                if payload is None:
                    for m in messages:fp.write(log_text(m,tz,False).encode("utf-8"))
                else:fp.write(payload)
            fp.flush()
            if durable:os.fsync(fp.fileno())
        os.replace(temp,path);temp=None
        _remember_projection(path,len(messages))
        _note_writeback(path,durable)
        return mode
    finally:
        if src is not None:src.close()
        if temp is not None:
            try:temp.unlink(missing_ok=True)
            except OSError:pass

class ProjectionResult(int):
    """Integer-compatible count plus verified changed files and snapshot rows."""
    def __new__(cls,completed=0,changed_files=0,message_count=0,failed_files=0):
        result=int.__new__(cls,completed)
        result.changed_files=changed_files
        result.message_count=message_count
        result.failed_files=failed_files
        return result

def flush(limit=100,batch=None,*,durable=True,settle_writeback=False,wait_lock=False):
    """Project a source/day; generation checks preserve concurrent changes."""
    if batch is None:db.flush_pending(durable=durable)
    if not LOCK.acquire(blocking=wait_lock):return 0
    completed=[];failed=0
    try:
        if not writes_allowed(db.WORKSPACE_ID):return 0
        tz=zone()
        where=" WHERE batch=?" if batch is not None else ""
        select_args=(batch,limit) if batch is not None else (limit,)
        select_sql="SELECT * FROM archive_dirty"+where+" ORDER BY scope,batch,chat,day LIMIT ?"
        items=db.rows(select_sql,select_args,visible=False)
        # Before any asynchronous live write (or in-place append), persist
        # the local records and dirty revision with one FULL intent transaction.
        # If later derived metadata rolls back, this intent remains replayable.
        live_items=any(r["scope"]=="live" for r in items)
        append_ready=bool(_APPEND_STATES and live_items)
        if append_ready or (not durable and live_items):
            with db.conn() as c:
                c.execute("BEGIN IMMEDIATE")
                items=[dict(r) for r in c.execute(select_sql,select_args)]
                c.executemany("UPDATE archive_dirty SET revision=revision+1 WHERE scope=? AND batch=? AND chat=? AND day=?",[(r["scope"],r["batch"],r["chat"],r["day"]) for r in items if r["scope"]=="live"])
                for r in items:
                    if r["scope"]=="live":r["revision"]+=1
        for row in items:
            args=(row["scope"],row["batch"],row["chat"],row["day"])
            try:
                with db.conn() as c:
                    c.execute("BEGIN IMMEDIATE")
                    f=c.execute("SELECT folder FROM archive_folders WHERE chat=?",(row["chat"],)).fetchone()
                    if not f:raise ValueError("archive folder missing")
                    path=file_path(row,f["folder"])
                    old=c.execute("SELECT f.present,f.last_mid,f.count,f.last_date,s.content_bytes,s.content_digest FROM archive_file_stats f                          LEFT JOIN archive_projection_signatures s ON s.scope=f.scope AND s.batch=f.batch AND s.chat=f.chat AND s.day=f.day                          WHERE f.scope=? AND f.batch=? AND f.chat=? AND f.day=?",args).fetchone()
                    previous_present=bool(old and old["present"])
                    if previous_present and not path.is_file():
                        hide_projection(c,row,old["last_mid"])
                        previous_present=False
                    messages=[dict(x) for x in c.execute("""SELECT * FROM archive_records WHERE scope=? AND batch=? AND chat=? AND day=?
                        AND NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=archive_records.scope AND h.batch=archive_records.batch AND h.chat=archive_records.chat AND h.mid=archive_records.mid) ORDER BY date,mid""",args)]
                unchanged=False;changed=False
                file_durable=durable or row["scope"]!="live"
                signature=_snapshot_signature(messages,tz) if messages and row["scope"]=="live" else (-1,"")
                if messages:
                    append_count=old["count"] if append_ready and previous_present and row["scope"]=="live" else None
                    unchanged=write_projection(path,messages,tz,allow_clone=row["scope"]=="live",append_count=append_count,durable=file_durable)=="unchanged"
                    changed=not unchanged
                else:
                    _APPEND_STATES.pop(path,None);_WRITEBACK_PATHS.pop(path,None)
                    changed=path.is_file()
                    path.unlink(missing_ok=True)
                    if changed:_sync_removed_parent(path)
                    parent=path.parent;stop=ROOT.resolve()/row["scope"]
                    while parent!=stop and parent.is_relative_to(stop):
                        try:parent.rmdir()
                        except OSError:break
                        parent=parent.parent
                stats=(len(messages),messages[-1]["date"],max(m["mid"] for m in messages),db.utcnow()) if messages else None
                same_stats=bool(previous_present and unchanged and stats is not None and
                                (old["count"],old["last_date"],old["last_mid"])==stats[:3])
                same_signature=bool(old and (old["content_bytes"],old["content_digest"])==signature)
                completed.append((args,row["revision"],stats,previous_present,same_stats,changed,len(messages),signature,same_signature))
            except (OSError,ValueError):
                # Leave outbox entry pending; retry on a subsequent worker pass.
                failed+=1
                continue
        # Pure automatic live metadata is derived, so NORMAL is appropriate.
        # A surviving dirty intent or the stored signature repairs an existing
        # interrupted file at startup; manual/history commits remain FULL.
        if completed:
            with db.conn(replayable=not durable and all(x[0][0]=="live" for x in completed)) as c:
                c.execute("BEGIN IMMEDIATE")
                for args,revision,stats,previous_present,same_stats,changed,rows,signature,same_signature in completed:
                    if stats is not None and previous_present:
                        # Do not rewrite the (scope,chat,present) index on
                        # every append. present=1 is unchanged.
                        if not same_stats:
                            c.execute("UPDATE archive_file_stats SET count=?,last_date=?,last_mid=?,written_at=? WHERE scope=? AND batch=? AND chat=? AND day=?",(*stats,*args))
                    elif stats is not None:
                        c.execute("""INSERT INTO archive_file_stats VALUES(?,?,?,?,?,?,?,?,1)
                            ON CONFLICT(scope,batch,chat,day) DO UPDATE SET count=excluded.count,last_date=excluded.last_date,last_mid=excluded.last_mid,written_at=excluded.written_at,present=1""",(*args,*stats))
                    else:c.execute("DELETE FROM archive_file_stats WHERE scope=? AND batch=? AND chat=? AND day=?",args)
                    if stats is not None and args[0]=="live" and not same_signature:
                        c.execute("""INSERT INTO archive_projection_signatures VALUES(?,?,?,?,?,?)
                            ON CONFLICT(scope,batch,chat,day) DO UPDATE SET content_bytes=excluded.content_bytes,content_digest=excluded.content_digest""",(*args,*signature))
                    c.execute("DELETE FROM archive_dirty WHERE scope=? AND batch=? AND chat=? AND day=? AND revision=?",(*args,revision))
        if settle_writeback:failed+=_settle_writeback()
    finally:LOCK.release()
    return ProjectionResult(len(completed),sum(int(x[5]) for x in completed),sum(x[6] for x in completed if x[5]),failed)

def _missing_rows(c,scope=None,batch=None,chat=None,day=None):
    # Check only committed, clean projections; pending outbox entries are not missing files.
    sql="""SELECT r.scope,r.batch,r.chat,r.day,MAX(r.title) title,COUNT(*) count,f.folder
           FROM archive_records r JOIN archive_folders f ON f.chat=r.chat
           WHERE NOT EXISTS(SELECT 1 FROM archive_dirty d WHERE d.scope=r.scope AND d.batch=r.batch AND d.chat=r.chat AND d.day=r.day)
           AND NOT EXISTS(SELECT 1 FROM archive_tasks t WHERE r.scope='history' AND t.id=r.batch AND t.status='running')"""
    args=[]
    for name,value in (("scope",scope),("batch",batch),("chat",chat),("day",day)):
        if value is not None:sql+=" AND r."+name+"=?";args.append(value)
    sql+=" GROUP BY r.scope,r.batch,r.chat,r.day ORDER BY r.day DESC,r.chat,r.batch"
    for row in c.execute(sql,args):
        r=dict(row)
        path=file_path(r,r.pop("folder"))
        try:path.stat()
        except FileNotFoundError:
            r["path"]=str(path.relative_to(ROOT.resolve()))
            yield r

def check_files():
    with LOCK,db.conn(barrier=True) as c:
        if not writes_allowed(db.WORKSPACE_ID):raise ValueError("账号目录改名尚未完成")
        # Fail closed if the archive root or scope directory is unavailable.
        for base in (ROOT,ROOT/"live",ROOT/"history"):
            if not base.is_dir():raise OSError("archive root unavailable")
        rows=list(_missing_rows(c))
    return {"missing":rows[:100],"total":len(rows),"pending":pending()}

def reconcile_file(scope,batch,chat,day,count,action):
    if scope not in ("live","history") or action not in ("regenerate","delete"):raise ValueError("invalid reconciliation")
    with LOCK,db.conn(barrier=True) as c:
        if not writes_allowed(db.WORKSPACE_ID):raise ValueError("账号目录改名尚未完成")
        c.execute("BEGIN IMMEDIATE")
        for base in (ROOT,ROOT/"live",ROOT/"history"):
            if not base.is_dir():raise OSError("archive root unavailable")
        r=next(_missing_rows(c,scope,batch,chat,day),None)
        if not r or r["count"]!=count:return None
        if action=="regenerate":
            c.execute("DELETE FROM archive_hidden WHERE scope=? AND batch=? AND chat=? AND mid IN (SELECT mid FROM archive_records WHERE scope=? AND batch=? AND chat=? AND day=?)",(scope,batch,chat,scope,batch,chat,day))
            c.execute("UPDATE archive_file_stats SET present=0 WHERE scope=? AND batch=? AND chat=? AND day=?",(scope,batch,chat,day))
            dirty(c,scope,batch,chat,day)
            return 0
        args=(scope,batch,chat,day)
        where="scope=? AND batch=? AND chat=? AND day=?"
        return purge_live(c,where,args) if scope=="live" else delete_where(c,where,args)

def refresh_file_presence():
    """Inspect metadata only; never automatically delete database records."""
    if not LOCK.acquire(blocking=False):return 0
    try:
        if not writes_allowed(db.WORKSPACE_ID):return 0
        rows=db.rows("""SELECT f.*,a.folder FROM archive_file_stats f JOIN archive_folders a ON a.chat=f.chat WHERE f.present=1""")
        # An unused workspace has no projected records and deliberately does
        # not create the live/history directories before the first write.
        if not rows:return 0
        for base in (ROOT,*(ROOT/s for s in {r["scope"] for r in rows})):
            if not base.is_dir() or base.resolve()!=base:raise OSError("archive root unavailable")
        missing=[]
        for r in rows:
            path=file_path(r,r["folder"])
            if not path.is_file():missing.append(r)
        if missing:
            with db.conn() as c:
                c.execute("BEGIN IMMEDIATE")
                for r in missing:hide_projection(c,r,r["last_mid"])
        return len(missing)
    finally:LOCK.release()

def missing_count():
    return db.rows("""SELECT count(*) n FROM archive_file_stats f WHERE present=0 AND
        NOT EXISTS(SELECT 1 FROM archive_dirty d WHERE f.scope=d.scope AND f.batch=d.batch AND f.chat=d.chat AND f.day=d.day)""")[0]["n"]
