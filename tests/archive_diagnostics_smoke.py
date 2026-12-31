"""Offline source diagnostics, safe recovery and lifecycle log regression."""
import asyncio, os, tempfile, time
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace as NS
from pathlib import Path

with tempfile.TemporaryDirectory(prefix="tg-hub-archive-diag-") as tmp:
    os.environ.update(TG_HUB_DATA=tmp+"/data", TG_HUB_ARCHIVES=tmp+"/archive",TG_HUB_DOWNLOADS=tmp+"/downloads")
    from app import db, engine as m, archive_store
    from telethon import errors,types
    db.init()
    chat="-1001234567890";other="-1001234567891"
    generation=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
    for ref,title in ((chat,"QA来源"),(other,"QA其他")):
        db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(ref,title,generation))
    def row(ref=chat):return db.rows("SELECT * FROM sources WHERE chat=?",(ref,))[0]
    def count(ref=chat):return db.rows("SELECT count(*) n FROM archive_records WHERE chat=?",(ref,))[0]["n"]
    def logtext():return "\n".join(x["detail"] for x in db.rows("SELECT detail FROM events ORDER BY id"))
    def message(mid,protected=False):
        return NS(id=mid,date=datetime.now(timezone.utc),raw_text="QA-private-body",sender_id=100,noforwards=protected,out=False)
    class Fake:
        def __init__(self):
            self.entity=NS(noforwards=True,left=False,kicked=False,username="qa")
            self.calls=0;self.iters=0;self.messages=[];self.fail=None;self.change=None;self.sent=[]
        async def get_entity(self,ref):
            self.calls+=1
            if self.change:self.change()
            if self.fail:raise self.fail
            if ref==-100999:return types.PeerChannel(999)
            return self.entity
        async def iter_messages(self,ent,**kwargs):
            self.iters+=1
            raise AssertionError("health/repair must never read chat history")
            yield  # Preserve async-generator signature for a forbidden call.
        async def send_message(self,*args,**kwargs):self.sent.append(args)
    async def qa():
        e=m.Engine();fake=Fake();e.user=fake;e.user_status="已连接";e._archive_ready(fake,force=True)
        result=await e._check_archive_source(row())
        assert not result["ok"] and result["status"]=="error" and m.ARCHIVE_PROTECTED in result["detail"]
        assert m.ARCHIVE_PROTECTED in row()["last_error"] and fake.iters==0 and count()==0
        assert "QA来源" in logtext() and chat in logtext() and "自动检查" in logtext()
        # Auto checks obey backoff, and stale event cache must not bypass it.
        n=fake.calls;assert (await e._check_archive_source(row()))["status"]=="waiting" and fake.calls==n
        await e.on_user(NS(message=message(1),chat_id=int(chat),chat=NS(noforwards=False)))
        assert count()==0
        # Manual retry may recheck permission, but never archive protected data.
        result=await e.retry_archive_source(chat)
        assert result["status"]=="error" and fake.iters==0
        n=fake.calls;assert (await e.retry_archive_source(chat))["status"]=="waiting" and fake.calls==n
        fake.entity.noforwards=False;fake.messages=[message(1),message(2,True)]
        e.archive_manual_at[chat]["at"]-=11
        result=await e.retry_archive_source(chat)
        assert result["ok"] and result["scanned"]==0 and result["added"]==0 and fake.iters==0 and count()==0
        assert row()["last_error"]=="" and row()["last_checked_at"] and row()["last_id"]==0
        saved_checked=row()["last_checked_at"]
        fake.messages=[]
        assert (await e._check_archive_source(row()))["ok"]
        assert row()["last_checked_at"]==saved_checked
        from app import web
        prior_engine=web.engine;web.engine=e
        try:
            visible=next(r for r in web.source_snapshot() if r["chat"]==chat)
            assert visible["last_checked_at"]==e.archive_checked[chat][1]
        finally:web.engine=prior_engine
        old_utcnow=db.utcnow
        db.utcnow=lambda:(datetime.fromisoformat(saved_checked)+timedelta(minutes=6)).isoformat()
        try:
            assert (await e._check_archive_source(row()))["ok"]
            assert row()["last_checked_at"]!=saved_checked
        finally:db.utcnow=old_utcnow
        assert count()==0 and fake.iters==0
        await e.on_user(NS(message=message(3),chat_id=int(chat),chat=NS(noforwards=False)))
        assert count()==1 and "来源已恢复" in logtext()
        # A protected event immediately marks source once. It cannot push the
        # retry deadline forward for every message, and never stores its body.
        await e.on_user(NS(message=message(4),chat_id=int(chat),chat=NS(noforwards=True)))
        due=e.archive_retry[chat];n=len(db.rows("SELECT id FROM events"));assert m.ARCHIVE_PROTECTED in row()["last_error"]
        await e.on_user(NS(message=message(5),chat_id=int(chat),chat=NS(noforwards=True)))
        assert e.archive_retry[chat]==due and len(db.rows("SELECT id FROM events"))==n and count()==1
        # Genuine FloodWait is shared by archive sources; manual or automatic
        # checks cannot force another request before its deadline.
        e.archive_manual_at[chat]["at"]-=11;fake.fail=errors.FloodWaitError(request=None,capture=120)
        result=await e.retry_archive_source(chat)
        assert not result["ok"] and result["retry_after"]>=119
        n=fake.calls
        assert (await e.retry_archive_source(other))["status"]=="waiting"
        assert (await e._check_archive_source(row(other)))["status"]=="waiting" and fake.calls==n
        e.archive_flood_until=0;fake.fail=None
        # A stale-generation failure cannot overwrite a changed source.
        old=row(other)
        def change():
            db.write("UPDATE sources SET archive_started_at=?,last_error='new generation' WHERE chat=?",(datetime.now(timezone.utc).isoformat(),other))
            fake.entity.noforwards=True
        fake.change=change
        result=await e._check_archive_source(old,manual=True)
        assert result["status"]=="busy" and row(other)["last_error"]=="new generation"
        fake.change=None;fake.entity.noforwards=False
        fake.fail=m.UserError("https://secret.example/path?token=DO_NOT_LEAK")
        result=await e._check_archive_source(row(other),manual=True)
        assert result["status"]=="error" and "DO_NOT_LEAK" not in result["detail"] and "DO_NOT_LEAK" not in logtext()
        fake.fail=None
        # Forward lifecycle uses actual configured metadata and never logs
        # payload, prefix, URL button contents, or credential values.
        db.write("UPDATE sources SET enabled=0 WHERE chat=?",(other,))
        db.save_settings({"forward_enabled":True})
        db.write("INSERT INTO rules(id,name,source,target,include,exclude,prefix,enabled) VALUES(?,?,?,?,?,?,?,1)",("rule-qa","QA规则",other,"-100999","","","QA-secret-prefix"))
        msg=message(12);msg.buttons=[]
        await e.on_user(NS(message=msg,chat_id=int(other),chat=NS(noforwards=False)))
        assert fake.sent and "QA规则" in logtext() and "转发完成" in logtext()
        assert "QA-private-body" not in logtext() and "QA-secret-prefix" not in logtext()
        # New source metadata, not stale event flags, controls prefix-copying.
        fake.entity.noforwards=True;sent=len(fake.sent)
        await e.on_user(NS(message=message(13),chat_id=int(other),chat=NS(noforwards=False)))
        assert len(fake.sent)==sent and m.ARCHIVE_PROTECTED in logtext()
        # Simulated worker logs the failed job without URL/signature leakage.
        job=db.enqueue("user",chat,44,"files","QA-file https://example.test/a?token=DO_NOT_LEAK",1024)
        async def failed(j,cli):db.set_job(j["id"],status="failed",error="下载不完整，可重试")
        e.run_job=failed
        # Registry disk write guard is irrelevant to the isolated synthetic DB.
        old_allowed=m.registry.writes_allowed;m.registry.writes_allowed=lambda wid:True
        task=asyncio.create_task(e.download_loop())
        try:
            for _ in range(40):
                if "下载不完整，可重试" in logtext():break
                await asyncio.sleep(.05)
            assert "下载不完整，可重试" in logtext() and job["id"] in logtext() and "DO_NOT_LEAK" not in logtext()
        finally:
            task.cancel();await asyncio.gather(task,return_exceptions=True);m.registry.writes_allowed=old_allowed
        assert "DO_NOT_LEAK" not in m.diagnostic_label("filename token=DO_NOT_LEAK")
        print("PASS archive protection/recovery, generation safety, flood cooldown, event safety, safe logs and mock download/forward")
    asyncio.run(qa())
