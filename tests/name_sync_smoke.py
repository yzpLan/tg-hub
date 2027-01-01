import os
from pathlib import Path
"""Offline runtime identity synchronization and crash recovery."""
import asyncio,os,time
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime,timezone
from app import db,archive_store
from app import workspaces as reg
from app.engine import Engine
assert not db.DB.exists(),"isolated test data required"
db.init()
def me(username="",name="兰"):
    return SimpleNamespace(id=123456,bot=False,username=username,first_name=name,last_name="")
e=Engine()
e.bind_identity(me("oldname","Old"))
assert reg.get("main")["folder"]=="oldname [123456]"
archive_store.put("live","","-100123","QA",1,datetime.now(timezone.utc),"QA","synthetic test","texts")
archive_store.flush()
job=db.enqueue("user","-100123",1,"files","test.txt")
db.set_job(job["id"],status="complete",path="files/test.txt")
(db.DOWNLOADS/"files"/"test.txt").write_text("file data")
ar,dr=Path(os.environ["TG_HUB_ARCHIVES"]),reg.download_root()
legacy=ar/"oldname [123456]"/"live"/"old.txt";legacy.parent.mkdir(parents=True);legacy.write_text("old archive")
def verify(folder):
    assert reg.get("main")["folder"]==folder
    assert db.DOWNLOADS==dr/folder
    assert legacy.read_text()=="old archive"
    assert (db.DOWNLOADS/"files"/"test.txt").read_text()=="file data"
    assert db.rows("select path from jobs")[0]["path"]=="files/test.txt"
verify("oldname [123456]")
e.busy="active"
e.bind_identity(me("newname","New"))
assert reg.get("main")["username"]=="newname"
assert reg.get("main")["folder"]=="oldname [123456]"
assert "等待当前下载" in reg.folder_status(reg.get("main"))["message"]
e.busy=None
e.try_folder_sync(force=True)
verify("newname [123456]")
assert legacy.exists() and not (dr/"oldname [123456]").exists()
archive_store.LOCK.acquire()
try:
    e.bind_identity(me("","兰"))
    assert reg.get("main")["folder"]=="newname [123456]"
    assert "等待当前存储" in reg.folder_status(reg.get("main"))["message"]
finally:archive_store.LOCK.release()
e.try_folder_sync(force=True)
verify("兰 [123456]")
# A download destination conflict must not move either data or legacy TXT.
conflict=dr/"changed [123456]";conflict.mkdir()
e.bind_identity(me("changed","Changed"))
assert reg.get("main")["folder"]=="兰 [123456]"
assert "新目录已存在" in reg.folder_status(reg.get("main"))["message"]
assert legacy.exists() and not (ar/"changed [123456]").exists()
assert not reg.get("main")["folder_pending"]
conflict.rmdir()
e.try_folder_sync(force=True)
verify("changed [123456]")
# Crash after download directory rename: DB archive remains independent.
reg.claim_user("main",{"id":"123456","username":"recover","name":"Recover"})
db.write("UPDATE workspaces SET folder_pending='recover [123456]' WHERE id='main'")
(dr/"changed [123456]").rename(dr/"recover [123456]")
assert not reg.writes_allowed("main")
archive_store.put("live","","-100123","QA",2,datetime.now(timezone.utc),"QA","during recovery","texts")
assert archive_store.flush()==0 and archive_store.has_live("-100123",2)
reg.recover_pending("main")
reg.move_storage("main",db,archive_store)
assert reg.writes_allowed("main")
archive_store.flush()
verify("recover [123456]")
assert not (dr/"changed [123456]").exists()
assert db.rows("SELECT count(*) n FROM archive_records")[0]["n"]==2
# The real manual test path refreshes Telegram identity and directory immediately.
async def check():
    cfg={"api_id":123,"api_hash":"a"*32,"user_enabled":True}
    db.save_settings(cfg)
    e.user_key=(123,"a"*32,"",True);e.bot_key=(123,"a"*32,"",False,"")
    class Fake:
        def __init__(self):self.value=me("manual","Manual");self.calls=0
        async def get_me(self):self.calls+=1;return self.value
        def is_connected(self):return True
        async def is_user_authorized(self):return True
    fake=Fake();e.user=fake;e.user_status="已连接"
    r=await e.test_user_connection()
    assert r["identity"]["username"]=="manual" and r["folder_sync"]["folder"]=="manual [123456]"
    verify("manual [123456]")
    # Expire the five-minute refresh clock, then exercise the real manage loop.
    fake.value=me("auto","Auto");e.identity_refresh_at=time.monotonic()-1
    t=asyncio.create_task(e.manage())
    try:
        for _ in range(30):
            if reg.get("main")["folder"]=="auto [123456]":break
            await asyncio.sleep(.05)
        verify("auto [123456]")
        assert e.identity_refresh_at>=time.monotonic()+295
        assert fake.calls==2
    finally:t.cancel();await asyncio.gather(t,return_exceptions=True)
asyncio.run(check())
print("PASS: verified identity, busy download/archive lock deferral, collision refusal, crash journal recovery, manual/periodic name and download directory sync, untouched legacy TXT")
