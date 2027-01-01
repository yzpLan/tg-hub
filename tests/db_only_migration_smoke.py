"""Upgrade synthetic 1.1.1 database and obsolete settings using actual prior code."""
import os,subprocess,sys,json
from pathlib import Path
from datetime import datetime,timezone
from app import db,archive_store as a,ai_store
old=os.environ.get("TG_HUB_QA_OLD_SOURCE")
assert old and Path(old).is_dir()
seed=r"""
from datetime import datetime,timedelta,timezone
from app import db,archive_store as a,ai_store
db.init()
now=datetime.now(timezone.utc);chat="-1007000012345";gen=(now-timedelta(hours=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA",gen))
assert a.put("live","",chat,"QA",1,now,"QA","old visible","texts")
assert a.put("live","",chat,"QA",2,now,"QA","old hidden","texts")
with db.conn() as c:
    c.execute("INSERT INTO archive_hidden VALUES('live','',?,2)",(chat,))
    c.execute("INSERT INTO events(date,level,kind,detail) VALUES('2000-01-01T00:00:00+00:00','info','qa','retained logs')")
db.save_settings({"log_retention_days":1,"automation_log_retention_days":1,"max_file_mib":1,"archive_default_retention":17,"archive_projection_minutes":12})
ai_store.save("main",{"base_url":"https://example.test/v1/","model":"qa","api_key":"synthetic-key","role":"read","web_enabled":False,"bot_enabled":False})
# Prior code held visible Web AI turns in process memory only. It exits now;
# the upgrade must not invent a history record from that volatile state.
from app import ai_service
import time
ai_service.SESSIONS[("main","legacy","synthetic","1")]={"messages":[{"role":"user","content":"old volatile question"},{"role":"assistant","content":"old volatile answer"}],"at":time.monotonic()}

# Dev.4 already supports durable Web history. Seed genuine synthetic rows
# through that old store when present; earlier versions had no store.
try:from app import ai_history
except ImportError:ai_history=None
if ai_history is not None:
    tid,_=ai_history.start(db,"legacy_web_turn_123",{"id":"test","revision":1},"old durable web question")
    ai_history.finish(db,tid,"completed","old durable web answer",{"tool_calls":0})

"""
subprocess.run([sys.executable,"-c",seed],cwd=old,env={**os.environ,"PYTHONPATH":old},check=True)
db.init()
legacy=db.rows("SELECT question,answer,source,telegram_owner_id FROM ai_web_history")
had_durable=(Path(old)/"app"/"ai_history.py").exists()
assert legacy==([{"question":"old durable web question","answer":"old durable web answer","source":"web","telegram_owner_id":""}] if had_durable else [])
# Rollback dev.4 reader selects only its historic Web owner namespace.
if had_durable:
    from app import ai_history
    tid,_=ai_history.start(db,"telegram:synthetic",{"id":"test-bot","revision":1},"new linked Bot question","telegram","111")
    ai_history.finish(db,tid,"completed","new linked Bot answer",{"tool_calls":0},"telegram","111")
    verify="from app import db,ai_history; p=ai_history.page(db); assert [m['content'] for m in p['messages']]==['old durable web question','old durable web answer']"
    subprocess.run([sys.executable,"-c",verify],cwd=old,env={**os.environ,"PYTHONPATH":old},check=True)
    assert len(ai_history.page(db,owner="111")["messages"])==4
    assert len(ai_history.page(db,owner="222")["messages"])==2
assert db.rows("SELECT count(*) n FROM archive_records")[0]["n"]==2
assert a.source_rows()[0]["live_count"]==1
cfg=db.settings();assert not ({"max_file_mib","log_retention_days","automation_log_retention_days"}&cfg.keys())
assert cfg["archive_default_retention"]==17 and cfg["archive_projection_minutes"]==12
assert db.rows("SELECT * FROM events WHERE detail='retained logs'")
assert ai_store.provider("main")=={"base_url":"https://example.test/v1","model":"qa","api_key":"synthetic-key","max_output_tokens":0,"question_timeout_seconds":300}
assert ai_store.draft_provider("main",{"base_url":"https://EXAMPLE.test:443/v1/"})["api_key"]=="synthetic-key"
assert ai_store.draft_provider("main",{"base_url":"https://example.test/v2"})["api_key"]==""
assert a.put("live","","-1007000012345","QA",3,datetime.now(timezone.utc),"QA","new after upgrade","texts")
a.flush()
assert a.source_rows()[0]["live_count"]==2
assert not Path(os.environ["TG_HUB_ARCHIVES"]).exists()
print("PASS prior-source upgrade: old settings ignored, archive records/hidden state/logs retained, AI key address binding, no TXT dependency, old volatile AI history not fabricated, durable Web history retained, old reader cannot see new Bot rows")
