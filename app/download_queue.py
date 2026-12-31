"""Download queue display and terminal-record cleanup, scoped per workspace."""
import json,os,re,stat
from pathlib import Path,PurePosixPath
from urllib.parse import urlsplit
from . import db
from app import workspaces as registry

TERMINAL={"complete","failed","cancelled"}
KINDS={"files":"文件","photos":"图片","videos":"视频","audios":"音频","texts":"文字（旧）"}

def display_root():
    root=registry.base_paths()[1]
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

def clear_jobs(scope,ids,busy=None):
    if scope not in ("selected","completed","terminal"):raise ValueError("未知清除范围")
    if scope=="selected":
        if not ids or len(ids)>500 or any(not re.fullmatch(r"[0-9a-f]{24}",i) for i in ids):raise ValueError("请选择有效任务")
        ids=list(dict.fromkeys(ids))
        targets=db.rows("SELECT * FROM jobs WHERE id IN ("+",".join("?" for _ in ids)+")",ids)
        missing=len(ids)-len(targets)
    else:
        cond="status='complete'" if scope=="completed" else "status IN ('complete','failed','cancelled')"
        targets=db.rows("SELECT * FROM jobs WHERE "+cond+" ORDER BY created LIMIT 500")
        missing=0
    cleared=partial_bytes=0;skipped=missing
    if not registry.writes_allowed(db.WORKSPACE_ID):raise ValueError("账号目录正在同步，请稍后清除")
    # Engine and web callbacks are serialized on the event loop; a cancelled
    # worker may still be draining, so never clear its active ID.
    for j in targets:
        jid=j["id"];kind=j["kind"]
        if j["status"] not in TERMINAL or jid==busy or not re.fullmatch(r"[0-9a-f]{24}",jid) or kind not in KINDS:
            skipped+=1;continue
        folder=db.DOWNLOADS/kind
        part=folder/(".tg-"+jid+".part")
        try:
            if folder.is_symlink() or (folder.exists() and folder.resolve()!=folder):
                skipped+=1;continue
            try:st=part.lstat()
            except FileNotFoundError:st=None
            if st is not None:
                if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
                    skipped+=1;continue
                part.unlink();partial_bytes+=st.st_size
            with db.conn() as conn:
                conn.execute("BEGIN IMMEDIATE")
                row=conn.execute("SELECT status FROM jobs WHERE id=?",(jid,)).fetchone()
                if not row or row["status"] not in TERMINAL:skipped+=1;continue
                conn.execute("DELETE FROM link_jobs WHERE job_id=?",(jid,))
                conn.execute("DELETE FROM jobs WHERE id=?",(jid,))
            cleared+=1
        except OSError:skipped+=1
    if cleared:db.log("download",f"清除 {cleared} 条任务记录，保留已下载文件")
    remaining=db.rows("SELECT count(*) n FROM jobs WHERE status IN ('complete','failed','cancelled')")[0]["n"]
    return {"cleared":cleared,"skipped":skipped,"partial_bytes":partial_bytes,"remaining":remaining}
