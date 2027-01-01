"""One ASGI entrypoint; independent runtime and request scope per workspace."""
import asyncio, importlib, re, sys, time, types
from contextlib import AsyncExitStack
from pathlib import Path
from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from . import web as primary, workspaces as registry, db

instances={}
contexts={}
errors={}
inflight={}
deleting=set()
delete_attempts={}
startup_lock=asyncio.Lock()

async def launch(wid):
    if wid in instances:return
    if wid=="main":module=primary
    else:
        if not re.fullmatch(r"[0-9a-f]{16}",wid):raise RuntimeError("workspace id")
        name="_tghub_workspace_"+wid
        pkg=types.ModuleType(name);pkg.__path__=[str(Path(__file__).parent)];pkg.__package__=name;pkg.WORKSPACE_ID=wid
        sys.modules[name]=pkg
        module=importlib.import_module(name+".web")
    context=AsyncExitStack()
    await context.enter_async_context(module.life(module.app))
    contexts[wid]=context;instances[wid]=module;errors.pop(wid,None)

async def stop(wid):
    context=contexts.pop(wid,None);module=instances.pop(wid,None)
    if context:await context.aclose()
    return module

class WorkspaceInput(BaseModel):
    label:str=Field(default="",max_length=60)
class WorkspaceDelete(BaseModel):
    password:str=Field(min_length=1,max_length=4096)
    delete_downloads:bool=False

@primary.app.get("/api/workspaces")
async def list_workspaces(csrf=Depends(primary.auth)):
    return [{"id":r["id"],"label":r["label"],"username":r["username"],"name":r["name"],"user_id":r["user_id"],"folder":r["folder"],"folder_sync":registry.folder_status(r),"state":r["state"],
             "status":"删除处理中" if r["id"] in deleting else "删除未完成" if r["state"]=="deleting" else instances[r["id"]].engine.user_status if r["id"] in instances else "启动异常"} for r in registry.rows()]

@primary.app.post("/api/workspaces")
async def create_workspace(body:WorkspaceInput,csrf=Depends(primary.auth)):
    async with startup_lock:
        try:wid=registry.create(body.label)
        except registry.WorkspaceError as ex:raise HTTPException(400,str(ex))
        try:await launch(wid)
        except Exception as ex:
            errors[wid]=type(ex).__name__
            raise HTTPException(503,"工作空间已创建，但初始化失败，请检查目录权限并重启服务")
    return {"id":wid}

@primary.app.post("/api/workspaces/{wid}/rename")
async def rename_workspace(wid:str,body:WorkspaceInput,csrf=Depends(primary.auth)):
    try:registry.rename(wid,body.label)
    except registry.WorkspaceError as ex:raise HTTPException(400,str(ex))
    return {"ok":True}

@primary.app.post("/api/workspaces/{wid}/delete")
async def delete_workspace(wid:str,body:WorkspaceDelete,request:Request,csrf=Depends(primary.auth)):
    addr=request.client.host;now=time.monotonic()
    recent=[t for t in delete_attempts.get(addr,[]) if now-t<300]
    if len(recent)>=5:raise HTTPException(429,"密码错误次数过多，请五分钟后重试")
    cred=db.admin_credentials()
    ok=await asyncio.to_thread(db.verify_password,body.password,cred["password_hash"])
    if not ok or cred!=db.admin_credentials():
        delete_attempts[addr]=recent+[now];raise HTTPException(403,"管理员密码错误或已改变")
    delete_attempts.pop(addr,None)
    async with startup_lock:
        # Recheck login and password hash after waiting for another management operation.
        if cred!=db.admin_credentials() or not db.session(request.cookies.get("tghub_session","")):raise HTTPException(401,"请重新登录")
        try:row=registry.begin_delete(wid)
        except registry.WorkspaceError as ex:raise HTTPException(400,str(ex))
        deleting.add(wid)
        try:
            for _ in range(100):
                if not inflight.get(wid):break
                await asyncio.sleep(.1)
            else:
                if row["state"]=="active":registry.cancel_delete(wid)
                raise HTTPException(409,"该工作空间有操作正在执行，请稍后再试")
            module=await stop(wid)
            if module:
                def purge_locked():
                    with module.archive_store.LOCK:registry.purge(row,body.delete_downloads)
                await asyncio.to_thread(purge_locked)
            else:await asyncio.to_thread(registry.purge,row,body.delete_downloads)
            errors.pop(wid,None)
        except HTTPException:raise
        except Exception:
            errors[wid]="purge_failed"
            raise HTTPException(500,"删除尚未完成。该账号已停止运行，请检查目录权限后重试")
        finally:deleting.discard(wid)
    return {"ok":True,"remaining":[r["id"] for r in registry.rows() if r["state"]=="active"]}

GLOBAL=("/api/login","/api/logout","/api/session","/api/admin/profile","/api/workspaces")
def global_route(path):
    return any(path==g or path.startswith(g+"/") for g in GLOBAL)

async def app(scope,receive,send):
    if scope["type"]=="lifespan":
        event=await receive()
        if event["type"]!="lifespan.startup":return
        try:
            row=registry.get("main")
            if not row or "state" not in row or row["state"]=="active":await launch("main")
            else:db.init(storage=False)
            for row in registry.rows():
                wid=row["id"]
                if wid=="main" or row["state"]!="active":continue
                try:await launch(wid)
                except Exception as ex:errors[wid]=type(ex).__name__
            await send({"type":"lifespan.startup.complete"})
        except BaseException:
            await send({"type":"lifespan.startup.failed","message":"Workspace initialization failed"})
            raise
        try:event=await receive()
        finally:
            for wid in list(contexts)[::-1]:await stop(wid)
        if event["type"]=="lifespan.shutdown":await send({"type":"lifespan.shutdown.complete"})
        return
    path=scope.get("path","")
    if path in ("/mcp","/mcp/"):
        from app import mcp_service
        await mcp_service.handle(scope,receive,send,instances,inflight,deleting,primary);return
    wid="main"
    if path.startswith("/w/"):
        match=re.fullmatch(r"/w/([^/]+)(/api(?:/.*)?)",path)
        if not match:
            await JSONResponse({"detail":"无效的工作空间"},status_code=404)(scope,receive,send);return
        wid,path=match.groups()
        scope={**scope,"path":path,"raw_path":path.encode("utf-8")}
    if global_route(path) or not path.startswith("/api/"):
        await primary.app(scope,receive,send);return
    if wid not in instances or wid in deleting:
        await JSONResponse({"detail":"工作空间不存在、已删除或未启动"},status_code=404 if wid not in errors else 503)(scope,receive,send);return
    inflight[wid]=inflight.get(wid,0)+1
    try:await instances[wid].app(scope,receive,send)
    finally:
        inflight[wid]-=1
        if not inflight[wid]:inflight.pop(wid,None)
