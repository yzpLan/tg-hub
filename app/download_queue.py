"""Download queue display and terminal-record cleanup, scoped per workspace."""
import json,os,re,stat,hashlib
from pathlib import Path,PurePosixPath
from urllib.parse import urlsplit
from . import db
from app import workspaces as registry

TERMINAL={"complete","failed","cancelled"}
KINDS={"files":"文件","photos":"图片","videos":"视频","audios":"音频","texts":"文字（旧）"}

STATUS_LABELS={"queued":"待下载","running":"下载中","finalizing":"校验中","paused":"已暂停","complete":"已完成","failed":"失败","cancelled":"已取消"}

def file_size(value, unknown=False):
    from .engine import size_label
    n=int(value or 0)
    return size_label(n) if n>0 else ("大小未知" if unknown else "0 B")

def job_log_label(row, link_info=None):
    # Lazy import keeps the queue/engine boundary acyclic during startup.
    from .engine import diagnostic_label
    j=dict(row);account=j.get("account");kind=KINDS.get(j.get("kind"),"未知类型")
    source={"user":"Telegram 个人账号","bot":"Telegram 机器人","link":"网络文件"}.get(account,"未知来源")
    if account=="user":
        source+=" · 会话 "+diagnostic_label(j.get("peer"),45)+" · 消息 #"+str(int(j.get("mid") or 0))
    elif account=="bot":
        source+=" · 机器人消息 #"+str(int(j.get("mid") or 0))
    elif account=="link":
        try:
            if link_info is None:
                entry=db.link_job(j.get("id",""));link_info=entry["info"] if entry else {}
            host=urlsplit(link_info.get("url","")).hostname
            if host:source+=" · 域名 "+diagnostic_label(host,120)
        except (TypeError,ValueError,KeyError,AttributeError):pass
    name=diagnostic_label(j.get("name") or "附件",160)
    return f"下载任务「{name}」({diagnostic_label(j.get('id'),40)}) · {source} · 类型 {kind}"

def job_log_submission(row,via):
    j=dict(row)
    db.log("download",job_log_label(j)+" · "+via+"提交 · "+file_size(j.get("total"),True)
           +" · 队列状态 "+STATUS_LABELS.get(j.get("status"),"未知"))

def display_root():
    root=registry.download_root()
    configured=os.getenv("TG_HUB_DOWNLOAD_DISPLAY_ROOT","").strip()
    try:relative=db.DOWNLOADS.relative_to(root)
    except ValueError:return str(db.DOWNLOADS),"容器内路径"
    if configured:return str(Path(configured)/relative),"宿主机保存位置"
    return str(db.DOWNLOADS),"容器内路径"

def display_path(relative=""):
    root,_=display_root()
    if not relative:return root
    p=PurePosixPath(str(relative))
    if p.is_absolute() or ".." in p.parts or not p.parts:return root
    return str(Path(root).joinpath(*p.parts))

def info(busy=None):
    counts={r["status"]:r["n"] for r in db.rows("SELECT status,COUNT(*) n FROM jobs GROUP BY status")}
    root,label=display_root()
    return {"directory":root,"directory_label":label,"counts":counts,"total":sum(counts.values()),"clearable":sum(counts.get(k,0) for k in TERMINAL),"busy":busy or ""}

def job_filter(status):
    condition="";args=()
    if status=="pending":condition=" WHERE j.status IN ('queued','running','finalizing','paused')"
    elif status=="running":condition=" WHERE j.status IN ('running','finalizing')"
    elif status:condition=" WHERE j.status=?";args=(status,)
    return condition,args

def page_jobs(status="",busy=None,page=1,page_size=20,*,max_page_size=200):
    page_size=max(1,min(max_page_size,int(page_size)))
    condition,args=job_filter(status)
    total=db.rows("SELECT COUNT(*) n FROM jobs j"+condition,args)[0]["n"]
    pages=max(1,(total+page_size-1)//page_size)
    page=max(1,min(pages,int(page)))
    rows=db.rows("SELECT j.*, l.info AS link_info, s.title AS source_title FROM jobs j LEFT JOIN link_jobs l ON l.job_id=j.id LEFT JOIN sources s ON j.account='user' AND s.chat=j.peer"+condition+" ORDER BY j.created DESC,j.id DESC LIMIT ? OFFSET ?",(*args,page_size,(page-1)*page_size))
    for j in rows:
        link=j.pop("link_info",None);title=j.pop("source_title",None)
        name={"bot":"Telegram 机器人","user":"Telegram 消息","link":"网络文件"}.get(j["account"],"未知来源")
        if j["account"]=="link" and link:
            try:
                host=urlsplit(json.loads(link)["url"]).hostname
                if host:name+=" · "+host
            except (ValueError,TypeError,KeyError):pass
        if j["account"]=="user" and title:name+=" · "+title
        j["source_label"]=name
        j["kind_label"]=KINDS.get(j["kind"],j["kind"])
        j["directory"]=display_path(j["kind"] if j["kind"] in KINDS else "")
        j["display_path"]=display_path(j["path"]) if j["path"] else ""
        j["file_state"]=db.saved_file_state(j)
        j["clearable"]=j["status"] in TERMINAL and j["id"]!=busy
    return {"items":rows,"total":total,"page":page,"page_size":page_size,"pages":pages}

def list_jobs(status="",busy=None):
    return page_jobs(status,busy,1,500,max_page_size=500)["items"]

def _expected_workspace_root():
    """Require the in-memory download root to match its registered workspace."""
    row=registry.get(db.WORKSPACE_ID)
    if not row or row["state"]!="active" or row.get("folder_pending"):
        raise ValueError("账号目录当前不可操作，请稍后清除")
    folder=row.get("folder")
    if folder:
        if not registry.valid_folder(folder,row["user_id"]):
            raise ValueError("账号目录异常，拒绝清除")
        expected=registry.download_root()/folder
    else:
        expected=registry.download_location(db.WORKSPACE_ID)
    root=db.DOWNLOADS
    if root!=expected or not root.is_absolute() or ".." in root.parts or root==Path("/"):
        raise ValueError("账号下载目录异常，拒绝清除")
    return root

def _open_directory(path):
    # Walk each component from / using dir_fd + O_NOFOLLOW. A symlink in
    # any ancestor is rejected, not resolved.
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
    fd=os.open("/",flags)
    try:
        for component in path.parts[1:]:
            nxt=os.open(component,flags,dir_fd=fd)
            os.close(fd);fd=nxt
        return fd
    except BaseException:
        os.close(fd);raise

def _open_category(rootfd,kind):
    if kind not in KINDS:raise ValueError("下载类型无效")
    if rootfd is None:raise FileNotFoundError()
    return os.open(kind,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=rootfd)

def _matches_directory(root,kind,fd):
    # Re-check the visible path before unlinking, guarding a concurrent
    # rename/replacement of a directory by a NAS-side process.
    other=None;ancestor=None
    try:
        ancestor=_open_directory(root)
        other=_open_category(ancestor,kind)
        a,b=os.fstat(fd),os.fstat(other)
        return (a.st_dev,a.st_ino)==(b.st_dev,b.st_ino)
    except OSError:return False
    finally:
        if other is not None:os.close(other)
        if ancestor is not None:os.close(ancestor)

def _signature(st):
    return (st.st_dev,st.st_ino,st.st_mode,st.st_nlink,st.st_size,st.st_mtime_ns,st.st_ctime_ns)

def _clean_partial(root,rootfd,jid,kind):
    fd=None
    try:
        fd=_open_category(rootfd,kind)
        name=".tg-"+jid+".part"
        st=os.stat(name,dir_fd=fd,follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
            raise ValueError("临时文件异常")
        if not _matches_directory(root,kind,fd) or _signature(os.stat(name,dir_fd=fd,follow_symlinks=False))!=_signature(st):
            raise ValueError("临时文件已变化")
        os.unlink(name,dir_fd=fd)
        return st.st_size
    except FileNotFoundError:return 0
    finally:
        if fd is not None:os.close(fd)

def _reference_path(value):
    # Preserve references even from older non-canonical records; normalize
    # harmless '.'/double-slash components only for dedup detection.
    if not isinstance(value,str) or not value:return None
    p=PurePosixPath(value)
    if p.is_absolute() or len(p.parts)!=2 or ".." in p.parts or p.parts[0] not in KINDS:return None
    return p.as_posix()

def _saved_path(j):
    value=j["path"]
    canonical=_reference_path(value)
    if canonical!=value or not canonical:return None
    kind,name=canonical.split("/",1)
    if kind!=j["kind"] or name.startswith(".") or re.search(r'[\x00-\x1f\x7f\\<>:"|?*]',name):return None
    return canonical

def _saved_identity(j):
    size=j["bytes"];sha=j["sha256"]
    # Every successful writer records both exact file size and full SHA256.
    # Never guess identity from a filename or size alone for a legacy record.
    if type(size) is not int or size<0 or j["total"]!=size or not isinstance(sha,str) or not re.fullmatch(r"[0-9a-fA-F]{64}",sha):
        return None
    return size,sha.lower()

def _delete_saved(root,rootfd,relative,jobs):
    kind,name=relative.split("/",1)
    identities={_saved_identity(j) for j in jobs}
    fd=handle=None
    try:
        fd=_open_category(rootfd,kind)
        st=os.stat(name,dir_fd=fd,follow_symlinks=False)
        if len(identities)!=1 or None in identities:return "skipped_files"
        size,sha=next(iter(identities))
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size!=size:return "skipped_files"
        # O_NONBLOCK avoids opening a FIFO if it replaced the file between
        # stat/open. O_NOFOLLOW prevents a late symlink replacement.
        handle=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=fd)
        initial=os.fstat(handle)
        if _signature(initial)!=_signature(st) or not stat.S_ISREG(initial.st_mode):return "skipped_files"
        h=hashlib.sha256();read=0
        while True:
            chunk=os.read(handle,1024*1024)
            if not chunk:break
            read+=len(chunk)
            if read>size:return "skipped_files"
            h.update(chunk)
        if read!=size or h.hexdigest()!=sha or _signature(os.fstat(handle))!=_signature(initial):return "skipped_files"
        if not _matches_directory(root,kind,fd) or _signature(os.stat(name,dir_fd=fd,follow_symlinks=False))!=_signature(initial):
            return "skipped_files"
        os.unlink(name,dir_fd=fd)
        return "deleted_files"
    except FileNotFoundError:return "missing_files"
    except (OSError,ValueError):return "skipped_files"
    finally:
        if handle is not None:os.close(handle)
        if fd is not None:os.close(fd)

def clear_jobs(scope,ids,busy=None,delete_files=False):
    if scope not in ("selected","completed","terminal"):raise ValueError("未知清除范围")
    if scope=="selected":
        if not ids or len(ids)>500 or any(not isinstance(i,str) or not re.fullmatch(r"[0-9a-f]{24}",i) for i in ids):raise ValueError("请选择有效任务")
        ids=list(dict.fromkeys(ids))
    if type(delete_files) is not bool:raise ValueError("无效的文件清除选项")
    if not registry.writes_allowed(db.WORKSPACE_ID):raise ValueError("账号目录正在同步，请稍后清除")
    root=_expected_workspace_root()
    counts={"deleted_files":0,"missing_files":0,"retained_shared":0,"skipped_files":0}
    cleared=partial_bytes=skipped=0
    rootfd=None
    try:
        # Explicit removal cannot race the asynchronous publish/dedup worker
        # (even a cancelled ID may still be draining its worker). Keep the
        # call serialized on the workspace's event loop.
        if delete_files and busy:raise ValueError("当前有下载任务正在处理，请暂停或等待完成后再删除文件")
        try:rootfd=_open_directory(root)
        except FileNotFoundError:
            if delete_files:raise ValueError("账号下载目录不可用，未清除文件或记录") from None
        except OSError:raise ValueError("账号下载目录异常，拒绝清除") from None
        with db.conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if delete_files and conn.execute("SELECT 1 FROM jobs WHERE status IN ('running','finalizing') LIMIT 1").fetchone():
                raise ValueError("当前有下载任务正在处理，请暂停或等待完成后再删除文件")
            if scope=="selected":
                targets=conn.execute("SELECT * FROM jobs WHERE id IN ("+",".join("?" for _ in ids)+")",ids).fetchall()
                skipped=len(ids)-len(targets)
            else:
                cond="status='complete'" if scope=="completed" else "status IN ('complete','failed','cancelled')"
                targets=conn.execute("SELECT * FROM jobs WHERE "+cond+" ORDER BY created LIMIT 500").fetchall()
            ready=[]
            for j in targets:
                jid=j["id"];kind=j["kind"]
                if j["status"] not in TERMINAL or jid==busy or not re.fullmatch(r"[0-9a-f]{24}",jid) or kind not in KINDS:
                    skipped+=1;continue
                try:partial_bytes+=_clean_partial(root,rootfd,jid,kind)
                except (OSError,ValueError):skipped+=1;continue
                ready.append(j)
            outcomes={}
            if delete_files:
                selected={j["id"] for j in ready}
                refs={}
                for j in conn.execute("SELECT id,path FROM jobs WHERE path!=''"):
                    key=_reference_path(j["path"])
                    if key:refs.setdefault(key,set()).add(j["id"])
                groups={};invalid={}
                for j in ready:
                    if j["status"]!="complete":continue
                    path=_saved_path(j)
                    if path:groups.setdefault(path,[]).append(j)
                    else:
                        key=_reference_path(j["path"])
                        if key:invalid[key]=True
                        else:counts["skipped_files"]+=1
                for key in set(groups)|set(invalid):
                    if refs.get(key,set())-selected:
                        outcome="retained_shared"
                    elif key in invalid:
                        outcome="skipped_files"
                    else:
                        outcome=_delete_saved(root,rootfd,key,groups[key])
                    counts[outcome]+=1;outcomes[key]=outcome
            details=[]
            outcome_labels={"deleted_files":"已删除保存文件","missing_files":"保存文件已不存在","retained_shared":"其他任务仍引用，保留文件","skipped_files":"无法安全核验，保留文件"}
            for j in ready:
                row=dict(j);info={}
                if row["account"]=="link":
                    link=conn.execute("SELECT info FROM link_jobs WHERE job_id=?",(row["id"],)).fetchone()
                    try:info=json.loads(link[0]) if link else {}
                    except (ValueError,TypeError):pass
                if not delete_files:effect="保留已下载文件"
                elif row["status"]!="complete":effect="未完成任务，无已保存文件删除"
                else:effect=outcome_labels.get(outcomes.get(_reference_path(row["path"])),"无法安全核验，保留文件")
                details.append(job_log_label(row,info)+" · 清除任务记录 · 原状态 "+STATUS_LABELS.get(row["status"],"未知")+" · "+effect)
                conn.execute("DELETE FROM link_jobs WHERE job_id=?",(j["id"],))
                conn.execute("DELETE FROM jobs WHERE id=?",(j["id"],))
            cleared=len(ready)
    finally:
        if rootfd is not None:os.close(rootfd)
    if cleared:
        if len(details)>1 and delete_files:
            db.log("download",f"清除 {cleared} 条任务记录，删除 {counts['deleted_files']} 个文件，保留共享 {counts['retained_shared']} 个，缺失 {counts['missing_files']} 个，未安全核验 {counts['skipped_files']} 个")
        elif len(details)>1:db.log("download",f"批量清除 {cleared} 条任务记录，保留已下载文件")
        for detail in details:db.log("download",detail)
    remaining=db.rows("SELECT count(*) n FROM jobs WHERE status IN ('complete','failed','cancelled')")[0]["n"]
    return {"cleared":cleared,"skipped":skipped,"partial_bytes":partial_bytes,"remaining":remaining,**counts}
