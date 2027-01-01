import asyncio, types, tempfile, os, json
from types import SimpleNamespace as N
from datetime import datetime, timezone
from pathlib import Path
from app import db,engine as m,web,link_tasks,link_download
from telethon import types as t
db.init();e=m.Engine();web.engine=e
body=b"synthetic file"
async def main():
 info={"url":"https://example.org/dl/testing.apk","name":"testing.apk","size":len(body),"kind":"files","content_type":"application/octet-stream","etag":'"test"',"last_modified":""}
 link_download.probe=lambda url,**kw:{**info,"url":url}
 def download(info,part,*,max_bytes,progress,**kw):
  progress(0,len(body));part.write_bytes(body);progress(len(body),len(body));return len(body)
 link_download.download=download
 v=await web.inspect_link(web.Link(url=info["url"]))
 assert not v.get("external") and v["items"][0]["name"]=="testing.apk"
 j=(await web.queue(web.DownloadRequest(id=v["id"],kinds=["files"])))["jobs"][0]
 assert j["account"]=="link" and "https://" not in j["peer"]
 db.set_job(j["id"],status="running");await link_tasks.run_http(e,j)
 r=db.rows("select * from jobs where id=?",(j["id"],))[0]
 assert r["status"]=="complete" and (db.DOWNLOADS/r["path"]).read_bytes()==body
 assert (await web.queue(web.DownloadRequest(id=v["id"],kinds=["files"])))["jobs"][0]["id"]==j["id"]
 # Comment IDs are resolved in the linked chat, never in the channel.
 assert m.parse_message_link("https://t.me/qa_release/120?comment=452")==("qa_release",120,452)
 assert m.parse_message_link("https://t.me/c/12345/120?single&comment=452")==(-10012345,120,452)
 for u in ("https://t.me/qa_release/120?comment=0","https://t.me/qa_release/120?comment=3&comment=4"):
  try:m.parse_message_link(u)
  except m.UserError:pass
  else:raise AssertionError(u)
 channel=t.Channel(id=12345,title="channel",photo=t.ChatPhotoEmpty(),date=datetime.now(timezone.utc),broadcast=True,access_hash=1)
 group=t.Channel(id=54321,title="discussion",photo=t.ChatPhotoEmpty(),date=datetime.now(timezone.utc),megagroup=True,access_hash=2)
 msg=N(id=452,peer_id=t.PeerChannel(54321),raw_text="",document=True,file=N(name="comment.apk",size=5))
 class FakeUser:
  async def get_entity(self,peer):return channel if peer=="qa_release" else group
  async def __call__(self,req):
   assert req.msg_id==120 and req.offset_id==453 and req.min_id==451 and req.max_id==453
   return N(messages=[msg],chats=[group])
  async def get_messages(self,ent,ids):
   assert ent is group and ids==452
   return msg
 fake=FakeUser();e.require_user=lambda:fake
 comment=await e.inspect("https://t.me/qa_release/120?comment=452")
 assert comment["peer"]==str(m.utils.get_peer_id(group)) and comment["mid"]==452 and comment["items"][0]["name"]=="comment.apk"
 msg.id=453
 try:await e.inspect("https://t.me/qa_release/120?comment=452")
 except m.UserError:pass
 else:raise AssertionError("wrong comment accepted")
 # Plain text ignored. A link preview image is not considered an attachment.
 assert m.download_kinds(N(raw_text="plain text"))==[]
 assert m.download_kinds(N(raw_text="web",media=t.MessageMediaWebPage(webpage=t.WebPageEmpty(id=1)),photo=True))==[]
 sent=[]
 class Bot:
  async def send_message(self,*a,**k):sent.append((a,k));return N(id=88)
 from app import workspaces
 bot_token="70001:"+"x"*30
 db.save_settings({"allowed_ids":[123],"bot_enabled":True,"bot_token":bot_token,"api_id":12345,"api_hash":"a"*32})
 workspaces.claim_bot(db.WORKSPACE_ID,bot_token)
 e.bot=Bot();e.bot_status="已连接";e.bot_identity={"id":"70001"};e.bot_key=(12345,"a"*32,"",True,bot_token)
 class Event:
  sender_id=123;chat_id=123;client=e.bot;message_id=88;is_private=True;grouped_id=None;raw_text="hello";media=None
  message=N(raw_text="hello",id=1)
  async def reply(self,*a,**k):sent.append((a,k))
  async def edit(self,*a,**k):sent.append((a,k))
  async def answer(self,*a,**k):sent.append((a,k))
 a=Event();await e.on_bot(a);assert not sent
 a.raw_text="Download: https://example.org/dl/another.apk";await e.on_bot(a)
 bid=next(iter(e.batches));assert len(sent[-1][1]["buttons"])==1 and len(sent[-1][1]["buttons"][0])==2
 assert len(e.batches[bid]["items"])==1 and e.batches[bid]["mask"]!=0
 a.data=(bid+":go").encode();a.message_id=89;await e.on_callback(a);assert bid in e.batches
 a.message_id=88;await e.on_callback(a);await e.on_callback(a)
 q=db.rows("select * from jobs where account='link' and status='queued'");assert len(q)==1
 await web.job_action(q[0]["id"],web.JobAction(action="cancel"))
 v=await web.inspect_link(web.Link(url="https://example.org/dl/another.apk"))
 assert (await web.queue(web.DownloadRequest(id=v["id"],kinds=["files"])))["jobs"][0]["status"]=="queued"
 print("PASS: web link and one-click Bot confirmation, no text/preview downloads, actual persistent queue and requeue")

asyncio.run(main())
