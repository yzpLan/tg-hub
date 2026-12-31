"""Unified public HTTP file downloads. No URLs or tokens in logs."""
import asyncio, re, shutil, threading, time
from pathlib import Path
from urllib.parse import urlsplit
from . import db, link_download, download_queue

class LinkTaskError(Exception):pass
class Interrupted(Exception):pass

FILE_KINDS={"files","photos","videos","audios"}

def extract_links(text):
    # Telegram captions/bare links; do not treat arbitrary chat text as a file.
    found=re.findall(r"(?:https?://|magnet:\?)[^\s<>\"']+",text or "",re.I)
    return list(dict.fromkeys(x.rstrip("，。；、！？") for x in found))[:11]

def engine_state():
    return {"telegram":True,"http":True}

def max_bytes():
    return int(db.settings()["max_file_mib"])*1024**2

async def preview(url):
    from .engine import safe_name
    if len(url)>4096:raise LinkTaskError("链接过长")
    try:scheme=urlsplit(url).scheme.lower()
    except ValueError:raise LinkTaskError("链接格式错误")
    if scheme not in ("http","https"):raise LinkTaskError("请输入 HTTP/HTTPS 文件链接，不支持磁力等协议")
    info=await asyncio.to_thread(link_download.probe,url,max_bytes=max_bytes())
    if info.get("kind") not in FILE_KINDS:raise LinkTaskError("不支持此文件类型")
    info["name"]=safe_name(info["name"]);info["engine"]="http"
    return {"title":"网络文件","mid":0,"items":[{k:info[k] for k in ("kind","name","size")}],"external":info}

def current(jid):
    r=db.rows("SELECT * FROM jobs WHERE id=?",(jid,))
    if not r:raise Interrupted()
    return r[0]

async def notify(engine,owner,text):
    if owner and engine.bot_status=="已连接" and owner in db.settings()["allowed_ids"]:
        try:await engine.bot.send_message(owner,text,parse_mode=None,link_preview=False)
        except Exception:pass

async def run_http(engine,j):
    from .engine import digest, publish, safe_name
    jid=j["id"];entry=db.link_job(jid)
    stop=threading.Event();worker=None
    try:
        if not entry:raise LinkTaskError("链接任务信息缺失，请重新提交")
        info=entry["info"];kind=info["kind"]
        if kind not in FILE_KINDS:raise LinkTaskError("不支持此文件类型")
        folder=db.DOWNLOADS/kind
        if folder.resolve()!=folder or not folder.is_dir():raise LinkTaskError("目标目录异常")
        part=folder/(".tg-"+jid+".part")
        size=int(info["size"] or 0);limit=max_bytes()
        if size>limit:raise LinkTaskError("超过文件大小限制")
        if size and shutil.disk_usage(folder).free<max(0,size-(part.stat().st_size if part.is_file() else 0))+64*1024**2:raise LinkTaskError("磁盘剩余空间不足")
        last=[0.]
        def progress(done,total):
            if stop.is_set() or current(jid)["status"]!="running":raise Interrupted()
            now=time.monotonic()
            if now-last[0]>=.35 or done==total:
                db.set_job(jid,bytes=done,total=total);last[0]=now
        worker=asyncio.create_task(asyncio.to_thread(link_download.download,info,part,max_bytes=limit,progress=progress))
        try:actual=await asyncio.shield(worker)
        except asyncio.CancelledError:
            stop.set()
            await asyncio.gather(worker,return_exceptions=True)
            raise
        if current(jid)["status"]!="running":raise Interrupted()
        sha=await asyncio.to_thread(digest,part)
        # No await between the status check and publication; reject a pause
        # that arrived during verification before final file is published.
        if db.write("UPDATE jobs SET status='finalizing',updated=? WHERE id=? AND status='running'",(db.utcnow(),jid))!=1:raise Interrupted()
        dest=await asyncio.to_thread(publish,part,folder,safe_name(info["name"]),sha)
        db.set_job(jid,status="complete",bytes=actual,total=actual,path=str(dest.relative_to(db.DOWNLOADS)),sha256=sha,error="")
        db.log("download","网络文件已保存")
        await notify(engine,entry["owner"],"✅ 下载完成\n"+dest.name+"\n位置："+download_queue.display_path(str(dest.relative_to(db.DOWNLOADS))))
    except Interrupted:pass
    except asyncio.CancelledError:raise
    except Exception as ex:
        detail=str(ex) if isinstance(ex,(LinkTaskError,link_download.LinkDownloadError)) else "下载失败："+type(ex).__name__
        if current(jid)["status"] in ("running","finalizing"):db.set_job(jid,status="failed",error=detail)
        db.log("download","网络文件下载失败","warning")
        if entry:await notify(engine,entry["owner"],"下载失败："+detail)
