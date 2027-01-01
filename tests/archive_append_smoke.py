import os
from pathlib import Path
"""Database overlay exact ordering, deduplication, out-of-order edits, deletes and explicit export."""
from datetime import datetime,timedelta,timezone
from app import db,archive_store as a,web
assert not db.DB.exists()
db.init()
chat="-1007000012345";t=datetime.now(timezone.utc);gen=(t-timedelta(days=1)).isoformat()
db.write("INSERT INTO sources(chat,title,enabled,archive_started_at,retention_days) VALUES(?,?,1,?,0)",(chat,"QA",gen))
def put(mid,seconds,text,method="event"):
    return a.put("live","",chat,"QA",mid,t+timedelta(seconds=seconds),"QA",text,"texts",require_enabled=True,generation=gen,ingest_method=method,replayable=True)
with db.runtime_wal():
    assert put(1,20,"first") and put(2,10,"out of order")
    assert not put(2,10,"out of order")
    assert [m["mid"] for m in web.query_messages(chat,sort="asc")]==[2,1]
    assert a.flush()==2
    assert not put(1,20,"edited","edit")
    assert a.delete_live_message(chat,2,replayable=True)==1
    assert put(3,30,"third")
    assert a.source_rows()[0]["live_count"]==2 and a.pending()==3
    assert web.query_message_page(chat,q="edited")["total"]==1
    assert web.query_message_page(chat,q="out of order")["total"]==0
    assert a.flush()==3
    assert [m["body"] for m in web.query_messages(chat,sort="asc")]==["edited","third"]
    assert not Path(os.environ["TG_HUB_ARCHIVES"]).exists()
print("PASS exact DB ordering, duplicate suppression, edit/delete overlay, no TXT projection")
