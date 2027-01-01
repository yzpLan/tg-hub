import os
from pathlib import Path
"""Archive fixture: validate storage, date selection, retention, task isolation, migration."""
import asyncio,json
from datetime import datetime,timedelta,timezone
from time import monotonic
from types import SimpleNamespace
from pathlib import Path
from app import db,archive_store as store
from app.engine import Engine,source_ref,UserError
from app.web import query_messages,query_message_page
assert not db.DB.exists(),"isolated fixture required"
db.init()
assert source_ref("https://t.me/demo_channel/123")== "demo_channel"
assert store.message_link("-1000000000123",6)=="https://t.me/c/123/6"
assert store.message_link("-100123",6)==""
assert store.message_link("123",6)==""
assert store.message_link("-1000000000123",0)==""
assert store.record_link({"chat":"-1000000000123","mid":6,"link":""})=="https://t.me/c/123/6"
assert store.record_link({"chat":"-1000000000123","mid":6,"link":"https://t.me/demo_channel/6"})=="https://t.me/demo_channel/6"
assert store.record_link({"chat":"-1000000000123","mid":6,"link":"https://t.me/c/999/6"})=="https://t.me/c/123/6"
assert store.record_link({"chat":"-1000000000123","mid":6,"link":"https://t.me/demo_channel/7"})=="https://t.me/c/123/6"
assert store.record_link({"chat":"-100123","mid":6,"link":"https://t.me/c/123/6"})==""
assert store.record_link({"chat":"123","mid":6,"link":"javascript:alert(1)"})==""
assert source_ref("https://t.me/c/123456/78")==-100123456
assert source_ref("https://t.me/c/123456/1/78?single")==-100123456
try:source_ref("https://t.me/+invite")
except UserError:pass
else:raise AssertionError("invite link accepted")
chat="-1000000000123"
db.write("INSERT INTO sources(chat,title,enabled,keyword,retention_days,archive_started_at) VALUES(?,?,?,?,?,?)",(chat,"测试频道",0,"alpha",7,""))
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
    async def iter_messages(self,ent,limit,offset_date=None,**kw):
        rows=[m for m in history if offset_date is None or m.date<offset_date]
        for m in rows[:limit]:yield m
async def main():
    e=Engine();e.user=Fake();e.user_status="已连接";e._archive_ready(e.user,force=True)
    assert store.default_days()==30
    task=store.create_task(chat,"测试频道","alpha","2026-12-30","2026-12-30",5000)
    progress=[];result=await e.backfill(task,progress.append)
    assert result["scanned"]==4 and result["count"]==2 and result["new"]==2,result
    assert result["skipped_restricted"]==1 and result["skipped_keyword"]==1
    store.update_task(task["id"],result,"complete")
    assert store.task(task["id"])["status"]=="complete"
    store.flush()
    found,created=store.create_task_once(chat,"测试频道","alpha","2026-12-30","2026-12-30",5000)
    assert not created and found["id"]==task["id"]
    assert len(store.tasks())==1
    assert not Path(os.environ["TG_HUB_ARCHIVES"]).exists()
    data="".join(store.log_text(x,store.zone()) for x in query_messages(chat,scope="history",task=task["id"]))
    assert "alpha end" in data and "alpha start" in data and "alpha protected" not in data and "https://t.me/c/123/6" in data
    items=query_messages(chat,"","2026-12-30","2026-12-30")
    assert {m["mid"] for m in items}=={3,6}
    db.write("UPDATE archive_records SET link='' WHERE scope='history' AND chat=?",(chat,))
    assert {x["link"] for x in query_message_page(chat,scope="history",task=task["id"])["items"]}=={"https://t.me/c/123/3","https://t.me/c/123/6"}
    asc=query_messages(chat,scope="history",sort="asc");assert [m["mid"] for m in asc]==[3,6]
    repeat=await e.backfill(task);assert repeat["new"]==0 and repeat["existing"]==2
    another=store.create_task(chat,"测试频道","alpha","2026-12-30","2026-12-30",5000)
    other=await e.backfill(another);store.update_task(another["id"],other,"complete")
    assert query_message_page(chat,scope="all")["total"]==2
    assert query_message_page(chat,scope="history",task=another["id"])["total"]==2
    assert query_message_page(chat,scope="history",sender="123")["total"]==2
    empty=store.create_task(chat,"测试频道","alpha","2026-12-01","2026-12-01",5000)
    result=await e.backfill(empty);store.update_task(empty["id"],result,"complete")
    assert result["scanned"]==0 and result["latest_date"]==history[0].date.isoformat()
    # Real-time collection disabled: no insert. Enabling uses a fresh generation.
    stamp=datetime.now(timezone.utc)
    assert store.put("live","",chat,"测试频道",100,stamp,"123","paused","texts",require_enabled=True) is None
    gen=(stamp-timedelta(seconds=2)).isoformat()
    db.write("UPDATE sources SET enabled=1,archive_started_at=? WHERE chat=?",(gen,chat))
    assert store.put("live","",chat,"测试频道",100,stamp,"123","live recent","texts",require_enabled=True,generation=gen)
    assert store.put("live","",chat,"测试频道",100,stamp,"123","live recent","texts",require_enabled=True,generation=gen) is False
    old=stamp-timedelta(days=8)
    store.put("live","",chat,"测试频道",101,old,"123","expired live","texts")
    store.put("history",another["id"],chat,"测试频道",101,old,"123","retained history","texts")
    store.flush()
    assert store.clean_retention()==1
    store.flush()
    assert query_message_page(chat,scope="live")["total"]==1
    assert query_message_page(chat,scope="history",task=another["id"])["total"]==3
    assert store.delete_task(task["id"])==2
    assert store.source_rows()[0]["live_count"]==1
    assert not Path(os.environ["TG_HUB_ARCHIVES"]).exists()
    assert query_message_page(chat,scope="history",task=another["id"])["total"]==3
    assert query_message_page(chat,scope="live")["total"]==1
    # Both directions must be inserted directly by the event handler. Outgoing
    # messages never trigger a forwarding rule even when it would match.
    event_chat="-1000000000555"
    db.write("INSERT INTO sources(chat,title,enabled,retention_days,archive_started_at) VALUES(?,?,1,7,?)",(event_chat,"事件测试",gen))
    db.save_settings({"forward_enabled":True})
    db.write("INSERT INTO rules(id,name,source,target,include,exclude,prefix,enabled) VALUES(?,?,?,?,?,?,?,1)",("fake-forward","测试",event_chat,"-100999","","",""))
    outmsg=msg(10,stamp.isoformat(),"outgoing");outmsg.out=True
    await e.on_user(SimpleNamespace(message=outmsg,chat_id=int(event_chat),chat=SimpleNamespace(noforwards=False)))
    assert store.has_live(event_chat,10)
    assert db.rows("SELECT count(*) n FROM dispatch WHERE kind='forward'")[0]["n"]==0
    db.save_settings({"forward_enabled":False})
    incoming=msg(11,stamp.isoformat(),"incoming");incoming.out=False
    await e.on_user(SimpleNamespace(message=incoming,chat_id=int(event_chat),chat=SimpleNamespace(noforwards=False)))
    assert store.has_live(event_chat,11)
    assert db.rows("SELECT last_ingest_method,last_ingest_lag_ms FROM sources WHERE chat=?",(event_chat,))[0]["last_ingest_method"]=="event"
    # Repeated live push does not overwrite original event provenance.
    await e.on_user(SimpleNamespace(message=incoming,chat_id=int(event_chat),chat=SimpleNamespace(noforwards=False)))
    assert db.rows("SELECT last_ingest_method FROM sources WHERE chat=?",(event_chat,))[0]["last_ingest_method"]=="event"
    # Preserve text and media captions, original message link, and reply context.
    media=msg(12,stamp.isoformat(),"caption");media.photo=True;media.file=SimpleNamespace(name=None,ext=".jpg",size=100)
    media.reply_to_msg_id=11
    await e.record(media,event_chat,"事件测试",entity=SimpleNamespace(username="demo_channel"))
    item=query_messages(event_chat,q="incoming",scope="live")[0]
    assert item["mid"]==12 and item["reply_text"]=="incoming" and item["reply_sender"]=="123"
    assert item["link"]=="https://t.me/demo_channel/12" and item["filename"]=="photos-12.jpg"
    body=store.log_text(item,timezone.utc)
    assert all(x in body for x in ("caption","photos-12.jpg","https://t.me/demo_channel/12","↳ 回复 #11","incoming"))
    remote=msg(13,stamp.isoformat(),"remote reply");remote.reply_to_msg_id=1
    entered=asyncio.Event();release=asyncio.Event()
    async def get_messages(ent,ids):
        entered.set()
        if ids==1:
            await release.wait()
            return msg(1,stamp.isoformat(),"remote context")
        return msg(2,stamp.isoformat(),"protected content",True)
    e.user.get_messages=get_messages
    remote.get_reply_message=lambda:(_ for _ in ()).throw(AssertionError("network on event path"))
    begin=monotonic();await e.on_user(SimpleNamespace(message=remote,chat_id=int(event_chat),chat=SimpleNamespace(noforwards=False)))
    assert monotonic()-begin<.5
    row=query_messages(event_chat,q="remote reply")[0]
    assert row["reply_state"]=="pending" and not entered.is_set()
    store.flush()
    assert "正在补齐" in store.reply_line(row)
    db.init() # durable pending state survives a restart
    assert len(store.pending_replies())==1
    worker=asyncio.create_task(e.reply_loop());await asyncio.wait_for(entered.wait(),1)
    # While the old quote is blocked, incoming messages and counter updates continue.
    nextmsg=msg(14,stamp.isoformat(),"next realtime")
    begin=monotonic();await e.on_user(SimpleNamespace(message=nextmsg,chat_id=int(event_chat),chat=SimpleNamespace(noforwards=False)))
    assert monotonic()-begin<.5 and store.has_live(event_chat,14)
    assert db.rows("SELECT last_ingest_processing_ms FROM sources WHERE chat=?",(event_chat,))[0]["last_ingest_processing_ms"]<500
    release.set()
    for _ in range(100):
        if not store.pending_replies():break
        await asyncio.sleep(.02)
    worker.cancel();await asyncio.gather(worker,return_exceptions=True)
    assert query_messages(event_chat,q="remote context")[0]["reply_text"]=="remote context"
    assert not store.pending_replies()
    blocked=msg(15,stamp.isoformat(),"blocked reply");blocked.reply_to_msg_id=2
    await e.record(blocked,event_chat,"事件测试")
    await e.fill_reply(store.pending_replies()[0])
    assert not query_messages(event_chat,q="protected content") and "不可访问" in store.reply_line(query_messages(event_chat,q="blocked reply")[0])
    orphan=msg(16,stamp.isoformat(),"removed reply");orphan.reply_to_msg_id=3
    await e.record(orphan,event_chat,"事件测试")
    job=store.pending_replies()[0]
    assert store.remove_source(event_chat,True)==7
    assert not store.finish_reply(job,"resolved","name","must not restore")
    assert not query_messages(event_chat)

    store.flush()
    # Legacy TXT presence/content is never consulted or modified. Only explicit
    # database clear removes the selected live record and suppresses replay.
    live_file=Path(os.environ["TG_HUB_ARCHIVES"])/"old.txt";live_file.parent.mkdir(parents=True,exist_ok=True);live_file.write_text("legacy snapshot")
    assert store.source_rows()[0]["live_count"]==1
    live_file.unlink()
    assert query_message_page(chat,scope="live")["total"]==1
    assert store.clear_live(chat)==1
    store.flush();assert query_message_page(chat,scope="live")["total"]==0
    assert store.put("live","",chat,"测试频道",100,stamp,"123","replay","texts") is False
    assert query_message_page(chat,scope="history",task=another["id"])["total"]==3
    store.put("live","",chat,"测试频道",102,stamp,"123","new live","texts")
    assert store.clear_live(chat,"1900-01-01","1900-01-01")==0
    assert store.clear_live(chat)==1
    store.put("live","",chat,"测试频道",103,stamp,"123","after cleanup","texts")
    store.put("live","",chat,"测试频道",104,stamp-timedelta(days=1),"123","previous day","texts")
    store.flush()
    assert store.source_rows()[0]["live_count"]==2
    assert store.clear_live(chat,store.day_for(stamp-timedelta(days=1)),store.day_for(stamp-timedelta(days=1)))==1
    store.flush()
    assert store.source_rows()[0]["live_count"]==1
    # Removing a legacy file cannot hide any authoritative database records.
    store.put("live","",chat,"测试频道",105,stamp,"123","new after legacy deletion","texts")
    store.flush()
    assert store.source_rows()[0]["live_count"]==2
    assert {x["mid"] for x in query_messages(chat,scope="live")}=={103,105}
    assert store.remove_source(chat,False)==0
    assert query_message_page(chat)["total"]==5
    # Simulated interruption persists across restart and becomes retryable.
    pending=store.create_task(chat,"测试频道","","2026-12-30","2026-12-30",100)
    db.init();assert store.task(pending["id"])["status"]=="interrupted"
    # Legacy table migration preserves records and does not enable globally paused sources.
    legacy="-100777"
    db.write("INSERT INTO sources(chat,title,enabled) VALUES(?,?,1)",(legacy,"旧频道"))
    db.write("INSERT INTO messages(chat,mid,title,date,sender,body,kind) VALUES(?,?,?,?,?,?,?)",(legacy,1,"旧频道","2026-12-28T04:00:00+00:00","旧人","legacy text","texts"))
    db.write("DELETE FROM settings WHERE key='archive_schema_v2'")
    db.save_settings({"archive_enabled":False})
    db.init();assert db.rows("SELECT enabled FROM sources WHERE chat=?",(legacy,))[0]["enabled"]==0
    assert query_message_page(legacy,scope="history")["total"]==1
    assert db.rows("SELECT count(*) n FROM messages")[0]["n"]==0
    store.flush();assert store.pending()==0
    print("PASS: independent source switches, UTC/day boundaries, history task persistence, duplicate handling, filters and sorting, independent database records, retention, task/source deletion, legacy migration")
asyncio.run(main())
