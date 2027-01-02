import os
from pathlib import Path
"""Actual Telegram event entry points + authenticated HTTP overlay for ordinary mutations."""
import asyncio,http.cookiejar,json,threading,time,urllib.request,urllib.error,urllib.parse
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as NS
from unittest.mock import patch
import uvicorn
from app import db,archive_store as a,web
assert not db.DB.exists()
db.init()
chat="-100700008001";gen=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA mutation",gen))
class Fake:
    async def get_entity(self,*args):return NS(noforwards=False,left=False,kicked=False,username="qa")
    async def get_messages(self,ent,ids):return NS(id=ids,chat_id=int(chat),raw_text="remote quote synthetic",sender_id=55,noforwards=False)
    async def iter_messages(self,*args,**kw):raise AssertionError("must not backfill")
e=web.engine;e.user=Fake();e.user_status="已连接";e._archive_ready(e.user,force=True)
stamp=datetime.now(timezone.utc)
def event(mid,text,reply=None):
    msg=NS(id=mid,date=stamp,raw_text=text,sender_id=10,noforwards=False,out=False,reply_to_msg_id=reply)
    return NS(id=mid,message=msg,chat_id=int(chat),chat=NS(noforwards=False))
async def add(mid,text,reply=None):await e.on_user(event(mid,text,reply))
async def edit(mid,text,reply=None):await e.on_edit(event(mid,text,reply))
async def delete(mid,source=chat):await e.on_deleted(NS(chat_id=int(source),deleted_ids=[mid]))
class Client:
    def __init__(self):self.opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    def call(self,path,params=None,body=None,headers=None,status=200,raw=False):
        if params:path+="?"+urllib.parse.urlencode(params)
        headers=dict(headers or {})
        if body is not None:headers["Content-Type"]="application/json"
        req=urllib.request.Request("http://127.0.0.1:8786"+path,json.dumps(body).encode() if body is not None else None,headers)
        try:
            with self.opener.open(req,timeout=10) as r:
                assert r.status==status;data=r.read().decode()
        except urllib.error.HTTPError as ex:
            assert ex.code==status,(path,ex.code,ex.read());data=""
        return data if raw else json.loads(data or "{}")
server=uvicorn.Server(uvicorn.Config(web.app,host="127.0.0.1",port=8786,access_log=False,log_level="warning",lifespan="off"))
worker=threading.Thread(target=server.run,daemon=True);worker.start()
for _ in range(100):
    if server.started:break
    time.sleep(.05)
else:raise AssertionError("server startup")
client=Client()
client.call("/api/messages/search",status=401)
csrf=client.call("/api/login",body={"username":"root","password":"qa-test-admin"})["csrf"]
headers={"X-CSRF-Token":csrf,"Origin":"http://127.0.0.1:8786"}
def page(**params):return client.call("/api/messages/search",params=params)
def durable():
    with db.conn() as c:return {r["mid"]:dict(r) for r in c.execute("SELECT * FROM archive_records WHERE scope='live'")}
async def run():
    with db.runtime_wal():
        await add(1,"old alpha")
        await add(2,"old beta")
        assert a.flush()==2
        assert set(durable())=={1,2}
        await add(3,"new gamma")
        await edit(1,"edited alpha")
        await delete(2)
        await delete(999)
        for i in range(100):await delete(i,"-100700009999")
        assert len(db.pending_records)==3
        stored=durable();assert set(stored)=={1,2} and stored[1]["body"]=="old alpha"
        assert page()["total"]==2
        assert [x["mid"] for x in page(sort="asc")["items"]]==[1,3]
        assert page(q="edited alpha")["total"]==1 and page(q="old alpha")["total"]==0
        assert page(q="old beta")["total"]==0 and page(limit=1,offset=1)["total"]==2
        assert client.call("/api/dashboard")["stats"]["messages"]==2
        assert client.call("/api/archive/source-state")["sources"][0]["live_count"]==2
        exported=client.call("/api/messages/export",params={"format":"txt"},raw=True)
        assert "edited alpha" in exported and "new gamma" in exported and "old beta" not in exported
        # Replies to local pending/edited messages resolve immediately; remote
        # reply jobs are also visible to the worker before ordinary commit.
        await add(4,"local reply",1)
        assert page(q="edited alpha")["total"]==2
        await add(5,"needs remote reply",999)
        job=next(r for r in a.pending_replies() if r["mid"]==5)
        await e.fill_reply(job)
        assert page(q="remote quote synthetic")["total"]==1
        assert 5 not in durable()
        assert not a.finish_reply(job,"resolved","QA","stale duplicate")
        await add(6,"delay reply",888)
        job6=next(r for r in a.pending_replies() if r["mid"]==6)
        assert a.finish_reply(job6,"pending",delay=60)
        assert not any(r["mid"]==6 for r in a.pending_replies())
        assert not a.finish_reply(job6,"resolved","QA","stale attempt")
        await edit(6,"changed reply",777)
        assert not a.finish_reply(job6,"resolved","QA","stale old reply")
        job6new=next(r for r in a.pending_replies() if r["mid"]==6)
        assert job6new["reply_id"]==777 and job6new["reply_attempts"]==0
        await delete(6)
        assert not a.finish_reply(job6new,"resolved","QA","deleted")
        await edit(6,"must not revive")
        await delete(3)
        assert page()["total"]==3 and set(durable())=={1,2}
        # Buffer failure preserves the visible mutation snapshot and retries once.
        with patch.object(a,"commit_buffer",side_effect=OSError("synthetic failure")):
            try:db.flush_pending()
            except OSError:pass
            else:raise AssertionError("write should fail")
            assert page()["total"]==3 and set(durable())=={1,2}
        assert a.flush()==6
        stored=durable()
        assert set(stored)=={1,4,5} and stored[1]["body"]=="edited alpha" and stored[5]["reply_text"]=="remote quote synthetic"
        assert not db.pending_records
        exported=client.call("/api/messages/export",params={"format":"txt"},raw=True)
        assert "edited alpha" in exported and "remote quote synthetic" in exported and "old beta" not in exported and "new gamma" not in exported
        assert not Path(os.environ["TG_HUB_ARCHIVES"]).exists()
        # Pending edit of durable row, then explicit clear must drain and apply
        # FULL deletion; no stale pending reply/old event can recreate it.
        await edit(1,"manual clear target")
        assert durable()[1]["body"]=="edited alpha"
        result=client.call("/api/archive/clear-live",body={"chat":chat},headers=headers)
        assert result["deleted_records"]==3 and page()["total"]==0 and not db.pending_records
        await add(1,"suppressed")
        assert page()["total"]==0
asyncio.run(run())
server.should_exit=True;worker.join(10)
assert not worker.is_alive()
print("PASS ordinary edit/delete/reply overlay through Telegram events + authenticated search/filter/pagination/export/source stats, unrelated deletion no flush, exact commit, clear and stale reply guards")
