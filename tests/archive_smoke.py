"""Offline archive verification using a synthetic Telegram history, no user sessions."""
import asyncio
from datetime import datetime,timezone
from types import SimpleNamespace
from app import db
from app.engine import Engine
from app.web import query_messages
assert not db.DB.exists(),"requires isolated test directory"
db.init()
chat="-100123"
db.write("INSERT INTO sources(chat,title,enabled,keyword) VALUES(?,?,?,?)",(chat,"测试频道",1,"alpha"))
def msg(mid,stamp,body,restricted=False):
    return SimpleNamespace(id=mid,date=datetime.fromisoformat(stamp),raw_text=body,sender_id=123,noforwards=restricted)
history=[
 msg(7,"2026-12-31T01:00:00+00:00","future alpha"),
 msg(6,"2026-12-30T15:59:59+00:00","alpha end"),
 msg(5,"2026-12-30T12:00:00+00:00","alpha protected",True),
 msg(4,"2026-12-30T10:00:00+00:00","not matching"),
 msg(3,"2026-12-29T16:00:00+00:00","alpha start"),
 msg(2,"2026-12-29T15:59:59+00:00","old alpha"),
]
class Fake:
    async def get_entity(self,ref):return SimpleNamespace(noforwards=False)
    async def iter_messages(self,ent,limit,offset_date=None):
        rows=[m for m in history if offset_date is None or m.date<offset_date]
        for m in rows[:limit]:yield m
async def main():
    e=Engine(); e.user=Fake();e.user_status="已连接"
    progress=[]
    result=await e.backfill(chat,"2026-12-30","2026-12-30",5000,progress.append)
    assert result["scanned"]==4 and result["count"]==2 and result["new"]==2 and result["existing"]==0,result
    assert result["skipped_restricted"]==1 and result["skipped_keyword"]==1,result
    assert progress[-1]==result
    items=query_messages(chat,"","2026-12-30","2026-12-30")
    assert {m["mid"] for m in items}=={3,6},items
    repeat=await e.backfill(chat,"2026-12-30","2026-12-30",5000)
    assert repeat["new"]==0 and repeat["existing"]==2,repeat
    assert len(query_messages(chat))==2
    empty=await e.backfill(chat,"2026-12-01","2026-12-01",5000)
    assert empty["scanned"]==0 and empty["count"]==0 and empty["latest_date"]==history[0].date.isoformat(),empty
    assert len(query_messages(chat))==2
    limit=await e.backfill(chat,"2026-12-30","2026-12-30",1)
    assert limit["limit_reached"] and limit["scanned"]==1
    print("PASS: Shanghai day boundaries, history synchronization without realtime, keyword/content protection, deduplication, progress, limit, zero-result latest date")
asyncio.run(main())
