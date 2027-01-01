"""Shared approval machinery checks internal entry role, subject, and independent MCP status."""
import asyncio
from datetime import datetime,timezone
from types import SimpleNamespace as NS
from app import db,web,workspaces,ai_store,mcp_store,mcp_tools
from telethon import types
assert not db.DB.exists()
db.init()
workspaces.claim_user("main",{"id":999,"name":"QA"})
def cfg():
    return {"base_url":"http://127.0.0.1:9999/v1","api_key":"test-only","model":"test","web":{"enabled":True,"role":"send"},"bot":{"enabled":True,"role":"send"}}
ai_store.save("main",cfg())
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
def ctx(kind,sub):return mcp_tools.Context(web,lambda:actor(kind,sub),mcp_store.create_approval,mcp_store.approval_status)
async def submit(kind,sub,text):
    return await mcp_tools.execute(ctx(kind,sub),"request_send_message",{"chat":"-123","text":text})
async def main():
    webactor=actor("web_ai",subject);botactor=actor("bot_ai","111")
    assert webactor["id"]!=botactor["id"] and not mcp_store.service_settings("main")["keys"]
    for action in (lambda:mcp_store.update_key("main",webactor["id"],role="read"),lambda:mcp_store.rotate_key("main",webactor["id"]),lambda:mcp_store.delete_key("main",webactor["id"])):
        try:action()
        except mcp_store.AccessError:pass
        else:raise AssertionError("internal key visible to MCP administration")
    a=await submit("web_ai",subject,"web send")
    assert not fake.sent
    # Turning off external MCP does not affect independent AI entry or approvals.
    mcp_store.set_enabled("main",False)
    assert mcp_store.approval_status(webactor,a["id"])["status"]=="pending"
    claim=mcp_store.claim_approval("main",a["id"])
    assert (await mcp_tools.execute_approval(web,claim))["status"]=="done" and fake.sent==["web send"]
    a=await submit("bot_ai","111","bot send")
    try:mcp_store.approval_status(actor("bot_ai","222"),a["id"])
    except mcp_store.AccessError:pass
    else:raise AssertionError("another user accessed Bot approval")
    c=mcp_store.claim_approval("main",a["id"])
    db.write("UPDATE settings SET value='[222]' WHERE key='allowed_ids'")
    assert (await mcp_tools.execute_approval(web,c))["status"]=="failed" and len(fake.sent)==1
    a=await submit("web_ai",subject,"logout send")
    db.logout(token)
    try:mcp_store.claim_approval("main",a["id"])
    except mcp_store.AccessError:pass
    else:raise AssertionError("revoked Web session requested send")
    token2,_=db.new_session();sub2=ai_store.web_subject(token2)
    a=await submit("web_ai",sub2,"disabled send")
    settings=cfg();settings["web"]={"enabled":False,"role":"send"}
    ai_store.save("main",settings)
    try:mcp_store.claim_approval("main",a["id"])
    except mcp_store.AccessError:pass
    else:raise AssertionError("disabled AI authorized send")
    assert len(fake.sent)==1
    print("AI shared approval, internal-key isolation, Bot subject and Web logout revocation passed")
asyncio.run(main())
