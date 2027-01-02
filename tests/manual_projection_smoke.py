import os
from pathlib import Path
"""Offline real ASGI/HTTP manual database archive + global interval."""
import asyncio,http.cookiejar,json,threading,urllib.request,urllib.error
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import patch
from app import db,archive_store,multi,web
import uvicorn

assert not db.DB.exists(),"fresh isolated data required"
base="http://127.0.0.1:8786"
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=None
async def request(path,body=None,status=200,auth=True,raw=False):
    def send():
        headers={}
        if body is not None:
            headers["Content-Type"]="application/json"
            if auth and csrf:headers["X-CSRF-Token"]=csrf
        req=urllib.request.Request(base+path,json.dumps(body).encode() if body is not None else None,headers)
        client=op if auth or csrf else urllib.request.build_opener()
        try:
            with client.open(req,timeout=10) as response:
                assert response.status==status,(path,response.status,status)
                data=response.read()
        except urllib.error.HTTPError as e:
            data=e.read()
            assert e.code==status,(path,e.code,status,data)
        return data if raw else json.loads(data)
    return await asyncio.to_thread(send)

async def main():
    global csrf
    server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8786,access_log=False,log_level="warning"))
    task=asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:break
            if task.done():await task
            await asyncio.sleep(.05)
        else:raise AssertionError("server startup")
        await request("/api/archive/flush-now",{},status=401,auth=False)
        csrf=(await request("/api/login",{"username":"root","password":"qa-test-admin"}))["csrf"]
        await request("/api/archive/flush-now",{},status=403,auth=False)
        assert (await request("/api/settings"))["archive_projection_minutes"]==5
        assert (await request("/api/archive/info"))["projection_minutes"]==5
        wid=(await request("/api/workspaces",{"label":"QA secondary"}))["id"]
        path="/w/"+wid+"/api";secondary=multi.instances[wid]
        for value in (0,61,1.5,True,"5"):
            await request(path+"/settings",{"archive_projection_minutes":value},status=422)
        assert (await request("/api/settings"))["archive_projection_minutes"]==5
        assert (await request(path+"/settings",{"archive_projection_minutes":12}))["archive_projection_minutes"]==12
        assert (await request("/api/settings"))["archive_projection_minutes"]==12
        # Deadline dynamically reflects setting changes, no worker restart.
        for engine in (web.engine,secondary.engine):
            engine.archive_projection_last=100
            engine.archive_projection_retry_at=None
            assert not engine.archive_projection_due(219)
            assert engine.archive_projection_due(820)
        await request("/api/settings",{"archive_projection_minutes":2})
        for engine in (web.engine,secondary.engine):
            assert not engine.archive_projection_due(219)
            assert engine.archive_projection_due(220)
        # Restore real clock before seeding so the periodic task does not race.
        import time
        for engine in (web.engine,secondary.engine):
            engine.archive_projection_last=time.monotonic()
        stamp=datetime.now(timezone.utc)
        for module,label in ((web,"primary_only"),(secondary,"secondary_only")):
            module.db.write("INSERT INTO sources(chat,title,enabled,keyword,retention_days,archive_started_at) VALUES(?,?,1,'',0,?)",("-100888",label,stamp.isoformat()))
            assert module.archive_store.put("live","","-100888",label,1,stamp,"QA",label,"texts",require_enabled=True,generation=stamp.isoformat(),ingest_method="event",replayable=True)
        assert (await request(path+"/archive/info"))["pending_messages"]==1
        assert (await request("/api/archive/info"))["pending_messages"]==1
        # Deliberately replace Telegram client with guard; local flush never
        # consults it, even while user_status is disconnected.
        class NoTelegram:
            def __getattr__(self,name):raise AssertionError("unexpected Telegram method "+name)
        original_user=secondary.engine.user
        secondary.engine.user=NoTelegram()
        # prevent manage loop from inspecting fake client; manual endpoint
        # completes quickly; patch only historical/resolve methods separately.
        try:
            with patch.object(secondary.engine,"require_user",side_effect=AssertionError("Telegram access")),patch.object(secondary.engine,"_check_archive_source",side_effect=AssertionError("source check")):
                result=await request(path+"/archive/flush-now",{})
        finally:secondary.engine.user=original_user
        assert result["ok"] and result["messages_written"]==1 and result["messages_pending"]==0,result
        assert (await request("/api/archive/info"))["pending_messages"]==1
        assert secondary.db.rows("SELECT body FROM archive_records",visible=False)==[{"body":"secondary_only"}] and not (Path(os.environ["TG_HUB_ARCHIVES"])/".pending"/secondary.db.WORKSPACE_ID).exists()
        # Hold the operation inside a worker to prove busy state and duplicate refusal.
        entered=threading.Event();release=threading.Event()
        original=archive_store.flush
        def block(*args,**kwargs):
            entered.set()
            assert release.wait(5)
            return original(*args,**kwargs)
        with patch.object(archive_store,"flush",side_effect=block):
            run=asyncio.create_task(request("/api/archive/flush-now",{}))
            try:
                assert await asyncio.to_thread(entered.wait,3)
                assert (await request("/api/archive/info"))["projection_busy"]
                await request("/api/archive/flush-now",{},status=400)
            finally:release.set()
            result=await run
        assert result["ok"] and result["messages_written"]==1
        assert not (await request("/api/archive/info"))["projection_busy"]
        assert db.rows("SELECT body FROM archive_records",visible=False)==[{"body":"primary_only"}] and not Path(os.environ["TG_HUB_ARCHIVES"]).exists()
        assert archive_store.put("live","","-100888","primary",2,stamp,"QA","failure test","texts",require_enabled=True,generation=stamp.isoformat(),ingest_method="event",replayable=True)
        with patch.object(archive_store,"commit_buffer",side_effect=OSError("synthetic write failure")):
            result=await request("/api/archive/flush-now",{})
        assert not result["ok"] and result["messages_pending"]==1,result
        assert any("立即归档未完成" in r["detail"] for r in db.rows("SELECT detail FROM events WHERE level='warning'"))
        assert (await request("/api/archive/flush-now",{}))["ok"]
        result=await request("/api/archive/flush-now",{})
        assert result=={"ok":True,"messages_written":0,"messages_pending":0}
        assert (await request("/api/settings"))["archive_projection_minutes"]==2
        assert "立即归档".encode() in await request("/static/archive.js",raw=True)
        assert "消息归档间隔（分钟）".encode() in await request("/static/app.js",raw=True)
        assert "TXT归档间隔（分钟）".encode() not in await request("/static/app.js",raw=True)
    finally:
        server.should_exit=True
        await asyncio.wait_for(task,10)
    # Persist setting across DB re-init as an upgrade/restart would.
    db.init()
    assert db.settings()["archive_projection_minutes"]==2
    print("PASS manual database archive HTTP auth/CSRF, global interval validation/persistence/deadline, account isolation, busy, failure/retry, UI assets")
asyncio.run(main())
