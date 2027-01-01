"""Upgrade a synthetic archive made by the actual 1.1.0 source."""
import os,subprocess,sys,json
from pathlib import Path
from datetime import datetime,timedelta,timezone
from app import db,archive_store as a
old=os.environ.get("TG_HUB_QA_OLD_SOURCE")
assert old and Path(old).is_dir()
seed=r"""
from datetime import datetime,timedelta,timezone
from app import db,archive_store as a
db.init()
now=datetime.now(timezone.utc);chat="-1007000012345";gen=(now-timedelta(hours=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA",gen))
assert a.put("live","",chat,"QA",1,now,"QA","old visible","texts")
assert a.put("live","",chat,"QA",2,now,"QA","old hidden","texts")
assert a.flush()
with db.conn() as c:
    c.execute("INSERT INTO archive_hidden VALUES('live','',?,2)",(chat,))
assert a.put("live","",chat,"QA",3,now,"QA","old pending","texts")
assert db.rows("SELECT * FROM archive_dirty")
"""
subprocess.run([sys.executable,"-c",seed],cwd=old,env={**os.environ,"PYTHONPATH":old},check=True)
def snapshot():
    return {str(p):(p.stat().st_ino,p.stat().st_mtime_ns,p.read_bytes()) for p in a.ROOT.rglob("*.txt")}
before=snapshot();assert before
db.init()
assert db.rows("SELECT count(*) n FROM archive_records")[0]["n"]==3
assert a.source_rows()[0]["live_count"]==2
assert not db.rows("SELECT * FROM archive_dirty")
assert snapshot()==before
now=datetime.now(timezone.utc)
assert a.put("live","","-1007000012345","QA",4,now,"QA","new after upgrade","texts")
a.flush()
assert a.source_rows()[0]["live_count"]==3
assert snapshot()==before
assert a.clear_live("-1007000012345")==4
assert snapshot()==before
print("PASS actual 1.1.0 archive upgrade, DB records/hidden/dirty migration and legacy TXT untouched")
