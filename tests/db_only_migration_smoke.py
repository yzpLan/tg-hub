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
"""
subprocess.run([sys.executable,"-c",seed],cwd=old,env={**os.environ,"PYTHONPATH":old},check=True)
db.init()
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
print("PASS actual 1.1.1 upgrade: old settings ignored, archived records/hidden state/logs retained, AI key address binding, no TXT dependency")
