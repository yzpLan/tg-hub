"""Isolated direct projection append, fallback and interrupted write regression."""
import os
import subprocess
import sys
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch
from app import db,archive_store as a

assert not db.DB.exists()
db.init()
chat="-1001234567890"
stamp=datetime.now(timezone.utc)-timedelta(hours=1)
gen=(stamp-timedelta(minutes=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"synthetic",gen))
def add(mid,offset,text,method="event"):
    return a.put("live","",chat,"synthetic",mid,stamp+timedelta(seconds=offset),"QA",text,"texts",require_enabled=True,generation=gen,ingest_method=method,replayable=method=="event")
def current_path():
    row=db.rows("SELECT * FROM archive_file_stats WHERE chat=?",(chat,))[0]
    name=db.rows("SELECT folder FROM archive_folders WHERE chat=?",(chat,))[0]["folder"]
    return a.file_path(row,name)
def expected():
    rows=db.rows("SELECT * FROM archive_records r WHERE chat=? AND NOT EXISTS(SELECT 1 FROM archive_hidden h WHERE h.scope=r.scope AND h.batch=r.batch AND h.chat=r.chat AND h.mid=r.mid) ORDER BY date,mid",(chat,))
    return "".join(a.log_text(x,a.zone(),False) for x in rows).encode("utf-8")
def project(mode=None):
    modes=[]
    original=a.write_projection
    def observed(*args,**kwargs):
        result=original(*args,**kwargs);modes.append(result);return result
    with patch.object(a,"write_projection",observed):
        assert a.flush()==1
    if mode:assert modes==[mode],modes
    assert not a.pending()
    assert current_path().read_bytes()==expected()

with db.runtime_wal():
    assert add(1,10,"initial")
    project("rewrite")
    path=current_path();inode=path.stat().st_ino
    assert add(2,20,"next")
    project("append")
    assert path.stat().st_ino==inode
    assert add(3,15,"out of order")
    project("rewrite")
    assert path.stat().st_ino!=inode
    assert not add(1,10,"edited","edit")
    project("rewrite")
    assert a.delete_live_message(chat,3)==1
    project("rewrite")
    # An external edit is not a trusted projection even if appended bytes
    # happen to match the next incoming message's eventual output.
    assert add(4,30,"external")
    path.write_bytes(expected())
    project("unchanged")
    assert add(5,40,"after change")
    path.write_bytes(path.read_bytes()+b"junk")
    project("rewrite")
    # Failed writes never clear the durable intent or reuse the stale cache.
    assert add(6,50,"partial write")
    def interrupted(path,before,old,payload,**kwargs):
        with path.open("ab") as fp:
            fp.write(payload[len(old):len(old)+3]);fp.flush();os.fsync(fp.fileno())
        raise OSError("simulated interrupted append")
    with patch.object(a,"_append_projection",interrupted):
        assert a.flush()==0
    assert a.pending()==1
    assert path.read_bytes()!=expected()
    project("rewrite")
    # Restart with a partial append from a new process: durable dirty row
    # survives an os._exit without running transaction/worker finalizers.
    assert add(7,60,"before child")
    project("append")
    # Child builds its own first projection, then crashes on subsequent append.
    code="""from app import db,archive_store as a
from datetime import datetime,timedelta
import os
chat=%r
gen=%r
stamp=datetime.fromisoformat(%r)
def add(mid,offset):
    assert a.put('live','',chat,'synthetic',mid,stamp+timedelta(seconds=offset),'QA','child crash','texts',require_enabled=True,generation=gen,ingest_method='event',replayable=True)
def abrupt(path,before,old,payload,**kwargs):
    with path.open('ab') as fp:
        fp.write(payload[len(old):len(old)+5]);fp.flush();os.fsync(fp.fileno())
    os._exit(17)
with db.runtime_wal():
    add(8,70);assert a.flush()==1
    add(9,80);a._append_projection=abrupt;a.flush(durable=False)
raise RuntimeError("append not attempted")
"""%(chat,gen,stamp.isoformat())
    done=subprocess.run([sys.executable,"-c",code])
    assert done.returncode==17
    assert a.pending()==1
    assert path.read_bytes()!=expected()
    project("rewrite")
    # External deletion keeps old records hidden, not resurrected by the
    # subsequent live suffix. New message is projected alone.
    path.unlink()
    assert add(10,90,"fresh after deletion")
    project("rewrite")
    assert b"fresh after deletion" in path.read_bytes()
    assert b"initial" not in path.read_bytes() and b"child crash" not in path.read_bytes()
print("PASS: exact append, atomic edit/delete/out-of-order/external-change fallback, partial write and restart recovery, deletion semantics")
