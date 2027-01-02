"""Navigation read workers: real HTTP responsiveness, bounded worker slots,
shared active SSE snapshots, and fresh overlay GETs without flushing."""
import asyncio,http.cookiejar,json,threading,time,urllib.request
from datetime import datetime,timezone
from unittest.mock import patch
import uvicorn
from app import db,web,multi

base="http://127.0.0.1:8751"
op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
async def get(path,body=None):
    def run():
        req=urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,headers={"Content-Type":"application/json"} if body is not None else {})
        with op.open(req,timeout=8) as res:return json.load(res)
    return await asyncio.to_thread(run)

async def main():
    async def idle():await asyncio.Event().wait()
    with patch.object(web.engine,"manage",side_effect=idle):
        service=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8751,access_log=False,log_level="warning"))
        runner=asyncio.create_task(service.serve())
        try:
            for _ in range(100):
                if service.started:break
                await asyncio.sleep(.03)
            assert service.started
            await get("/api/login",{"username":"root","password":"qa-test-admin"})
            started=threading.Event();release=threading.Event()
            orig=web.query_message_page
            def slow_page(*args):
                started.set()
                assert release.wait(3)
                return orig(*args)
            # Actual slow authenticated message page must not stall health or
            # another lightweight navigation read on the Uvicorn event loop.
            with patch.object(web,"query_message_page",side_effect=slow_page):
                pending=asyncio.create_task(get("/api/messages/search"))
                try:
                    assert await asyncio.to_thread(started.wait,2)
                    begin=time.monotonic()
                    assert (await get("/healthz"))["ok"] and (await get("/api/settings"))["archive_projection_minutes"]==5
                    assert time.monotonic()-begin<1.5 and not pending.done()
                finally:release.set()
                assert (await pending)["total"]==0
            # Cancellation must not free an active worker slot prematurely.
            lock=threading.Lock();hold=threading.Event();active=[];max_active=0
            def bounded(i):
                nonlocal max_active
                with lock:active.append(i);max_active=max(max_active,len(active))
                try:assert hold.wait(4)
                finally:
                    with lock:active.remove(i)
                return i
            tasks=[asyncio.create_task(web._nav_read(bounded,i)) for i in range(4)]
            for _ in range(100):
                with lock:n=len(active)
                if n==3:break
                await asyncio.sleep(.01)
            assert n==3
            tasks[0].cancel()
            try:await tasks[0]
            except asyncio.CancelledError:pass
            await asyncio.sleep(.05)
            with lock:assert len(active)==3 and 3 not in active
            hold.set()
            assert await asyncio.gather(*tasks[1:])==[1,2,3]
            assert max_active==3

            # One heavy query must not occupy all light read workers, and
            # a stale disconnected heavy request is discarded before SQL.
            from fastapi import HTTPException
            occupied=threading.Event();unblock=threading.Event();obsolete=threading.Event()
            def heavy_read():
                occupied.set();assert unblock.wait(4);return "heavy"
            class Request:
                async def is_disconnected(self):return obsolete.is_set()
            heavy=asyncio.create_task(web._nav_read(heavy_read,heavy=True))
            assert await asyncio.to_thread(occupied.wait,2)
            stale_started=[]
            stale=asyncio.create_task(web._nav_read(lambda:stale_started.append(True),heavy=True,request=Request()))
            try:
                assert await asyncio.wait_for(web._nav_read(lambda:"light"),.5)=="light"
                obsolete.set()
                try:await asyncio.wait_for(stale,1)
                except HTTPException as exc:assert exc.status_code==499
                else:raise AssertionError("disconnected query was not canceled")
                assert not stale_started
            finally:unblock.set()
            assert await heavy=="heavy"

            # The heavier physical directory scan must not hold dashboard
            # metrics hostage on a 30s cache miss; refresh only on actual GET.
            scan_started=threading.Event();scan_release=threading.Event()
            def slow_scan(root):
                scan_started.set();assert scan_release.wait(4);return 12345
            web._dashboard_file_cache.clear()
            with patch.object(web,"dashboard_file_bytes",side_effect=slow_scan):
                try:
                    initial=await asyncio.wait_for(get("/api/dashboard"),2)
                    assert initial["stats"]["files_calculating"] and initial["stats"]["files_bytes"] is None
                    assert await asyncio.to_thread(scan_started.wait,2)
                    task=web._dashboard_file_task
                    assert (await asyncio.wait_for(get("/api/schedules?page=1&page_size=20"),1))["total"]==0
                    assert not task.done()
                finally:scan_release.set()
                await task
                fresh=await get("/api/dashboard")
                assert fresh["stats"]["files_bytes"]==12345 and not fresh["stats"]["files_calculating"]

            # Concurrent subscribers share one fresh snapshot. No recurring
            # task is launched; explicit fresh GETs reflect newly staged records.
            calls=0
            real=web._source_payload
            def slow_snapshot():
                nonlocal calls
                calls+=1;time.sleep(.07)
                return real()
            web._source_stream_cache=(0,None)
            with patch.object(web,"_source_payload",side_effect=slow_snapshot):
                results=await asyncio.gather(*(web._stream_payload() for _ in range(6)))
                assert calls==1 and all(x==results[0] for x in results)
                await asyncio.sleep(.85)
                await web._stream_payload()
                assert calls==2
            chat="-1001234567890";gen="2020-01-01T00:00:00+00:00"
            db.write("INSERT INTO sources(chat,title,enabled,retention_days,archive_started_at) VALUES(?,?,1,0,?)",(chat,"QA source",gen))
            assert web.archive_store.put("live","",chat,"QA source",1,datetime.now(timezone.utc),"QA","pending","texts",require_enabled=True,generation=gen,ingest_method="event",replayable=True)
            assert not db.rows("SELECT mid FROM archive_records WHERE mid=1",visible=False)
            data=await get("/api/archive/source-state")
            assert data["sources"][0]["live_count"]==1 and data["meta"]["pending_messages"]==1
            assert (await get("/api/messages/search"))["total"]==1
            assert (await get("/api/dashboard"))["stats"]["messages"]==1
            assert not db.rows("SELECT mid FROM archive_records WHERE mid=1",visible=False)
            print("PASS real HTTP slow-query responsiveness, independent lightweight page, 3-worker cancellation bound, shared sub-second SSE snapshot, fresh realtime overlay GETs/no flush")
        finally:
            service.should_exit=True
            await runner
asyncio.run(main())
