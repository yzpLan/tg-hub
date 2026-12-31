"""Measure atomic TXT updates with a busy source on an isolated scratch mount."""
import contextlib,datetime,time
from pathlib import Path
from app import db,archive_store
assert str(db.DATA).startswith("/bench/") and not db.DB.exists()
db.init()
chat="-1007000012345"
stamp=datetime.datetime.now(datetime.timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
generation=(stamp-datetime.timedelta(days=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA source",generation))
day=archive_store.day_for(stamp)
# Seed a sizeable day in one synthetic transaction, outside the measurement.
with db.conn() as c:
    archive_store.folder(c,chat,"QA source")
    c.executemany("INSERT INTO archive_records(scope,batch,chat,mid,title,date,day,sender,body,kind) VALUES('live','',?,?,?,?,?,?,?,?)",[(chat,i+1,"QA source",(stamp+datetime.timedelta(seconds=i)).isoformat(),day,"QA","x"*1200,"texts") for i in range(800)])
    archive_store.dirty(c,"live","",chat,day)
assert archive_store.flush()==1
def io():
    return {ws[0]:int(next(x.split("=")[1] for x in ws[1:] if x.startswith("wbytes="))) for ws in (line.split() for line in Path("/sys/fs/cgroup/io.stat").read_text().splitlines()) if ws}
anchor=db.runtime_wal() if hasattr(db,"runtime_wal") else contextlib.nullcontext()
with anchor:
    before=io();t=time.monotonic()
    for i in range(20):
        assert archive_store.put("live","",chat,"QA source",801+i,stamp+datetime.timedelta(seconds=800+i),"QA","y"*1200,"texts")
        assert archive_store.flush()==1
    assert db.rows("SELECT count(*) c FROM archive_records")[0]["c"]==820
    assert archive_store.source_rows()[0]["live_count"]==820
time.sleep(2)
after=io()
print("large day 800 initial records, 20 additions; elapsed_s",round(time.monotonic()-t,2),"device_write_bytes",{k:v-before.get(k,0) for k,v in after.items() if v-before.get(k,0)})
