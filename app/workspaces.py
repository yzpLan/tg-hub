"""Persistent workspace registry and safe per-account disk paths.
The main database stays in place for backwards-compatible Web authentication.
Each secondary workspace has its own SQLite DB, session and runtime modules.
"""
import os, re, secrets, sys
from pathlib import Path
from app import db as main_db

PRIMARY="main"
GLOBAL_KEYS=("timezone","archive_default_retention","max_file_mib")
DOWNLOAD_KINDS=("files","photos","videos","audios","texts")
ARCHIVE_KINDS=("live","history")
MAX_WORKSPACES=12
class WorkspaceError(Exception):pass

def init_registry(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY,label TEXT NOT NULL DEFAULT '',folder TEXT NOT NULL DEFAULT '',user_id TEXT NOT NULL DEFAULT '',username TEXT NOT NULL DEFAULT '',name TEXT NOT NULL DEFAULT '',created TEXT NOT NULL);
    CREATE UNIQUE INDEX IF NOT EXISTS workspace_user_unique ON workspaces(user_id) WHERE user_id!='';
    CREATE TABLE IF NOT EXISTS workspace_bots(bot_id TEXT PRIMARY KEY,workspace TEXT NOT NULL REFERENCES workspaces(id));
    """)
    c.execute("INSERT OR IGNORE INTO workspaces(id,created) VALUES(?,?)",(PRIMARY,main_db.utcnow()))

def rows():
    return main_db.rows("SELECT * FROM workspaces ORDER BY CASE id WHEN 'main' THEN 0 ELSE 1 END,created,id")

def get(wid):
    if not main_db.DB.is_file():return None
    with main_db.conn() as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspaces'").fetchone():return None
        row=c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone()
        return dict(row) if row else None

def create(label):
    label=label.strip()
    if len(label)>60:raise WorkspaceError("名称最多 60 字")
    with main_db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT count(*) FROM workspaces").fetchone()[0]>=MAX_WORKSPACES:raise WorkspaceError("最多支持 12 个 Telegram 工作空间")
        wid=secrets.token_hex(8)
        c.execute("INSERT INTO workspaces(id,label,created) VALUES(?,?,?)",(wid,label,main_db.utcnow()))
    return wid

def rename(wid,label):
    label=label.strip()
    if len(label)>60:raise WorkspaceError("名称最多 60 字")
    if not main_db.write("UPDATE workspaces SET label=? WHERE id=?",(label,wid)):raise WorkspaceError("工作空间不存在")

def identity_folder(identity):
    uid=str(identity["id"])
    if not re.fullmatch(r"[1-9]\d{0,19}",uid):raise WorkspaceError("账号 ID 无效")
    user=identity.get("username","")
    user=user if re.fullmatch(r"[A-Za-z0-9_]{1,32}",user or "") else "user"
    return f"{user} [{uid}]"

def claim_user(wid,identity):
    uid=str(identity["id"]); folder=identity_folder(identity)
    with main_db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone()
        if not row:raise WorkspaceError("工作空间不存在")
        if row["user_id"] and row["user_id"]!=uid:raise WorkspaceError("此工作空间已绑定其他账号，请新建工作空间")
        other=c.execute("SELECT id FROM workspaces WHERE user_id=? AND id!=?",(uid,wid)).fetchone()
        if other:raise WorkspaceError("这个 Telegram 账号已在其他工作空间登录，请切换使用")
        c.execute("UPDATE workspaces SET user_id=?,username=?,name=?,folder=? WHERE id=?",(uid,identity.get("username",""),identity.get("name",""),row["folder"] or folder,wid))

def claim_bot(wid,token):
    bot_id=token.split(":",1)[0]
    with main_db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT workspace FROM workspace_bots WHERE bot_id=?",(bot_id,)).fetchone()
        if row and row["workspace"]!=wid:raise WorkspaceError("此机器人已分配给另一个工作空间，请使用不同的 Bot Token")
        c.execute("INSERT OR IGNORE INTO workspace_bots VALUES(?,?)",(bot_id,wid))

def base_paths():
    data=Path(os.getenv("TG_HUB_DATA","/data"))
    return Path(os.getenv("TG_HUB_ARCHIVES",str(data/"archives"))),Path(os.getenv("TG_HUB_DOWNLOADS","/downloads"))

def locations(wid):
    a,d=base_paths()
    if wid==PRIMARY:return a,d
    return a/".pending"/wid,d/".pending"/wid

def move_storage(wid,db_mod,archives_mod):
    """Complete an idempotent migration before the bound account may run.
    Move only known TG Hub directories; never overwrite another destination.
    Root DB paths and relative record paths remain unchanged. On error restore
    moves performed in this attempt; a crash resumes on next startup.
    """
    row=get(wid)
    if not row or not row["folder"]:return
    expected=row["folder"]
    if Path(expected).name!=expected or not re.fullmatch(r"[A-Za-z0-9_]+ \[[1-9]\d{0,19}\]",expected):raise WorkspaceError("工作空间目录异常")
    olda,oldd=locations(wid)
    ar,dr=base_paths()
    newa,newd=ar/expected,dr/expected
    with archives_mod.LOCK:
        if archives_mod.ROOT==newa and db_mod.DOWNLOADS==newd:return
        moves=[]
        try:
            for srcbase,dstbase,kinds in ((olda,newa,ARCHIVE_KINDS),(oldd,newd,DOWNLOAD_KINDS)):
                dstbase.mkdir(mode=0o700,parents=True,exist_ok=True)
                if dstbase.resolve()!=dstbase or srcbase.resolve()!=srcbase:raise WorkspaceError("目录不能使用符号链接")
                for kind in kinds:
                    src,dst=srcbase/kind,dstbase/kind
                    if src.is_symlink() or dst.is_symlink():raise WorkspaceError("数据目录不能使用符号链接")
                    if src.exists() and dst.exists():raise WorkspaceError("旧数据与账号目录同时存在，拒绝覆盖")
                    if src.exists():
                        if not src.is_dir():raise WorkspaceError("旧目录异常")
                        src.rename(dst);moves.append((dst,src))
                    else:dst.mkdir(mode=0o700,exist_ok=True)
            archives_mod.ROOT=newa;db_mod.DOWNLOADS=newd
        except BaseException:
            for dst,src in reversed(moves):dst.rename(src)
            raise
