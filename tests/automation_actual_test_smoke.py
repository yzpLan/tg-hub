"""Synthetic actual automation test; no Telegram network or real account."""
import asyncio
from types import SimpleNamespace
from app import db
from app.engine import Engine,UserError
from app import automation_test as at
assert not db.DB.exists()
db.init()
db.save_settings({"api_id":123,"api_hash":"a"*32,"user_enabled":True,"forward_enabled":False,"schedule_enabled":False})
e=Engine();e.user_key=(123,"a"*32,"",True);e.user_status="已连接";e.user_identity={"id":"12345"}
at.utils.get_peer_id=lambda ent:int(ent.id)
at.utils.get_display_name=lambda ent:ent.title
def msg(mid,text,out=False,protected=False):
    return SimpleNamespace(id=mid,raw_text=text,out=out,noforwards=protected,media=None,edit_date=None,buttons=[])
class Fake:
    def __init__(self):
        self.source=SimpleNamespace(id=-100011,title="QA source",noforwards=False)
        self.target=SimpleNamespace(id=-100022,title="QA target",noforwards=False)
        self.messages=[msg(5,"TEST private",protected=True),msg(4,"TEST outbound",out=True),msg(3,"other"),msg(2,"TEST exact synthetic message"),msg(1,"TEST earlier")]
        self.calls=[];self.error=False
    async def get_entity(self,ref):
        if str(ref) in ("-100011","ExampleSource"):return self.source
        if str(ref) in ("-100022","ExampleTarget"):return self.target
        raise UserError("unknown peer")
    async def iter_messages(self,ent,limit):
        assert ent is self.source and limit==50
        for m in self.messages[:limit]:yield m
    async def get_messages(self,ent,ids):
        assert ent is self.source
        return next((m for m in self.messages if m.id==ids),None)
    async def send_message(self,target,body,**kw):
        assert target is self.target
        self.calls.append(("send",body))
        if self.error:raise TimeoutError()
        return SimpleNamespace(id=789)
    async def forward_messages(self,target,msg):
        assert target is self.target
        self.calls.append(("forward",msg.id))
        if self.error:raise TimeoutError()
        return SimpleNamespace(id=790)
cli=Fake();e.user=cli;service=at.AutomationTest(e)
db.write("INSERT INTO schedules(id,name,target,message,cron,enabled) VALUES(?,?,?,?,?,0)",("existing","QA","-100022","ORIGINAL","0 8 * * *"))
assert db.reserve("sched:existing:old","schedule")
db.finish("sched:existing:old","sent")
before=db.rows("SELECT * FROM dispatch")
cfg=db.settings()
async def reject(fn):
    try:await fn()
    except UserError:return
    raise AssertionError("unsafe operation unexpectedly accepted")
async def main():
    sched={"kind":"schedule","name":"QA task","target":"-100022","cron":"0 9 * * *","message":"TEST schedule body"}
    r=await service.prepare(sched,"qa")
    assert r["text"]=="TEST schedule body" and r["target"]["id"]=="-100022" and not cli.calls
    await reject(lambda:service.send(r["token"],"wrong",True))
    await reject(lambda:service.send(r["token"],"qa",False))
    result=await service.send(r["token"],"qa",True)
    assert result["ok"] and result["message_id"]==789 and cli.calls==[("send","TEST schedule body")]
    await reject(lambda:service.send(r["token"],"qa",True))
    fwd={"kind":"forward","name":"QA rule","source":"-100011","target":"-100022","include":"TEST","exclude":"earlier","prefix":"","message_ref":""}
    r=await service.prepare(fwd,"qa")
    assert r["source_message_id"]==2 and r["text"]=="TEST exact synthetic message" and len(cli.calls)==1
    await reject(lambda:service.send(r["token"],"qa",True)) # cooldown prevents rapid repeat
    service.last_send=None
    assert (await service.send(r["token"],"qa",True))["ok"] and cli.calls[-1]==("forward",2)
    await reject(lambda:service.prepare({**fwd,"message_ref":"https://t.me/ExampleTarget/2"},"qa"))
    await reject(lambda:service.prepare({**fwd,"message_ref":"5"},"qa"))
    await reject(lambda:service.prepare({**fwd,"message_ref":"4"},"qa"))
    await reject(lambda:service.prepare({**fwd,"message_ref":"3"},"qa"))
    await reject(lambda:service.prepare({**fwd,"message_ref":"1"},"qa")) # exclude match
    r=await service.prepare({**fwd,"prefix":"/TEST","message_ref":"https://t.me/ExampleSource/2"},"qa")
    assert r["text"]=="/TEST\nTEST exact synthetic message"
    service.last_send=None
    assert (await service.send(r["token"],"qa",True))["ok"] and cli.calls[-1]==("send",r["text"])
    r=await service.prepare(fwd,"qa");cli.messages[3].raw_text="TEST edited"
    service.last_send=None
    await reject(lambda:service.send(r["token"],"qa",True));assert len(cli.calls)==3
    r=await service.prepare(fwd,"qa");cli.source.noforwards=True
    await reject(lambda:service.send(r["token"],"qa",True));assert len(cli.calls)==3
    await reject(lambda:service.prepare(fwd,"qa"));cli.source.noforwards=False
    r=await service.prepare(sched,"qa");e.user_identity={"id":"different"}
    await reject(lambda:service.send(r["token"],"qa",True));e.user_identity={"id":"12345"}
    r=await service.prepare(sched,"qa");cli.error=True
    result=await service.send(r["token"],"qa",True)
    assert not result["ok"] and result["status"]=="uncertain" and len(cli.calls)==4
    await reject(lambda:service.send(r["token"],"qa",True));assert len(cli.calls)==4
    assert db.rows("SELECT * FROM dispatch")==before and db.settings()==cfg
    assert db.rows("SELECT message,enabled,cron FROM schedules")==[{"message":"ORIGINAL","enabled":0,"cron":"0 8 * * *"}]
    logs=" ".join(x["detail"] for x in db.rows("SELECT detail FROM events"))
    assert "实际测试成功" in logs and "结果未确认" in logs and "TEST schedule body" not in logs and "TEST exact synthetic message" not in logs
    print("PASS explicit one-use actual send/forward, selected message and prefix, protected/changed source rejection, account/CSRF, cooldown, uncertain no retry, unchanged automation settings")
asyncio.run(main())
