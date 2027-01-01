"""Same-workload accelerated DB-only vs 1.1.0 TXT archive benchmark.

Run only with a new /bench scratch bind on the real SSD. No Telegram traffic,
no global sync. Physical cgroup device writes include database and TXT.
"""
import hashlib,inspect,json,os,time
from datetime import datetime,timedelta,timezone
from pathlib import Path
from app import db,archive_store as a
assert str(db.DATA).startswith("/bench/") and not db.DB.exists()
db.init()
stamp=datetime(2026,12,31,12,tzinfo=timezone.utc)
chats=[str(-1007000100000-i) for i in range(14)]
gen=(stamp-timedelta(days=1)).isoformat()
for chat in chats:db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA",gen))
def io():
    return {ws[0]:int(next(x.split("=")[1] for x in ws[1:] if x.startswith("wbytes="))) for ws in (line.split() for line in Path("/sys/fs/cgroup/io.stat").read_text().splitlines()) if ws}
def put(i,method="event"):
    chat=chats[i%14]
    return a.put("live","",chat,"QA",i+1,stamp+timedelta(seconds=i*8),"QA",("edited " if method=="edit" else "message ")+str(i)+" x"*20,"texts",require_enabled=True,generation=gen,ingest_method=method,replayable=True)
legacy="settle_writeback" in inspect.signature(a.flush).parameters
with db.runtime_wal():
    before=io();start=time.monotonic()
    for batch in range(12):
        for i in range(batch*35,(batch+1)*35):
            assert put(i)
            a.delete_live_message("-1009999999999",i,replayable=True)
        for i in range(batch*35,batch*35+(3 if batch<6 else 2)):put(i,"edit")
        if batch<6:
            i=batch*35+10;assert a.delete_live_message(chats[i%14],i+1,replayable=True)==1
        a.flush(durable=False)
    if legacy:a.flush(settle_writeback=True)
    else:a.flush(durable=True)
    rows=db.rows("SELECT chat,mid,date,body FROM archive_records ORDER BY chat,mid")
    assert len(rows)==414
    assert not any("message" in r["body"] and r["mid"] in [i*35+j+1 for i in range(12) for j in range(3 if i<6 else 2)] for r in rows)
    checksum=hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()
# Final database close + sync only its file; baseline TXT settle is above.
with open(db.DB,"rb") as f:os.fsync(f.fileno())
time.sleep(2);after=io()
print(json.dumps({"mode":"legacy_txt" if legacy else "database_only","records":len(rows),"digest":checksum,"duration_s":round(time.monotonic()-start,2),"device_write_bytes":{k:v-before.get(k,0) for k,v in after.items() if v-before.get(k,0)}}))
