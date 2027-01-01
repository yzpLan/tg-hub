"""Shared operation machinery checks internal entry role, subject, and independent MCP status."""
import asyncio
from datetime import datetime,timezone
from types import SimpleNamespace as NS
from app import db,web,workspaces,ai_store,mcp_store,mcp_tools
from telethon import types
assert not db.DB.exists()
db.init()
workspaces.claim_user("main",{"id":999,"name":"QA"})
def cfg():
    return {"base_url":"http://127.0.0.1:9999/v1","api_key":"test-only","model":"test","web_enabled":True,"bot_enabled":True,"role":"send"}
ai_store.save("main",cfg(),authorized_highest=True)
token,_=db.new_session()
subject=ai_store.web_subject(token)
db.write("UPDATE settings SET value='true' WHERE key='bot_enabled'")
db.write("UPDATE settings SET value='[111,222]' WHERE key='allowed_ids'")
class Fake:
    def __init__(self):self.sent=[]
    def is_connected(self):return True
    async def get_entity(self,r):return types.Chat(id=abs(r),title="Synthetic",photo=types.ChatPhotoEmpty(),participants_count=2,date=datetime.now(timezone.utc),version=1)
    async def send_message(self,ent,text,**kw):self.sent.append(text);return NS(id=42)
fake=Fake();web.engine.user=fake;web.engine.user_identity={"id":999};web.engine.user_status="已连接"
def actor(kind,sub):return ai_store.actor("main",kind,sub)
def ctx(kind,sub):return mcp_tools.Context(web,lambda:actor(kind,sub),direct_send=True)
def reserve(kind,sub,text):
    return mcp_store.reserve_direct(actor(kind,sub),"send",{"target":"-123","text":text},"test_operation_"+text.replace(" ","_"))["claim"]
async def main():
    webactor=actor("web_ai",subject);botactor=actor("bot_ai","111")
    assert webactor["id"]!=botactor["id"] and not mcp_store.service_settings("main")["keys"]
    for action in (lambda:mcp_store.update_key("main",webactor["id"],role="read"),lambda:mcp_store.rotate_key("main",webactor["id"]),lambda:mcp_store.delete_key("main",webactor["id"])):
        try:action()
        except mcp_store.AccessError:pass
        else:raise AssertionError("internal key visible to MCP administration")
    c=reserve("web_ai",subject,"web send")
    # External MCP status does not affect built-in AI.
    mcp_store.set_enabled("main",False)
    assert (await mcp_tools.execute_operation(web,c))["status"]=="done" and fake.sent==["web send"]
    c=reserve("bot_ai","111","bot send")
    try:mcp_store.operation_status(actor("bot_ai","222"),c["id"])
    except mcp_store.AccessError:pass
    else:raise AssertionError("another user accessed Bot operation")
    db.write("UPDATE settings SET value='[222]' WHERE key='allowed_ids'")
    assert (await mcp_tools.execute_operation(web,c))["status"]=="failed" and len(fake.sent)==1
    c=reserve("web_ai",subject,"logout send")
    db.logout(token)
    assert (await mcp_tools.execute_operation(web,c))["status"]=="failed"
    token2,_=db.new_session();sub2=ai_store.web_subject(token2)
    c=reserve("web_ai",sub2,"disabled send")
    settings=cfg();settings["web_enabled"]=False
    ai_store.save("main",settings,authorized_highest=True)
    assert (await mcp_tools.execute_operation(web,c))["status"]=="failed"
    assert actor("bot_ai","222")["role"]=="send" and actor("web_ai",sub2) is None
    assert len(fake.sent)==1
    print("AI shared role, independent entry activation, internal-key isolation and live operation revocation passed")
asyncio.run(main())
