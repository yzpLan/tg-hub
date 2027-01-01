"""No network: actual health-loop tick, live-event and manual retry paths."""
import asyncio,os,tempfile
from unittest.mock import patch
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace as NS

with tempfile.TemporaryDirectory(prefix="tg-hub-health-") as tmp:
    os.environ.update(TG_HUB_DATA=tmp+"/data",TG_HUB_ARCHIVES=tmp+"/archive",TG_HUB_DOWNLOADS=tmp+"/downloads")
    from app import db,engine as m,archive_store
    from telethon import errors
    db.init()
    chats=[str(-1001234500-i) for i in range(14)]
    gen=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
    for chat in chats:db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA",gen))
    def row(chat):return db.rows("SELECT * FROM sources WHERE chat=?",(chat,))[0]
    class Fake:
        def __init__(self):
            self.calls=[];self.protected=set();self.flood=False
            self._sender=NS(_state=NS(id=1,time_offset=0),_transport_connected=lambda:True)
        async def get_entity(self,ref):
            self.calls.append(str(ref))
            if self.flood:raise errors.FloodWaitError(request=None,capture=120)
            return NS(noforwards=str(ref) in self.protected,left=False,kicked=False,username="qa")
        async def iter_messages(self,*a,**kw):
            raise AssertionError("health must not request history")
            yield
        async def get_messages(self,*a,**kw):raise AssertionError("health must not request history")
    async def main():
        e=m.Engine();fake=Fake();e.user=fake;e.user_status="已连接";e._archive_ready(fake,force=True)
        # Simulate time without mocking asyncio's event loop clock.
        clock=[1000.0]
        with patch.object(m,"time",NS(monotonic=lambda:clock[0])):
            pending=[]
            async def tick(offset):
                clock[0]=1000+offset
                await e._archive_health_tick(pending)
                e._commit_archive_checks(pending)
            for t in range(0,3600,15):await tick(t)
            assert len(fake.calls)==14*12,(len(fake.calls),fake.calls)
            assert all(fake.calls.count(chat)==12 for chat in chats)
            assert all(row(chat)["last_checked_at"] for chat in chats)
            # A newly enabled source changes generation and checks now.
            chat=chats[0];was=len(fake.calls)
            db.write("UPDATE sources SET archive_started_at=? WHERE chat=?",((datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat(),chat))
            await tick(3586);assert len(fake.calls)==was+1
            # Manual repair bypasses the healthy cadence, but retains its own cooldown.
            was=len(fake.calls);assert (await e.retry_archive_source(chat))["ok"]
            assert len(fake.calls)==was+1
            assert (await e.retry_archive_source(chat))["status"]=="waiting"
            await tick(3587);assert len(fake.calls)==was+1
            # Reconnect invalidates all successful checks, no history access.
            fake._sender._state.id=2;e._archive_reconnected(fake)
            was=len(fake.calls);await tick(3588);assert len(fake.calls)==was+14
            # Protected event is rejected immediately although routine check
            # isn't due; manual recovery remains available without backfill.
            message=NS(id=1,date=datetime.now(timezone.utc),raw_text="synthetic",sender_id=100,noforwards=False,out=False)
            fake.protected.add(chat)
            await e.on_user(NS(message=message,chat_id=int(chat),chat=NS(noforwards=True)))
            assert m.ARCHIVE_PROTECTED in row(chat)["last_error"]
            assert not archive_store.has_live(chat,1)
            was=len(fake.calls);await tick(3589);assert len(fake.calls)==was
            fake.protected.clear();clock[0]+=11
            assert (await e.retry_archive_source(chat))["ok"]
            assert row(chat)["last_error"]==""
            assert not archive_store.has_live(chat,1)
            # FloodWait is never bypassed even on a reconnect/unverified generation.
            fake.flood=True;clock[0]+=11
            assert not (await e.retry_archive_source(chat))["ok"]
            was=len(fake.calls);fake._sender._state.id=3;e._archive_reconnected(fake)
            await e._archive_health_tick([]);assert len(fake.calls)==was
            assert (await e.retry_archive_source(chats[1]))["status"]=="waiting"
            assert len(fake.calls)==was
            fake.flood=False;clock[0]+=121
            await e._archive_health_tick([])
            assert len(fake.calls)>was
        print("PASS 14 healthy sources 168 checks/hour versus 840, prompt generation/reconnect, protection, manual retry and FloodWait; no history reads")
    asyncio.run(main())
