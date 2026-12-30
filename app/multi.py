"""One ASGI entrypoint; independently initialized packages per workspace.
Workspace routing is explicit in the URL, never a mutable server-wide selection.
Existing endpoints remain primary-account compatible.
"""
import asyncio, importlib, re, sys, types
from contextlib import AsyncExitStack
from pathlib import Path
from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from . import web as primary, workspaces as registry

instances={"main":primary}
errors={}
stack=None
startup_lock=asyncio.Lock()

async def launch(wid):
    if wid in instances:return
    if not re.fullmatch(r"[0-9a-f]{16}",wid):raise RuntimeError("workspace id")
    name="_tghub_workspace_"+wid
    pkg=types.ModuleType(name);pkg.__path__=[str(Path(__file__).parent)];pkg.__package__=name;pkg.WORKSPACE_ID=wid
    sys.modules[name]=pkg
    module=importlib.import_module(name+".web")
    await stack.enter_async_context(module.life(module.app))
    instances[wid]=module
    errors.pop(wid,None)

class WorkspaceInput(BaseModel):
    label:str=Field(default="",max_length=60)

@primary.app.get("/api/workspaces")
async def list_workspaces(csrf=Depends(primary.auth)):
    return [{"id":r["id"],"label":r["label"],"username":r["username"],"name":r["name"],"user_id":r["user_id"],"folder":r["folder"],
             "status":instances[r["id"]].engine.user_status if r["id"] in instances else "启动异常"} for r in registry.rows()]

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

GLOBAL=("/api/login","/api/logout","/api/session","/api/admin/profile","/api/workspaces")
async def app(scope,receive,send):
    global stack
    if scope["type"]=="lifespan":
        try:
            async with AsyncExitStack() as exits:
                stack=exits
                event=await receive()
                if event["type"]!="lifespan.startup":return
                await exits.enter_async_context(primary.life(primary.app))
                for row in registry.rows():
                    wid=row["id"]
                    if wid=="main":continue
                    try:await launch(wid)
                    except Exception as ex:errors[wid]=type(ex).__name__
                await send({"type":"lifespan.startup.complete"})
                event=await receive()
                if event["type"]!="lifespan.shutdown":return
            await send({"type":"lifespan.shutdown.complete"})
        except BaseException:
            await send({"type":"lifespan.startup.failed","message":"Workspace initialization failed"})
            raise
        finally:stack=None
        return
    path=scope.get("path","")
    m=re.fullmatch(r"/w/([^/]+)(/api(?:/.*)?)",path)
    if path.startswith("/w/"):
        if not m:
            await JSONResponse({"detail":"无效的工作空间"},status_code=404)(scope,receive,send);return
        wid,target=m.groups()
        if wid not in instances:
            await JSONResponse({"detail":"工作空间不存在或未启动"},status_code=404 if wid not in errors else 503)(scope,receive,send);return
        scope={**scope,"path":target,"raw_path":target.encode("utf-8")}
        module=primary if any(target==g or target.startswith(g+"/") for g in GLOBAL) else instances[wid]
        await module.app(scope,receive,send);return
    await primary.app(scope,receive,send)
