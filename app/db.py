import hashlib, hmac, json, os, re, secrets, sqlite3, stat, time, sys, threading
from pathlib import Path, PurePosixPath
from contextlib import contextmanager
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

WORKSPACE_ID=getattr(sys.modules[__package__],"WORKSPACE_ID","main")
DATA=Path(os.getenv("TG_HUB_DATA","/data"))
DOWNLOADS=Path(os.getenv("TG_HUB_DOWNLOADS","/downloads"))
if WORKSPACE_ID!="main":
    DATA=DATA/"accounts"/WORKSPACE_ID
    DOWNLOADS=DOWNLOADS/".pending"/WORKSPACE_ID
DB=DATA/"hub.sqlite3"
DEFAULTS={"api_id":0,"api_hash":"","bot_token":"","allowed_ids":[],"proxy":"","user_enabled":False,"bot_enabled":False,"archive_enabled":False,"forward_enabled":False,"schedule_enabled":False,"timezone":"Asia/Shanghai","retention_days":0,"archive_default_retention":30,"archive_projection_minutes":5}
def utcnow(): return datetime.now(timezone.utc).isoformat()
# Per-workspace worker state. No private records leave this process. All
# visible reads and commit barriers share the same lock, so a WAL commit never
# appears alongside its still-pending overlay. A bounded queue is deliberately
# volatile; ordinary messages/logs may be lost on an abrupt process exit.
BATCH_MAX=500
BUFFER_LOCK=threading.RLock()
buffer_active=False
pending_records={}
pending_events=[]
pending_event_id=0

def queued_event(c,values):
    global pending_event_id
    if len(pending_records)+len(pending_events)>=BATCH_MAX:raise RuntimeError("Ordinary write buffer full")
    if not pending_events:
        row=c.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
        pending_event_id=max(pending_event_id,int(row[0]) if row else 0)
    pending_event_id+=1
    pending_events.append((pending_event_id,*values))

def flush_pending(*,durable=False):
    with BUFFER_LOCK:
        if not pending_records and not pending_events:return 0
        from . import archive_store
        with conn(replayable=not durable) as c:
            c.execute("BEGIN IMMEDIATE")
            archive_store.commit_buffer(c,pending_records.items())
            c.executemany("INSERT INTO events(id,date,level,kind,detail) VALUES(?,?,?,?,?)",pending_events)
        n=len(pending_records)+len(pending_events)
        pending_records.clear();pending_events.clear()
        return n

def flush_due():
    """Pressure-only barrier. The archive projection worker owns the shared timer."""
    with BUFFER_LOCK:
        if len(pending_records)+len(pending_events)>=BATCH_MAX:
            return flush_pending()
    return 0

def _visible(c):
    # SQLite, rather than separate Python filtering/pagination, merges the small
    # volatile snapshot with durable rows using connection-private TEMP views.
    # TEMP never spills to disk. Every pending key shadows its durable row,
    # including tombstones for Telegram deletes and overlays for edits/replies.
    c.execute("PRAGMA temp_store=MEMORY")
    if pending_records:
        c.execute("CREATE TEMP TABLE buffered_records AS SELECT * FROM main.archive_records WHERE 0")
        c.execute("CREATE TEMP TABLE buffered_keys(scope TEXT,batch TEXT,chat TEXT,mid INTEGER,PRIMARY KEY(scope,batch,chat,mid))")
        c.executemany("INSERT INTO buffered_keys VALUES(?,?,?,?)",pending_records.keys())
        c.executemany("INSERT INTO buffered_records(scope,batch,chat,mid,title,date,day,sender,body,kind,filename,size,reply_id,link,reply_sender,reply_text,reply_state,reply_attempts,reply_retry_at) VALUES("+",".join(["?"]*19)+")",[x["row"] for x in pending_records.values() if x["row"] is not None])
        c.execute("""CREATE TEMP VIEW archive_records AS SELECT r.* FROM main.archive_records r
            WHERE NOT EXISTS (SELECT 1 FROM buffered_keys k WHERE k.scope=r.scope AND k.batch=r.batch AND k.chat=r.chat AND k.mid=r.mid)
            UNION ALL SELECT * FROM buffered_records""")
    if pending_events:
        c.execute("CREATE TEMP TABLE buffered_events AS SELECT * FROM main.events WHERE 0")
        c.executemany("INSERT INTO buffered_events VALUES(?,?,?,?,?)",pending_events)
        c.execute("CREATE TEMP VIEW events AS SELECT * FROM main.events UNION ALL SELECT * FROM buffered_events")
        c.execute("""CREATE TEMP VIEW recent_activity AS SELECT * FROM main.recent_activity UNION ALL
            SELECT * FROM buffered_events WHERE detail NOT LIKE '清空最近活动：%'
            AND detail NOT LIKE '% · 实时归档成功 · 消息 #%'
            AND (level IN ('warning','error') OR
                (kind IN ('account','auth','config','maintenance','system','workspace') AND level='info') OR
                (kind IN ('archive','download','forward','schedule') AND (detail LIKE '%完成%' OR detail LIKE '%成功%' OR detail LIKE '%已保存%' OR detail LIKE '%已删除%')))""")

@contextmanager
def conn(*,replayable=False,visible=False,barrier=False):
    # Critical callers retain FULL. A barrier drains ordinary staged data first
    # when a mutation needs to observe it (edit/delete/clear, log ID allocation).
    with BUFFER_LOCK:
        if barrier:flush_pending()
        c=sqlite3.connect(DB,timeout=10)
        try:
            c.row_factory=sqlite3.Row
            c.execute("PRAGMA busy_timeout=10000")
            c.execute("PRAGMA foreign_keys=ON")
            normal=replayable and c.execute("PRAGMA journal_mode").fetchone()[0].lower()=="wal"
            c.execute("PRAGMA synchronous="+("NORMAL" if normal else "FULL"))
            if visible:
                _visible(c)
                c.commit() # finish TEMP population before caller BEGIN
            yield c
            c.commit()
        except BaseException:
            c.rollback();raise
        finally:c.close()

@contextmanager
def read_snapshot(*,visible=False):
    """Pin a read-only WAL snapshot together with the exact in-memory overlay.

    Copy TEMP rows and pin the durable snapshot while holding BUFFER_LOCK;
    subsequent SELECTs may run without that lock. A concurrent flush cannot
    appear twice (the earlier durable snapshot plus its matching TEMP rows stay
    frozen), and new messages are available on the next fresh request.
    """
    c=None
    try:
        with BUFFER_LOCK:
            c=sqlite3.connect(DB,timeout=10)
            c.row_factory=sqlite3.Row
            c.execute("PRAGMA busy_timeout=10000")
            c.execute("PRAGMA foreign_keys=ON")
            if visible:
                _visible(c)
                c.commit()
            c.execute("PRAGMA query_only=ON")
            c.execute("BEGIN")
            c.execute("SELECT count(*) FROM main.sqlite_master").fetchone()
        yield c
    finally:
        if c is not None:
            c.rollback()
            c.close()

@contextmanager
def runtime_wal():
    """Keep an idle WAL connection alive for the worker lifespan.

    Each operation retains its own connection/transaction. Critical writes
    default to FULL; explicitly replayable archive writes use WAL NORMAL.
    SQLite normally checkpoints and deletes the WAL at the last close;
    especially on copy-on-write filesystems repeated close/open cycles
    amplify small writes. The idle anchor never holds a read transaction.
    Automatic WAL checkpoints remain enabled and close performs final cleanup.
    """
    global buffer_active
    c=sqlite3.connect(DB,timeout=10)
    try:
        c.execute("PRAGMA busy_timeout=10000")
        c.execute("PRAGMA synchronous=FULL")
        if c.execute("PRAGMA journal_mode").fetchone()[0].lower()!="wal":
            raise RuntimeError("Workspace database is not in WAL mode")
        c.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
        buffer_active=True
        yield
    finally:
        with BUFFER_LOCK:
            try:flush_pending()
            finally:buffer_active=False;c.close()

def init(storage=True, lazy_unbound=False):
    DATA.mkdir(mode=0o700,parents=True,exist_ok=True)
    create_dirs=storage
    if storage and lazy_unbound:
        from app.workspaces import get,download_root
        download_root().mkdir(mode=0o700,parents=True,exist_ok=True)
        row=get(WORKSPACE_ID)
        create_dirs=bool(row and row["folder"])
    if create_dirs:
        from app.workspaces import ACTIVE_DOWNLOAD_KINDS,prune_empty_legacy_texts
        for name in ACTIVE_DOWNLOAD_KINDS:ensure_download_kind(name)
        prune_empty_legacy_texts(DOWNLOADS)
    with conn() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,csrf TEXT NOT NULL,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS sources(chat TEXT PRIMARY KEY,title TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 0,keyword TEXT NOT NULL DEFAULT '',last_id INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS messages(chat TEXT NOT NULL,mid INTEGER NOT NULL,title TEXT NOT NULL,date TEXT NOT NULL,sender TEXT NOT NULL,body TEXT NOT NULL,kind TEXT NOT NULL,filename TEXT NOT NULL DEFAULT '',size INTEGER NOT NULL DEFAULT 0,reply_id INTEGER,PRIMARY KEY(chat,mid));
        CREATE INDEX IF NOT EXISTS message_date ON messages(date);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,account TEXT NOT NULL,peer TEXT NOT NULL,mid INTEGER NOT NULL,kind TEXT NOT NULL,name TEXT NOT NULL DEFAULT '',status TEXT NOT NULL,bytes INTEGER NOT NULL DEFAULT 0,total INTEGER NOT NULL DEFAULT 0,path TEXT NOT NULL DEFAULT '',sha256 TEXT NOT NULL DEFAULT '',error TEXT NOT NULL DEFAULT '',created TEXT NOT NULL,updated TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,UNIQUE(account,peer,mid,kind));
        CREATE TABLE IF NOT EXISTS link_jobs(job_id TEXT PRIMARY KEY REFERENCES jobs(id), info TEXT NOT NULL, owner INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS rules(id TEXT PRIMARY KEY,name TEXT NOT NULL,source TEXT NOT NULL,target TEXT NOT NULL,include TEXT NOT NULL,exclude TEXT NOT NULL,prefix TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS schedules(id TEXT PRIMARY KEY,name TEXT NOT NULL,target TEXT NOT NULL,message TEXT NOT NULL,cron TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS dispatch(key TEXT PRIMARY KEY,kind TEXT NOT NULL,created TEXT NOT NULL,status TEXT NOT NULL,error TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,date TEXT NOT NULL,level TEXT NOT NULL,kind TEXT NOT NULL,detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS dialog_cache(slot INTEGER PRIMARY KEY CHECK(slot=1),owner TEXT NOT NULL,updated TEXT NOT NULL,payload TEXT NOT NULL);
        """)
        # Add display titles without changing existing IDs, switches or rules.
        for table,fields in (("rules",("source_title","target_title")),("schedules",("target_title",))):
            cols={r["name"] for r in c.execute("PRAGMA table_info("+table+")")}
            for field in fields:
                if field not in cols:c.execute("ALTER TABLE "+table+" ADD COLUMN "+field+" TEXT NOT NULL DEFAULT ''")
        from . import log_maintenance
        log_maintenance.init(c)
        from app import ai_history
        ai_history.init(c)
        if WORKSPACE_ID=="main":
            from app.workspaces import init_registry
            init_registry(c)
        c.execute("UPDATE jobs SET status='queued',error='Recovered after restart' WHERE status IN ('running','finalizing')")
        c.execute("UPDATE dispatch SET status='uncertain' WHERE status='sending'")
        for k,v in DEFAULTS.items(): c.execute("INSERT OR IGNORE INTO settings VALUES(?,?)",(k,json.dumps(v)))
        c.execute("INSERT OR IGNORE INTO settings VALUES('admin_avatar',?)",(json.dumps(""),))
        _init_administrator(c)
    os.chmod(DB,0o600)
    if storage:
        from . import archive_store
        archive_store.initialize(create_dirs=create_dirs)

def ensure_download_kind(kind):
    """Create storage only when an actual download needs it before login."""
    if kind not in ("files","photos","videos","audios","texts"):raise ValueError("Invalid download kind")
    folder=DOWNLOADS/kind
    if folder.resolve()!=folder:raise ValueError("Invalid download directory")
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    if folder.resolve()!=folder or not folder.is_dir():raise ValueError("Invalid download directory")
    return folder

MAX_ADMIN_PASSWORD=4096
INITIAL_PASSWORD_FILE="initial-admin-password.txt"

def _configured_initial_password():
    # Only installation/known old default migration uses this value. A saved
    # non-default password is never reset by an environment variable.
    v=os.getenv("TG_HUB_ADMIN_PASSWORD") or ""
    # Explicit custom credentials have no minimum length or character-class
    # complexity policy. Keep the old fixed bootstrap secret forbidden and
    # the same generous technical request-size bound used by login.
    return v if 1<=len(v)<=MAX_ADMIN_PASSWORD and v.strip().casefold()!="admin" else ""

def _publish_initial_password(value):
    # Never log/return the bootstrap secret. Write a 0600 temporary file on
    # the same mount, fsync it, and atomically replace the final path before
    # committing the corresponding DB password hash. A crash before the DB
    # commit can safely generate another bootstrap password on next start.
    path=DATA/INITIAL_PASSWORD_FILE
    tmp=DATA/("."+INITIAL_PASSWORD_FILE+"."+secrets.token_hex(8))
    fd=None
    try:
        fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
        os.fchmod(fd,0o600)
        with os.fdopen(fd,"w",encoding="utf-8") as out:
            fd=None
            out.write(value+"\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp,path)
        directory=os.open(DATA,os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
        try:os.fsync(directory)
        finally:os.close(directory)
    finally:
        if fd is not None:os.close(fd)
        tmp.unlink(missing_ok=True)

def _remove_initial_password():
    path=DATA/INITIAL_PASSWORD_FILE
    try:
        mode=path.lstat().st_mode
        if stat.S_ISREG(mode) or stat.S_ISLNK(mode):path.unlink()
    except FileNotFoundError:pass

def _remember_checked_admin(c,password_hash):
    # Store only a fingerprint of the already-salted hash, never the actual
    # bootstrap secret. A rollback that changes the hash invalidates the
    # marker and is checked once on the next upgrade.
    fingerprint=hashlib.sha256(password_hash.encode()).hexdigest()
    c.execute("CREATE TABLE IF NOT EXISTS auth_security_migrations(id INTEGER PRIMARY KEY CHECK(id=1),checked_hash TEXT NOT NULL)")
    c.execute("INSERT INTO auth_security_migrations(id,checked_hash) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET checked_hash=excluded.checked_hash",(fingerprint,))

def _init_administrator(c):
    current={r["key"]:json.loads(r["value"]) for r in c.execute(
        "SELECT key,value FROM settings WHERE key IN ('admin_username','password_hash','password_is_default')")}
    if WORKSPACE_ID!="main":
        # The single Web administrator is authenticated by main's database.
        # Secondary workspaces keep dormant compatibility fields but never
        # create a bootstrap secret file of their own.
        if "password_hash" not in current:
            c.executemany("INSERT OR IGNORE INTO settings VALUES(?,?)",[(k,json.dumps(v)) for k,v in {
                "admin_username":"root","password_hash":hash_password(secrets.token_urlsafe(32)),"password_is_default":False}.items()])
        else:
            c.execute("INSERT OR IGNORE INTO settings VALUES('admin_username',?)",(json.dumps("root"),))
            c.execute("INSERT OR IGNORE INTO settings VALUES('password_is_default',?)",(json.dumps(False),))
        return
    if "password_hash" not in current:
        username=os.getenv("TG_HUB_ADMIN_USERNAME") or "root"
        if not valid_username(username):raise RuntimeError("Invalid initial administrator username")
        initial=_configured_initial_password()
        if os.getenv("TG_HUB_ADMIN_PASSWORD") and not initial:
            raise RuntimeError("Initial administrator password cannot use the old fixed default admin or exceed the technical input limit; remove TG_HUB_ADMIN_PASSWORD to generate a random password")
        password=initial or secrets.token_urlsafe(32)
        if not initial:_publish_initial_password(password)
        values={"admin_username":username,"password_hash":hash_password(password),"password_is_default":not bool(initial)}
        c.executemany("INSERT OR IGNORE INTO settings VALUES(?,?)",[(k,json.dumps(v)) for k,v in values.items()])
        _remember_checked_admin(c,values["password_hash"])
        if initial:_remove_initial_password()
        return
    c.execute("INSERT OR IGNORE INTO settings VALUES('admin_username',?)",(json.dumps("root"),))
    c.execute("INSERT OR IGNORE INTO settings VALUES('password_is_default',?)",(json.dumps(False),))
    # Old installs used the publicly known "admin" password, even in
    # installations that predate the default-password flag. Rotate ONLY
    # that exact known password and revoke previously issued sessions.
    c.execute("CREATE TABLE IF NOT EXISTS auth_security_migrations(id INTEGER PRIMARY KEY CHECK(id=1),checked_hash TEXT NOT NULL)")
    marker=c.execute("SELECT checked_hash FROM auth_security_migrations WHERE id=1").fetchone()
    fingerprint=hashlib.sha256(current["password_hash"].encode()).hexdigest()
    if marker and hmac.compare_digest(marker["checked_hash"],fingerprint):
        if not current.get("password_is_default",False):_remove_initial_password()
        return
    if verify_password("admin",current["password_hash"]):
        initial=_configured_initial_password()
        password=initial or secrets.token_urlsafe(32)
        if not initial:_publish_initial_password(password)
        password_hash=hash_password(password)
        c.executemany("UPDATE settings SET value=? WHERE key=?",[(json.dumps(password_hash),"password_hash"),(json.dumps(not bool(initial)),"password_is_default")])
        _remember_checked_admin(c,password_hash)
        c.execute("DELETE FROM sessions")
        if initial:_remove_initial_password()
    else:
        _remember_checked_admin(c,current["password_hash"])
        if not current.get("password_is_default",False):_remove_initial_password()

def valid_username(value):
    return isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,32}",value) is not None
def hash_password(p):
    if not isinstance(p,str) or not 1<=len(p)<=MAX_ADMIN_PASSWORD:raise ValueError("Invalid password length")
    salt=secrets.token_hex(16)
    return salt+":"+hashlib.scrypt(p.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
def verify_password(p,stored):
    if not isinstance(p,str) or not 1<=len(p)<=MAX_ADMIN_PASSWORD:return False
    try:
        salt,h=stored.split(":")
        result=hashlib.scrypt(p.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
        return hmac.compare_digest(h,result)
    except (ValueError,TypeError):return False
def settings():
    with conn() as c:result={r["key"]:json.loads(r["value"]) for r in c.execute("SELECT key,value FROM settings")}
    if WORKSPACE_ID!="main":
        from app import db as shared
        from app.workspaces import GLOBAL_KEYS
        global_cfg=shared.settings()
        for k in (*GLOBAL_KEYS,"admin_username","admin_avatar","password_is_default"):
            result[k]=global_cfg[k]
    for obsolete in ("max_file_mib","automation_log_retention_days","log_retention_days","log_maintenance_last_day"):result.pop(obsolete,None)
    # Compose TZ is authoritative. Historical database settings never
    # override the deployment environment or the standard fallback.
    env_tz=os.getenv("TZ","").strip() or "Asia/Shanghai"
    try:ZoneInfo(env_tz);result["timezone"]=env_tz
    except (ValueError,KeyError):result["timezone"]="Asia/Shanghai"
    return result
def save_settings(data):
    data={k:v for k,v in data.items() if k not in ("max_file_mib","automation_log_retention_days","log_retention_days","log_maintenance_last_day")}
    if WORKSPACE_ID!="main":
        from app import db as shared
        from app.workspaces import GLOBAL_KEYS
        common={k:v for k,v in data.items() if k in GLOBAL_KEYS}
        if common:shared.save_settings(common)
        data={k:v for k,v in data.items() if k not in GLOBAL_KEYS}
    with conn() as c:
        c.executemany("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",[(k,json.dumps(v)) for k,v in data.items()])
def admin_credentials():
    keys=("admin_username","password_hash","password_is_default")
    with conn() as c:return {r["key"]:json.loads(r["value"]) for r in c.execute("SELECT key,value FROM settings WHERE key IN (?,?,?)",keys)}
def update_admin_profile(token,csrf,username=None,new_hash=None,new_default=False,avatar=None):
    with conn() as c:
        c.execute("BEGIN IMMEDIATE")
        session_row=c.execute("SELECT csrf FROM sessions WHERE token=? AND expires>?",(hashlib.sha256(token.encode()).hexdigest(),time.time())).fetchone()
        if not session_row or not hmac.compare_digest(session_row["csrf"],csrf):return None
        current={r["key"]:json.loads(r["value"]) for r in c.execute("SELECT key,value FROM settings WHERE key IN ('admin_username','admin_avatar')")}
        updates={}
        if username is not None and username!=current["admin_username"]:updates["admin_username"]=username
        if avatar is not None and avatar!=current.get("admin_avatar",""):updates["admin_avatar"]=avatar
        if new_hash is not None:updates.update(password_hash=new_hash,password_is_default=new_default)
        revoke="admin_username" in updates or "password_hash" in updates
        c.executemany("UPDATE settings SET value=? WHERE key=?",[(json.dumps(v),k) for k,v in updates.items()])
        if new_hash is not None and WORKSPACE_ID=="main":_remember_checked_admin(c,new_hash)
        if revoke:c.execute("DELETE FROM sessions")
    if new_hash is not None:_remove_initial_password()
    return {"changed":bool(updates),"reauth":revoke}
def new_session(expected_hash=None,expected_username=None):
    token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(24)
    with conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if expected_hash is not None:
            current={r["key"]:json.loads(r["value"]) for r in c.execute("SELECT key,value FROM settings WHERE key IN ('admin_username','password_hash')")}
            if current["password_hash"]!=expected_hash or current["admin_username"]!=expected_username:return None
        c.execute("DELETE FROM sessions WHERE expires<?",(time.time(),))
        c.execute("INSERT INTO sessions VALUES(?,?,?)",(hashlib.sha256(token.encode()).hexdigest(),csrf,time.time()+86400*7))
    return token,csrf
def session(token):
    if not token:return None
    with conn() as c:
        r=c.execute("SELECT csrf FROM sessions WHERE token=? AND expires>?",(hashlib.sha256(token.encode()).hexdigest(),time.time())).fetchone()
        return r["csrf"] if r else None
def logout(token):
    with conn() as c:c.execute("DELETE FROM sessions WHERE token=?",(hashlib.sha256(token.encode()).hexdigest(),))
def rows(sql,args=(),*,visible=True):
    overlay=visible and any(name in sql.lower() for name in ("archive_records","events","recent_activity"))
    with conn(visible=overlay) as c:return [dict(x) for x in c.execute(sql,args)]
def write(sql,args=()):
    with conn(barrier=any(name in sql.lower() for name in ("sources","archive_records","archive_hidden","archive_suppressed","events","recent_activity"))) as c:return c.execute(sql,args).rowcount
def safe_log_detail(value,limit=1200):
    # Controlled diagnostic context only. Redact credential-like strings and
    # signed URL parameters even if a future caller accidentally includes them.
    text=re.sub(r"[\x00-\x1f\x7f]+"," ",str(value or ""))
    text=re.sub(r"(?i)\b\d{5,}:[A-Za-z0-9_-]{20,}\b","[已隐藏凭据]",text)
    text=re.sub(r"(?i)\b(api[_ -]?hash|bot[_ -]?token|password|access[_ -]?token|token|secret)\s*[:=]\s*[^\s,;]+",r"\1=[已隐藏]",text)
    text=re.sub(r"(?i)((?:https?|socks[45])://)[^/\s@]+@",r"\1[已隐藏]@",text)
    text=re.sub(r"(?i)(https?://[^\s?#]+)[?#][^\s]+",r"\1?[参数已隐藏]",text)
    return text[:limit]

def log(kind,detail,level="info",*,connection=None,replayable=False):
    # Keep visible application logs by date via daily maintenance, not an
    # arbitrary short row cap. Avoid per-message/progress log spam in callers.
    if level not in ("info","warning","error"):level="info"
    values=(utcnow(),level,str(kind)[:60],safe_log_detail(detail))
    sql="INSERT INTO events(date,level,kind,detail) VALUES(?,?,?,?)"
    eligible=level=="info" and kind=="archive"
    if connection is not None:
        # Warnings/errors and non-archive audit records must not be added
        # to a NORMAL transaction by an accidental future caller.
        if not eligible and connection.execute("PRAGMA synchronous").fetchone()[0]<2:
            raise RuntimeError("Critical log requires FULL sync")
        connection.execute(sql,values)
    else:
        with BUFFER_LOCK:
            if buffer_active and replayable and eligible:
                if len(pending_records)+len(pending_events)>=BATCH_MAX:flush_pending()
                with conn() as c:queued_event(c,values)
                flush_due()
            else:
                with conn(replayable=replayable and eligible,barrier=True) as c:c.execute(sql,values)
def reserve(key,kind):
    return write("INSERT OR IGNORE INTO dispatch VALUES(?,?,?,'sending','')",(key,kind,utcnow()))==1
def finish(key,status,error=""):write("UPDATE dispatch SET status=?,error=? WHERE key=?",(status,safe_log_detail(error,600),key))
def saved_file_state(job):
    """Check the current saved file without mutating historical job status.
    Never follow symlinks or mistake an inaccessible workspace for deletion.
    """
    if job["status"]!="complete":return "not_applicable"
    path=PurePosixPath(str(job["path"] or ""))
    if path.is_absolute() or len(path.parts)!=2 or ".." in path.parts or path.parts[0]!=job["kind"] or job["kind"] not in ("files","photos","videos","audios","texts"):return "unavailable"
    root=DOWNLOADS
    try:
        if not stat.S_ISDIR(root.lstat().st_mode) or root.resolve()!=root:return "unavailable"
    except OSError:return "unavailable"
    try:
        folder=root/path.parts[0]
        if not stat.S_ISDIR(folder.lstat().st_mode):return "unavailable"
        return "present" if stat.S_ISREG((root/path).lstat().st_mode) else "unavailable"
    except FileNotFoundError:return "missing"
    except OSError:return "unavailable"

def enqueue(account,peer,mid,kind,name="",total=0):
    jid=secrets.token_hex(12); now=utcnow()
    with conn() as c:
        c.execute("INSERT OR IGNORE INTO jobs(id,account,peer,mid,kind,name,status,total,created,updated) VALUES(?,?,?,?,?,?,'queued',?,?,?)",(jid,account,str(peer),mid,kind,name,total,now,now))
        c.execute("UPDATE jobs SET status='queued',error='',updated=? WHERE account=? AND peer=? AND mid=? AND kind=? AND status='cancelled'",(now,account,str(peer),mid,kind))
        r=c.execute("SELECT * FROM jobs WHERE account=? AND peer=? AND mid=? AND kind=?",(account,str(peer),mid,kind)).fetchone()
        # An explicit repeat download may restore a missing saved file.
        # A completed record with an inaccessible/uncertain path is not reset.
        if saved_file_state(r)=="missing":
            c.execute("UPDATE jobs SET status='queued',name=?,bytes=0,total=?,path='',sha256='',error='',updated=? WHERE id=? AND status='complete'",(name,total,now,r["id"]))
            r=c.execute("SELECT * FROM jobs WHERE id=?",(r["id"],)).fetchone()
        return dict(r)
def set_job(jid,**values):
    allowed={"status","bytes","total","name","path","sha256","error","attempts"}
    assert set(values)<=allowed
    values["updated"]=utcnow()
    write("UPDATE jobs SET "+",".join(k+"=?" for k in values)+" WHERE id=?",(*values.values(),jid))

def enqueue_link(info,owner=0):
    account="link"
    peer=hashlib.sha256(info["url"].encode()).hexdigest()
    jid=secrets.token_hex(12);now=utcnow()
    with conn() as c:
        c.execute("INSERT OR IGNORE INTO jobs(id,account,peer,mid,kind,name,status,total,created,updated) VALUES(?,?,?,0,?,?,'queued',?,?,?)",(jid,account,peer,info["kind"],info["name"],info["size"],now,now))
        r=c.execute("SELECT * FROM jobs WHERE account=? AND peer=? AND mid=0 AND kind=?",(account,peer,info["kind"])).fetchone()
        c.execute("INSERT OR IGNORE INTO link_jobs VALUES(?,?,?)",(r["id"],json.dumps(info,ensure_ascii=False),int(owner or 0)))
        # Cancelled ordinary file downloads can be submitted again.
        if r["status"]=="cancelled":
            c.execute("UPDATE jobs SET status='queued',error='',updated=? WHERE id=?",(now,r["id"]))
            c.execute("UPDATE link_jobs SET info=?,owner=? WHERE job_id=?",(json.dumps(info,ensure_ascii=False),int(owner or 0),r["id"]))
        elif saved_file_state(r)=="missing":
            c.execute("UPDATE jobs SET status='queued',name=?,bytes=0,total=?,path='',sha256='',error='',updated=? WHERE id=? AND status='complete'",(info["name"],info["size"],now,r["id"]))
            c.execute("UPDATE link_jobs SET info=?,owner=? WHERE job_id=?",(json.dumps(info,ensure_ascii=False),int(owner or 0),r["id"]))
        return dict(c.execute("SELECT * FROM jobs WHERE id=?",(r["id"],)).fetchone())
def link_job(jid):
    r=rows("SELECT * FROM link_jobs WHERE job_id=?",(jid,))
    if not r:return None
    return {"info":json.loads(r[0]["info"]),"owner":r[0]["owner"]}
def link_metadata(jid,info):
    write("UPDATE link_jobs SET info=? WHERE job_id=?",(json.dumps(info,ensure_ascii=False),jid))
