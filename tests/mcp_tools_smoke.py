"""Synthetic Telegram and tool execution: no external traffic."""
import asyncio,json
from datetime import datetime,timezone
from types import SimpleNamespace as NS
from app import db,web,mcp_store,mcp_tools,workspaces
from telethon import types,utils
assert not db.DB.exists()
db.init()
workspaces.claim_user("main",{"id":999900,"username":"synthetic","name":"QA"})
mcp_store.set_enabled("main",True)
key=mcp_store.create_key("main","test","send",authorized_highest=True)
token=key["token"]
ctx=mcp_tools.Context(web,lambda:mcp_store.authenticate(token),direct_send=True)
stamp=datetime.now(timezone.utc)
def chat(uid,protected=False):
    return types.Chat(id=uid,title="QA group",photo=types.ChatPhotoEmpty(),participants_count=2,date=stamp,version=1,noforwards=protected)
class Fake:
    def __init__(self):
        self.chats={-123:chat(123),-124:chat(124),-125:chat(125,True),456:types.User(id=456,first_name="private")}
        self.sent=[];self.global_requests=[];self.msgs={};self.history=0
        for peer in [-123,-124,-125,456]:
            p=types.PeerChat(abs(peer)) if peer<0 else types.PeerUser(peer)
            for mid in (1,2,3):
                self.msgs[peer,mid]=NS(id=mid,peer_id=p,date=stamp,raw_text="QA test "+str(mid),sender_id=999,reply_to_msg_id=1 if mid==2 else None,photo=NS(id=9) if mid==2 else None,noforwards=mid==3)
    def is_connected(self):return True
    async def get_entity(self,ref):return self.chats[-123 if ref=="qatest" else ref]
    async def get_messages(self,ent,ids):
        peer=int(utils.get_peer_id(ent))
        if isinstance(ids,list):return [self.msgs.get((peer,x)) for x in ids]
        return self.msgs.get((peer,ids))
    async def iter_messages(self,ent,**kw):
        self.history+=1
        for (peer,mid),msg in self.msgs.items():
            if peer==utils.get_peer_id(ent):yield msg
    async def __call__(self,req,**kw):
        self.global_requests.append(req)
        if getattr(req,"users_only",False):
            return NS(chats=[],users=[self.chats[456]],messages=[self.msgs[456,1]])
        return NS(chats=[self.chats[k] for k in [-123,-125]],users=[],messages=[self.msgs[-123,i] for i in (1,2,3)]+[self.msgs[-125,1]])
    async def send_message(self,ent,text,**kw):self.sent.append((utils.get_peer_id(ent),text));return NS(id=99)
    async def forward_messages(self,ent,msg):self.sent.append((utils.get_peer_id(ent),msg.id));return NS(id=100)
fake=Fake();web.engine.user=fake;web.engine.user_status="已连接";web.engine.user_identity={"id":999900}
db.write("INSERT INTO dialog_cache(slot,owner,updated,payload) VALUES(1,?,?,?)",("999900",db.utcnow(),json.dumps([{"chat":str(k),"title":"QA","group":k<0} for k in fake.chats])))
async def call(name,args={},ok=True):
    try:r=await mcp_tools.execute(ctx,name,args)
    except (mcp_tools.ToolError,mcp_store.AccessError):
        if ok:raise
        return
    if not ok:raise AssertionError((name,r))
    return r
async def main():
    assert (await call("list_chats"))["total"]==3
    found=await call("telegram_search",{"query":"QA"})
    assert [(r["chat"],r["message_id"]) for r in found["items"]]==[("-123",2),("-123",1)]
    assert len(fake.global_requests)==2 and not any(getattr(r,"users_only",False) for r in fake.global_requests)
    await call("telegram_search",{"chat":"-125","query":"QA"},False)
    await call("telegram_message_context",{"chat":"456","message_id":1},False)
    x=await call("telegram_message_context",{"chat":"-123","message_id":2})
    assert x["target"]["attachments"][0]["kind"]=="photos" and x["reply_parent"]["message_id"]==1
    x=await call("telegram_message_replies",{"chat":"-123","message_id":1})
    assert [r["message_id"] for r in x["items"]]==[2]
    mcp_store.update_key("main",key["id"],capabilities=sorted(mcp_store.SEND_CAPS|{"private_read"}),authorized_highest=True)
    x=await call("telegram_search",{"query":"QA"})
    assert any(r["chat"]=="456" for r in x["items"])
    h=fake.history
    assert (await call("archive_source_add",{"chat":"-123"}))["enabled"]
    assert fake.history==h
    await call("archive_source_add",{"chat":"-125"},False)
    await call("archive_source_edit",{"chat":"-123","title":"new"})
    await call("archive_source_toggle",{"chat":"-123","enabled":False})
    await call("archive_source_toggle",{"chat":"-123","enabled":True})
    assert fake.history==h
    from app import archive_store
    with db.runtime_wal():
        await web.engine.record(fake.msgs[-123,1],"-123","QA",entity=fake.chats[-123],ingest_method="event",replayable=True)
        assert (await call("archive_search",{"query":"QA test"}))["total"]==1
        with db.conn() as c:assert not c.execute("SELECT 1 FROM archive_records").fetchone()
        await call("archive_flush")
        with db.conn() as c:assert c.execute("SELECT 1 FROM archive_records").fetchone()
    preview=await call("download_inspect",{"url":"https://t.me/qatest/2"})
    assert preview["items"][0]["kind"]=="photos"
    jobs=await call("download_enqueue",{"preview_id":preview["preview_id"],"kinds":["photos"]})
    assert len(jobs["jobs"])==1 and jobs["jobs"][0]["kind"]=="photos"
    await call("download_enqueue",{"preview_id":preview["preview_id"],"kinds":["photos"]},False)
    await call("download_action",{"id":jobs["jobs"][0]["id"],"action":"cancel"})
    assert (await call("downloads_list"))["total"]==1
    import os
    name="qa-literal_%.apk"
    job=db.enqueue("bot","456",321,"files",name,5)
    folder=db.DOWNLOADS/"files";folder.mkdir(parents=True,exist_ok=True)
    (folder/name).write_bytes(b"abcde")
    db.set_job(job["id"],status="complete",path="files/"+name)
    normal=await call("downloads_list",{"query":name})
    assert normal["total"]==1 and "display_path" not in normal["items"][0]
    located=await call("downloads_list",{"query":name,"include_location":True})
    assert located["total"]==1 and located["items"][0]["file_state"]=="present"
    assert located["items"][0]["display_path"].endswith("/files/"+name)
    (folder/name).unlink()
    located=await call("downloads_list",{"query":name,"include_location":True})
    assert located["items"][0]["file_state"]=="missing"
    db.set_job(job["id"],status="complete",path="../outside")
    located=await call("downloads_list",{"query":name,"include_location":True})
    assert located["items"][0]["file_state"]=="unavailable" and "display_path" not in located["items"][0]
    assert (await call("downloads_list",{"query":"unrelated"}))["total"]==0
    s=await call("automation_save_schedule",{"name":"one","target":"-124","message":"test","cron":"0 10 * * *"})
    assert not s["enabled"] and not fake.sent
    a=await call("enable_automation",{"id":s["id"],"kind":"schedule","operation_id":"enable_automation_123"})
    assert a["status"]=="done" and db.rows("SELECT enabled FROM schedules")[0]["enabled"]
    assert (await call("enable_automation",{"id":s["id"],"kind":"schedule","operation_id":"enable_automation_123"}))["status"]=="done"
    args={"chat":"-124","text":"direct text","operation_id":"direct_send_123456"}
    a=await call("send_message",args)
    assert a["status"]=="done" and fake.sent==[(-124,"direct text")]
    assert (await call("send_message",args))["status"]=="done" and len(fake.sent)==1
    # A forward source edit after reservation prevents sending.
    msg=fake.msgs[-123,2]
    c=mcp_store.reserve_direct(mcp_store.authenticate(token),"forward",{"source":"-123","target":"-124","message":{"message_id":2},"fingerprint":mcp_tools.fingerprint(msg)},"forward_stale_123")["claim"]
    msg.raw_text="changed after preview"
    assert (await mcp_tools.execute_operation(web,c))["status"]=="failed" and len(fake.sent)==1
    a=await call("forward_message",{"chat":"-123","message_id":2,"target":"-124","operation_id":"forward_direct_123"})
    assert a["status"]=="done" and len(fake.sent)==2
    await call("forward_message",{"chat":"-125","message_id":1,"target":"-124","operation_id":"forward_protect_123"},False)
    c=mcp_store.reserve_direct(mcp_store.authenticate(token),"send",{"target":"-124","text":"never"},"revoked_send_123")["claim"]
    mcp_store.update_key("main",key["id"],role="read")
    assert (await mcp_tools.execute_operation(web,c))["status"]=="failed" and len(fake.sent)==2
    print("MCP fake Telegram tool smoke passed")
asyncio.run(main())
