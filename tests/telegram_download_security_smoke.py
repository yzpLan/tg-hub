"""Real Engine.run_job synthetic Telegram download inode/path security."""
import asyncio,os
from datetime import datetime,timezone
from types import SimpleNamespace as NS
from app import db,engine
db.init()
BLOCK=512*1024
class Fake:
    def __init__(self,mid,kind,content,swap=None):
        self.content=content;self.swap=swap;self.offset=None;self.used_fd=False
        self.msg=NS(id=mid,date=datetime.now(timezone.utc),raw_text="text",media=NS(),file=NS(name=f"item-{mid}.bin",size=len(content)),document=True if kind=="files" else None,photo=True if kind=="photos" else None)
    async def get_entity(self,peer):return NS()
    async def get_messages(self,ent,ids):return self.msg
    async def download_media(self,msg,file,progress_callback):
        self.used_fd=hasattr(file,"fileno")
        assert self.used_fd
        if self.swap:self.swap()
        file.write(self.content);progress_callback(len(self.content),len(self.content))
    async def iter_download(self,media,offset,request_size,file_size):
        self.offset=offset
        if self.swap:self.swap()
        for start in range(offset,len(self.content),request_size):yield self.content[start:start+request_size]
def new(mid,kind="files",content=b"abc"):
    j=db.enqueue("user","-123",mid,kind,f"qa-{mid}.bin",len(content));db.set_job(j["id"],status="running")
    return j,db.ensure_download_kind(kind)/(".tg-"+j["id"]+".part")
def row(j):return db.rows("SELECT * FROM jobs WHERE id=?",(j["id"],))[0]
async def main():
    e=engine.Engine()
    root=db.DOWNLOADS;victim=root/"unsafe-victim"
    victim.write_bytes(b"DO NOT MODIFY")
    for i,kind in ((1,"files"),(2,"photos"),(3,"texts")):
        j,part=new(i,kind);part.symlink_to(victim)
        cli=Fake(i,kind,b"abc")
        await e.run_job(j,cli)
        assert row(j)["status"]=="failed" and victim.read_bytes()==b"DO NOT MODIFY" and part.is_symlink(),row(j)
        part.unlink()
        j,part=new(i+10,kind);os.link(victim,part)
        await e.run_job(j,Fake(i+10,kind,b"abc"))
        assert row(j)["status"]=="failed" and victim.read_bytes()==b"DO NOT MODIFY" and part.stat().st_ino==victim.stat().st_ino
        part.unlink()
    # Normal files remain resumable, with alignment and full SHA/size.
    content=b"a"*BLOCK+b"b"*1000;j,part=new(40,"files",content)
    part.write_bytes(content[:BLOCK+100]);cli=Fake(40,"files",content)
    await e.run_job(j,cli);r=row(j)
    assert r["status"]=="complete" and cli.offset==BLOCK and (root/r["path"]).read_bytes()==content and not part.exists(),r
    # Media download gets an open file, never path. Race replacement cannot
    # overwrite the external file or publish attacker-substituted contents.
    j,part=new(41,"photos",b"photo")
    await e.run_job(j,Fake(41,"photos",b"photo"));r=row(j)
    assert r["status"]=="complete" and (root/r["path"]).read_bytes()==b"photo",r
    j,part=new(42,"photos",b"photo")
    def swap():part.unlink();part.symlink_to(victim)
    await e.run_job(j,Fake(42,"photos",b"photo",swap));r=row(j)
    assert r["status"]=="failed" and victim.read_bytes()==b"DO NOT MODIFY" and part.is_symlink() and not r["path"],r
    j,part=new(43,"files",b"fresh")
    def hard_swap():part.unlink();os.link(victim,part)
    await e.run_job(j,Fake(43,"files",b"fresh",hard_swap));r=row(j)
    assert r["status"]=="failed" and victim.read_bytes()==b"DO NOT MODIFY" and part.stat().st_ino==victim.stat().st_ino and not r["path"],r
    # Same-content existing final regular file is safely reused.
    j,part=new(44,"files",b"dedup");dest=part.parent/"item-44.bin";dest.write_bytes(b"dedup")
    await e.run_job(j,Fake(44,"files",b"dedup"));r=row(j)
    assert r["status"]=="complete" and root/r["path"]==dest and dest.read_bytes()==b"dedup"
    print("PASS Telegram engine download symlink/hardlink denial, photo path race, aligned file resume, fd publication and dedup")
asyncio.run(main())
