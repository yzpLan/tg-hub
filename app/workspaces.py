"""Persistent workspace registry and safe per-account disk paths.
The main database stays in place for backwards-compatible Web authentication.
Each secondary workspace has its own SQLite DB, session and runtime modules.
"""
import os, re, secrets, sys, unicodedata
from pathlib import Path
from app import db as main_db

PRIMARY="main"
GLOBAL_KEYS=("timezone","archive_default_retention","archive_projection_minutes","max_file_mib","automation_log_retention_days","log_retention_days")
ACTIVE_DOWNLOAD_KINDS=("files","photos","videos","audios")
DOWNLOAD_KINDS=(*ACTIVE_DOWNLOAD_KINDS,"texts")
ARCHIVE_KINDS=("live","history")
MAX_WORKSPACES=12
class WorkspaceError(Exception):pass

def init_registry(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY,label TEXT NOT NULL DEFAULT '',folder TEXT NOT NULL DEFAULT '',user_id TEXT NOT NULL DEFAULT '',username TEXT NOT NULL DEFAULT '',name TEXT NOT NULL DEFAULT '',created TEXT NOT NULL);
    CREATE UNIQUE INDEX IF NOT EXISTS workspace_user_unique ON workspaces(user_id) WHERE user_id!='';
    CREATE TABLE IF NOT EXISTS workspace_bots(bot_id TEXT PRIMARY KEY,workspace TEXT NOT NULL REFERENCES workspaces(id));
    """)
    cols={row["name"] for row in c.execute("PRAGMA table_info(workspaces)")}
    if "state" not in cols:c.execute("ALTER TABLE workspaces ADD COLUMN state TEXT NOT NULL DEFAULT 'active'")
    for key in ("folder_pending","folder_sync_status"):
        if key not in cols:c.execute(f"ALTER TABLE workspaces ADD COLUMN {key} TEXT NOT NULL DEFAULT ''")
    c.execute("INSERT OR IGNORE INTO workspaces(id,created) VALUES(?,?)",(PRIMARY,main_db.utcnow()))
    from app import mcp_store
    mcp_store.init(c)

def rows():
    return main_db.rows("SELECT * FROM workspaces WHERE state!='deleted' ORDER BY CASE id WHEN 'main' THEN 0 ELSE 1 END,created,id")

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
        if c.execute("SELECT count(*) FROM workspaces WHERE state!='deleted'").fetchone()[0]>=MAX_WORKSPACES:raise WorkspaceError("最多支持 12 个 Telegram 工作空间")
        wid=secrets.token_hex(8)
        c.execute("INSERT INTO workspaces(id,label,created) VALUES(?,?,?)",(wid,label,main_db.utcnow()))
    return wid

def rename(wid,label):
    label=label.strip()
    if len(label)>60:raise WorkspaceError("名称最多 60 字")
    if not main_db.write("UPDATE workspaces SET label=? WHERE id=? AND state='active'",(label,wid)):raise WorkspaceError("工作空间不存在")

def safe_display_name(value):
    # Telegram display names are arbitrary Unicode. Retain readable characters,
    # but strip controls and Windows/NAS-incompatible path punctuation.
    value=unicodedata.normalize("NFC",str(value or ""))
    value="".join("_" if ch in '<>:"/\\|?*[]' else ch for ch in value if not unicodedata.category(ch).startswith("C"))
    value=" ".join(value.split()).strip(" .")
    value=value.encode("utf-8")[:100].decode("utf-8",errors="ignore").strip(" .")
    return value or "user"

def identity_folder(identity):
    uid=str(identity["id"])
    if not re.fullmatch(r"[1-9]\d{0,19}",uid):raise WorkspaceError("账号 ID 无效")
    username=identity.get("username","")
    name=username if re.fullmatch(r"[A-Za-z0-9_]{1,32}",username or "") else safe_display_name(identity.get("name",""))
    return f"{name} [{uid}]"

def valid_folder(folder,uid):
    match=re.fullmatch(r"(.+) \[([1-9]\d{0,19})\]",folder)
    return bool(match and match.group(2)==str(uid) and safe_display_name(match.group(1))==match.group(1) and Path(folder).name==folder)

def upgrade_legacy_folder(wid):
    """One-time upgrade of the old 'user [ID]' fallback, before workers start.
    Both directory trees are renamed without touching files; conflicts fail
    closed. If interrupted between mounts, retry can finish the remaining move.
    """
    row=get(wid)
    if not row or not row["user_id"] or row["folder"]!=f'user [{row["user_id"]}]':return
    old=row["folder"]
    new=identity_folder({"id":row["user_id"],"username":row["username"],"name":row["name"]})
    if old==new:return
    if not valid_folder(old,row["user_id"]) or not valid_folder(new,row["user_id"]):raise WorkspaceError("账号目录异常")
    moves=[]
    try:
        for base in base_paths():
            src,dst=checked_path(base,base/old),checked_path(base,base/new)
            if src.exists() and dst.exists():raise WorkspaceError("新旧账号目录同时存在，拒绝覆盖")
            if src.exists():
                if not src.is_dir():raise WorkspaceError("账号目录异常")
                src.rename(dst);moves.append((dst,src))
            elif dst.exists() and not dst.is_dir():raise WorkspaceError("账号目录异常")
        if not main_db.write("UPDATE workspaces SET folder=? WHERE id=? AND folder=? AND user_id=?",(new,wid,old,row["user_id"])):raise WorkspaceError("账号配置已变化")
    except BaseException:
        for dst,src in reversed(moves):dst.rename(src)
        raise

def target_folder(row):
    if not row or not row["user_id"]:return ""
    return identity_folder({"id":row["user_id"],"username":row["username"],"name":row["name"]})

def folder_status(row):
    if not row:return {"folder":"","target":"","message":""}
    return {"folder":row["folder"],"target":target_folder(row),"message":row.get("folder_sync_status",""),"pending":bool(row.get("folder_pending"))}

def _status(wid,message):
    main_db.write("UPDATE workspaces SET folder_sync_status=? WHERE id=? AND folder_sync_status!=?",(message,wid,message))

def _rename_paths(row,new,allow_partial=False):
    old=row["folder"];uid=row["user_id"]
    if old==new or not valid_folder(old,uid) or not valid_folder(new,uid):raise WorkspaceError("账号目录名称异常")
    pairs=[]
    for base in base_paths():
        src,dst=checked_path(base,base/old),checked_path(base,base/new)
        if src.exists() and dst.exists():raise WorkspaceError("新目录已存在，未覆盖任何文件")
        if src.exists() and src.is_dir():pairs.append((src,dst))
        elif allow_partial and not src.exists() and dst.is_dir():pass
        else:raise WorkspaceError("原账号目录缺失或不可用")
    return pairs

def _complete_pending(row):
    """Recoverable two-mount rename. Registry commits only after both moves."""
    new=row.get("folder_pending","")
    if not new:return
    pairs=_rename_paths(row,new,allow_partial=True)
    done=[]
    try:
        for src,dst in pairs:
            src.rename(dst);done.append((src,dst))
        if not main_db.write("UPDATE workspaces SET folder=?,folder_pending='',folder_sync_status='' WHERE id=? AND folder=? AND folder_pending=? AND state='active'",(new,row["id"],row["folder"],new)):
            raise WorkspaceError("账号配置在改名期间发生变化")
    except BaseException:
        for src,dst in reversed(done):
            if not src.exists() and dst.is_dir():dst.rename(src)
        raise

def recover_pending(wid):
    # Called before any file worker starts, even following a process crash.
    row=get(wid)
    if row and row.get("folder_pending"):_complete_pending(row)

def writes_allowed(wid):
    row=get(wid)
    return bool(not row or not row.get("folder_pending"))

def sync_folder(wid,db_mod,archives_mod,busy=False):
    """Update the two roots without moving/copying individual files.
    Caller runs on the event loop, so a new download cannot begin between the
    busy check and the synchronous rename. File workers use the archive lock.
    """
    row=get(wid)
    if not row or row["state"]!="active" or not row["folder"]:return folder_status(row)
    desired=target_folder(row)
    if desired==row["folder"] and not row.get("folder_pending"):
        if row.get("folder_sync_status"):_status(wid,"")
        return folder_status(get(wid))
    if busy:
        _status(wid,"等待当前下载完成后同步目录")
        return folder_status(get(wid))
    if not archives_mod.LOCK.acquire(blocking=False):
        _status(wid,"等待当前归档文件写入完成")
        return folder_status(get(wid))
    try:
        row=get(wid)
        if row.get("folder_pending"):
            _complete_pending(row)
        else:
            _rename_paths(row,desired)
            if not main_db.write("UPDATE workspaces SET folder_pending=? WHERE id=? AND folder=? AND state='active' AND folder_pending=''",(desired,wid,row["folder"])):
                raise WorkspaceError("账号配置发生变化，请稍后重试")
            row=get(wid)
            _complete_pending(row)
        latest=get(wid)
        ar,dr=base_paths()
        archives_mod.ROOT=ar/latest["folder"];db_mod.DOWNLOADS=dr/latest["folder"]
        return folder_status(latest)
    except (OSError,WorkspaceError) as ex:
        latest=get(wid)
        # Clear the journal only if both OLD roots are intact. If a crash or
        # rollback left half a migration, keep the journal and block file writes.
        ar,dr=base_paths()
        old=row["folder"]
        if latest and latest.get("folder_pending") and all((base/old).is_dir() and (base/old).resolve()==base/old for base in (ar,dr)):
            main_db.write("UPDATE workspaces SET folder_pending='' WHERE id=? AND folder=?",(wid,old))
        message=str(ex) if isinstance(ex,WorkspaceError) else "目录改名失败，请检查挂载路径和权限"
        if get(wid).get("folder_pending"):message="目录改名尚未完成，已暂停文件写入："+message
        _status(wid,message)
        return folder_status(get(wid))
    finally:archives_mod.LOCK.release()

def claim_user(wid,identity):
    uid=str(identity["id"]); folder=identity_folder(identity)
    with main_db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT * FROM workspaces WHERE id=?",(wid,)).fetchone()
        if not row or row["state"]!="active":raise WorkspaceError("工作空间不存在或已删除")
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

_legacy_archive=Path(os.getenv("TG_HUB_DATA","/data"))/"archives"
_default_archive=_legacy_archive if _legacy_archive.is_dir() else Path("/archives")

def base_paths():
    # New installations use the mounted archive root without extra environment
    # variables. Older installations that never configured a mount still use
    # their existing /data/archives; an explicit value always takes precedence.
    return Path(os.getenv("TG_HUB_ARCHIVES",str(_default_archive))),Path(os.getenv("TG_HUB_DOWNLOADS","/downloads"))

def locations(wid):
    a,d=base_paths()
    if wid==PRIMARY:return a,d
    return a/".pending"/wid,d/".pending"/wid

def prune_empty_pending(wid):
    """Only remove empty TG Hub staging directories, never files or unknown trees."""
    if wid==PRIMARY or not re.fullmatch(r"[0-9a-f]{16}",wid):return
    for base,kinds in zip(base_paths(),(ARCHIVE_KINDS,DOWNLOAD_KINDS)):
        parent=base/".pending";slot=parent/wid
        for p in (*(slot/k for k in kinds),slot,parent):
            try:
                if p.is_symlink() or p.resolve()!=p:continue
                p.rmdir()
            except OSError:pass

def prune_empty_legacy_texts(root):
    """Legacy text downloads stay available; only remove an empty category."""
    p=root/"texts"
    try:
        if not p.is_symlink() and p.resolve()==p:p.rmdir()
    except OSError:pass

def move_storage(wid,db_mod,archives_mod):
    """Complete an idempotent migration before the bound account may run.
    Move only known TG Hub directories; never overwrite another destination.
    Root DB paths and relative record paths remain unchanged. On error restore
    moves performed in this attempt; a crash resumes on next startup.
    """
    row=get(wid)
    if not row or not row["folder"]:
        prune_empty_pending(wid)
        return
    expected=row["folder"]
    if not valid_folder(expected,row["user_id"]):raise WorkspaceError("工作空间目录异常")
    olda,oldd=locations(wid)
    ar,dr=base_paths()
    newa,newd=ar/expected,dr/expected
    with archives_mod.LOCK:
        if archives_mod.ROOT==newa and db_mod.DOWNLOADS==newd:
            prune_empty_legacy_texts(newd)
            prune_empty_pending(wid)
            return
        moves=[]
        try:
            for srcbase,dstbase,kinds in ((olda,newa,ARCHIVE_KINDS),(oldd,newd,DOWNLOAD_KINDS)):
                dstbase.mkdir(mode=0o700,parents=True,exist_ok=True)
                if dstbase.resolve()!=dstbase or srcbase.resolve()!=srcbase:raise WorkspaceError("目录不能使用符号链接")
                for kind in kinds:
                    src,dst=srcbase/kind,dstbase/kind
                    if src.is_symlink() or dst.is_symlink():raise WorkspaceError("数据目录不能使用符号链接")
                    if kind=="texts":
                        prune_empty_legacy_texts(srcbase);prune_empty_legacy_texts(dstbase)
                    if src.exists() and dst.exists():raise WorkspaceError("旧数据与账号目录同时存在，拒绝覆盖")
                    if src.exists():
                        if not src.is_dir():raise WorkspaceError("旧目录异常")
                        src.rename(dst);moves.append((dst,src))
                    elif kind!="texts":dst.mkdir(mode=0o700,exist_ok=True)
            archives_mod.ROOT=newa;db_mod.DOWNLOADS=newd
            prune_empty_legacy_texts(newd)
            prune_empty_pending(wid)
        except BaseException:
            for dst,src in reversed(moves):dst.rename(src)
            raise

def begin_delete(wid):
    with main_db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT * FROM workspaces WHERE id=? AND state!='deleted'",(wid,)).fetchone()
        if not row:raise WorkspaceError("工作空间不存在")
        if row["folder_pending"]:raise WorkspaceError("账号目录改名尚未完成，请先解决目录冲突")
        if row["state"]=="active" and c.execute("SELECT count(*) FROM workspaces WHERE state='active'").fetchone()[0]<=1:
            raise WorkspaceError("至少保留一个工作空间，请先添加另一个账号")
        c.execute("UPDATE workspaces SET state='deleting' WHERE id=?",(wid,))
        return dict(row)

def cancel_delete(wid):
    main_db.write("UPDATE workspaces SET state='active' WHERE id=? AND state='deleting'",(wid,))

def finish_delete(wid):
    with main_db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute("DELETE FROM workspace_bots WHERE workspace=?",(wid,))
        from app import mcp_store
        mcp_store.purge(c,wid)
        if wid==PRIMARY:
            c.execute("UPDATE workspaces SET state='deleted',label='',folder='',user_id='',username='',name='',folder_pending='',folder_sync_status='' WHERE id=?",(wid,))
        else:c.execute("DELETE FROM workspaces WHERE id=? AND state='deleting'",(wid,))

def checked_path(base,path):
    if base.resolve()!=base or path.resolve()!=path or path==base or not path.is_relative_to(base):
        raise WorkspaceError("数据路径异常，拒绝操作")
    return path

def purge(row,delete_downloads):
    """Erase only the explicitly selected, stopped account. Keep Web auth.
    Failed deletions stay stopped and visible for authenticated retry.
    """
    import shutil
    wid=row["id"];folder=row["folder"]
    ar,dr=base_paths();olda,oldd=locations(wid)
    if wid!=PRIMARY and not re.fullmatch(r"[0-9a-f]{16}",wid):raise WorkspaceError("无效工作空间")
    if folder and not valid_folder(folder,row["user_id"]):raise WorkspaceError("无效账号目录")
    def remove(base,p):
        checked_path(base,p)
        if p.exists():
            if not p.is_dir():raise WorkspaceError("数据目录异常")
            shutil.rmtree(p)
    def retain(base,p,suffix=None):
        checked_path(base,p)
        if not p.exists():return
        if not p.is_dir():raise WorkspaceError("下载目录异常")
        if not any(p.iterdir()):p.rmdir();return
        target=base/"已保留下载"/((folder or "未登录")+" ["+wid+"]")
        if suffix:target=target/suffix
        checked_path(base,target);target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if target.exists():raise WorkspaceError("保留下载目录已存在，拒绝覆盖")
        p.rename(target)
    if folder:
        remove(ar,ar/folder)
        if delete_downloads:remove(dr,dr/folder)
        else:retain(dr,dr/folder)
    if wid==PRIMARY:
        for kind in ARCHIVE_KINDS:remove(ar,ar/kind)
        for kind in DOWNLOAD_KINDS:
            if delete_downloads:remove(dr,dr/kind)
            else:retain(dr,dr/kind,kind)
        names=("sources","messages","jobs","rules","schedules","dispatch","events","recent_activity","dialog_cache","archive_folders","archive_records","archive_dirty","archive_file_stats","archive_hidden","archive_suppressed","archive_tasks")
        keep=(*GLOBAL_KEYS,"admin_username","admin_avatar","password_hash","password_is_default")
        with main_db.conn() as c:
            c.execute("PRAGMA secure_delete=ON")
            c.execute("BEGIN IMMEDIATE")
            existing={x["name"] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for name in names:
                if name in existing:c.execute("DELETE FROM "+name)
            c.execute("DELETE FROM settings WHERE key NOT IN ("+",".join("?" for _ in keep)+")",keep)
        for p in main_db.DATA.iterdir():
            if re.fullmatch(r"(?:user|bot-[0-9]+)\.session(?:-journal|-wal|-shm)?",p.name):
                if p.is_symlink() or not p.is_file():raise WorkspaceError("登录会话路径异常")
                p.unlink()
        backup=main_db.DATA/".migrations"/"alpha13-before-workspaces.sqlite3"
        if backup.is_file() and not backup.is_symlink():backup.unlink()
        main_db.init(storage=False)
    else:
        remove(ar,olda)
        if delete_downloads:remove(dr,oldd)
        else:retain(dr,oldd,"未登录下载")
        remove(main_db.DATA,main_db.DATA/"accounts"/wid)
    prune_empty_pending(wid)
    finish_delete(wid)
