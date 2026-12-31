import asyncio, types, tempfile, os, json
from types import SimpleNamespace as N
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
 # Plain text ignored. A link preview image is not considered an attachment.
 assert m.download_kinds(N(raw_text="plain text"))==[]
 assert m.download_kinds(N(raw_text="web",media=t.MessageMediaWebPage(webpage=t.WebPageEmpty(id=1)),photo=True))==[]
 sent=[]
 class Bot:
  async def send_message(self,*a,**k):sent.append((a,k))
 e.bot=Bot();e.bot_status="已连接";db.save_settings({"allowed_ids":[123],"bot_enabled":True})
 class Event:
  sender_id=123;is_private=True;grouped_id=None;raw_text="hello";media=None
  message=N(raw_text="hello",id=1)
  async def reply(self,*a,**k):sent.append((a,k))
  async def edit(self,*a,**k):sent.append((a,k))
  async def answer(self,*a,**k):sent.append((a,k))
 a=Event();await e.on_bot(a);assert not sent
 a.raw_text="Download: https://example.org/dl/another.apk";await e.on_bot(a)
 bid=next(iter(e.batches));assert len(sent[-1][1]["buttons"])==1 and len(sent[-1][1]["buttons"][0])==2
 assert len(e.batches[bid]["items"])==1 and e.batches[bid]["mask"]!=0
 a.data=(bid+":go").encode();await e.on_callback(a)
 q=db.rows("select * from jobs where account='link' and status='queued'");assert len(q)==1
 await web.job_action(q[0]["id"],web.JobAction(action="cancel"))
 v=await web.inspect_link(web.Link(url="https://example.org/dl/another.apk"))
 assert (await web.queue(web.DownloadRequest(id=v["id"],kinds=["files"])))["jobs"][0]["status"]=="queued"
 print("PASS: web link and one-click Bot confirmation, no text/preview downloads, actual persistent queue and requeue")

asyncio.run(main())
