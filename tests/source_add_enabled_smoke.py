"""Offline real HTTP source Add defaults to enabled, with no history requests."""
import asyncio,http.cookiejar,json,urllib.request,urllib.error
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace as NS
from unittest.mock import patch
from app import db,archive_store,multi,web
from telethon import types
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

class Fake:
    def __init__(self):
        self.protected={-12347};self.left={-12348}
        self.entity_calls=[];self.history_calls=0
        self._sender=NS(_state=NS(id=1,time_offset=0),_transport_connected=lambda:True)
    async def get_entity(self,ref):
        self.entity_calls.append(ref)
        return types.Chat(id=abs(ref),title="QA source",photo=types.ChatPhotoEmpty(),participants_count=1,date=datetime.now(timezone.utc),version=1,noforwards=ref in self.protected,left=ref in self.left)
    async def iter_messages(self,*a,**kw):
        self.history_calls+=1
        raise AssertionError("manual Add/pause/edit/check must not read history")
        yield
    async def get_messages(self,*a,**kw):
        self.history_calls+=1
        raise AssertionError("manual Add/pause/edit/check must not read history")
    async def disconnect(self):pass

async def main():
    global csrf
    # Keep only account connection management synthetic; API, health,
    # storage, and actual on_user handlers are unchanged.
    async def idle_manage():await asyncio.Event().wait()
    fake=Fake()
    web.engine.user=fake;web.engine.user_status="已连接";web.engine._archive_ready(fake,force=True)
    server=uvicorn.Server(uvicorn.Config(multi.app,host="127.0.0.1",port=8786,access_log=False,log_level="warning"))
    with patch.object(web.engine,"manage",side_effect=idle_manage):
        task=asyncio.create_task(server.serve())
        try:
            for _ in range(100):
                if server.started:break
                if task.done():await task
                await asyncio.sleep(.05)
            else:raise AssertionError("server startup")
            add={"ref":"-12345","title":"Manual","keyword":""}
            await request("/api/sources",add,status=401,auth=False)
            csrf=(await request("/api/login",{"username":"root","password":"qa-test-admin"}))["csrf"]
            await request("/api/sources",add,status=403,auth=False)
            # Resolver explicitly rejects protection/unjoined source; no row.
            for ref in (-12347,-12348):await request("/api/sources",{"ref":str(ref)},status=400)
            assert await request("/api/sources")==[]
            # Import deliberately continues to create paused sources.
            await request("/api/config/import/apply",{"content":json.dumps({"sources":[{"chat":"-12346","title":"Imported"}]})})
            def sources():return {r["chat"]:r for r in db.rows("SELECT * FROM sources")}
            assert sources()["-12346"]["enabled"]==0 and not sources()["-12346"]["archive_started_at"]
            before=datetime.now(timezone.utc)
            assert (await request("/api/sources",add))["chat"]=="-12345"
            row=sources()["-12345"]
            generation=row["archive_started_at"];activated=datetime.fromisoformat(generation)
            assert before<=activated<=datetime.now(timezone.utc)
            assert row["enabled"]==1 and row["retention_days"]==archive_store.default_days()
            async def event(mid,at,*,protected=False,chat=-12345,text="QA message"):
                msg=NS(id=mid,date=at,raw_text=text,sender_id=1,noforwards=protected,out=False)
                await web.engine.on_user(NS(message=msg,chat_id=chat,chat=NS(noforwards=False),client=fake))
            # A pre-activation update does not backfill; later live event is
            # visible immediately and imported messages stay paused.
            await event(1,activated-timedelta(seconds=2))
            await event(2,activated+timedelta(seconds=1))
            await event(3,activated+timedelta(seconds=1),chat=-12346)
            await event(4,activated+timedelta(seconds=1),protected=True)
            assert [r["mid"] for r in db.rows("SELECT mid FROM archive_records ORDER BY mid")]==[2]
            # Editing active source does not reset activation or pause it.
            await request("/api/sources/-12345/edit",{"title":"Edited","keyword":"wanted","retention_days":30})
            assert sources()["-12345"]["enabled"]==1 and sources()["-12345"]["archive_started_at"]==generation
            await event(5,activated+timedelta(seconds=2),text="irrelevant")
            await event(6,activated+timedelta(seconds=2),text="wanted")
            assert [r["mid"] for r in db.rows("SELECT mid FROM archive_records ORDER BY mid")]==[2,6]
            # Pause is respected; duplicate Add/import never changes source.
            await request("/api/sources/-12345/toggle",{"enabled":False})
            paused=sources()["-12345"]
            await event(7,datetime.now(timezone.utc)+timedelta(seconds=2),text="wanted")
            await request("/api/sources",add,status=400)
            await request("/api/config/import/apply",{"content":json.dumps({"sources":[{"chat":"-12345","title":"overwrite"}]})})
            assert sources()["-12345"]==paused and paused["enabled"]==0
            await request("/api/sources/-12345/edit",{"title":"Still paused","keyword":"","retention_days":30})
            assert sources()["-12345"]["enabled"]==0 and sources()["-12345"]["archive_started_at"]==generation
            assert [r["mid"] for r in db.rows("SELECT mid FROM archive_records ORDER BY mid")]==[2,6]
            assert sources()["-12346"]["enabled"]==0
            assert fake.history_calls==0
            js=await request("/static/archive.js",raw=True)
            assert "添加后立即开启实时归档".encode() in js and "默认暂停实时归档".encode() not in js
        finally:
            server.should_exit=True
            await asyncio.wait_for(task,10)
    print("PASS manual Add immediately enabled, generation/filters/protection/no history, pause/edit/duplicate/import compatibility, auth and UI copy")
asyncio.run(main())
