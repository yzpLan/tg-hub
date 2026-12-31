"""Shared dialog cache: synthetic Telegram client; no actual network access."""
import asyncio, importlib, json, sys, types
from pathlib import Path
from types import SimpleNamespace
from app import db,workspaces as registry
from app.engine import Engine,UserError
assert not db.DB.exists()
db.init()
registry.claim_user("main",{"id":"123456","username":"qa","name":"QA"})
def dialog(id,name,protected=False,left=False):
    return SimpleNamespace(id=id,name=name,entity=SimpleNamespace(noforwards=protected,left=left,kicked=False),is_group=True,is_channel=False)
class Fake:
    def __init__(self):
        self.reads=0;self.items=[dialog(-1001,"QA alpha"),dialog(-1002,"QA beta"),dialog(-1003,"restricted",True),dialog(-1004,"left",left=True),dialog(-1001,"duplicate")]
        self.fail=False;self.hook=None;self.active=True
    async def iter_dialogs(self,limit):
        self.reads+=1
        assert limit==300
        for d in self.items:
            if self.hook:await self.hook()
            if self.fail:raise RuntimeError("synthetic failure")
            yield d
    def is_connected(self):return self.active
    async def is_user_authorized(self):return True
    async def log_out(self):self.active=False;return True
async def rejected(fn):
    try:await fn()
    except UserError:return
    raise AssertionError("expected safe failure")
async def run():
    e=Engine();cli=Fake();e.user=cli;e.user_status="已连接";e.user_identity={"id":"123456"}
    assert e.cached_dialogs()=={"items":[],"updated_at":None}
    assert cli.reads==0
    result=await e.dialogs()
    assert cli.reads==1 and [x["title"] for x in result["items"]]==["QA alpha","QA beta"]
    assert e.cached_dialogs()==result and Engine().cached_dialogs()==result and cli.reads==1
    cli.items=[dialog(-1005,"Updated")]
    saved=await e.dialogs()
    assert len(saved["items"])==1 and saved["items"][0]["title"]=="Updated" and cli.reads==2
    cli.fail=True
    await rejected(e.dialogs)
    assert e.cached_dialogs()==saved
    cli.fail=False
    async def switch():e.user_status="退出登录中"
    cli.hook=switch
    await rejected(e.dialogs)
    assert e.cached_dialogs()==saved
    cli.hook=None;e.user_status="已连接"
    entered=asyncio.Event();release=asyncio.Event()
    async def block():entered.set();await release.wait()
    cli.hook=block
    task=asyncio.create_task(e.dialogs());await entered.wait()
    await rejected(e.dialogs)
    release.set();await task
    # Independent database for the second account (no cached first-account data).
    wid=registry.create("QA secondary")
    pkgname="_cache_workspace_"+wid
    pkg=types.ModuleType(pkgname);pkg.__path__=[str(Path(__file__).resolve().parent.parent/"app")];pkg.__package__=pkgname;pkg.WORKSPACE_ID=wid
    sys.modules[pkgname]=pkg
    mod=importlib.import_module(pkgname+".db");mod.init()
    registry.claim_user(wid,{"id":"555555","username":"qa2","name":"QA 2"})
    eng=importlib.import_module(pkgname+".engine").Engine()
    assert eng.cached_dialogs()=={"items":[],"updated_at":None}
    assert e.cached_dialogs()["items"][0]["title"]=="Updated"
    await e.logout_personal()
    assert e.cached_dialogs()=={"items":[],"updated_at":None}
    assert not db.rows("SELECT * FROM dialog_cache")
asyncio.run(run())
print("PASS manual refresh only, persistent workspace cache, forbidden dialog exclusion, failed/concurrent refresh safety, account isolation, logout cleanup")
