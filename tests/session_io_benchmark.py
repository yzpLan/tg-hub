"""Synthetic Telethon session WAL comparison; no real accounts or network."""
from pathlib import Path
from unittest.mock import patch
import os,time,json,sqlite3,datetime
from telethon.sessions import SQLiteSession
from telethon import types
from telethon.crypto import AuthKey
from app.telethon_session import DurableSQLiteSession
assert os.getenv("BENCH_ROOT")=="/bench"
root=Path("/bench")
mode=os.environ["BENCH_MODE"]
cls=SQLiteSession if mode=="delete" else DurableSQLiteSession
p=root/"synthetic.session"
assert not p.exists()
def io():
    return {words[0]:int(next(x.split("=")[1] for x in words[1:] if x.startswith("wbytes="))) for words in (line.split() for line in Path("/sys/fs/cgroup/io.stat").read_text().splitlines()) if words}
s=cls(str(p));s.set_dc(2,"192.0.2.1",443);s.auth_key=AuthKey(data=b"x"*256);s.save()
assert s._conn.execute("PRAGMA synchronous").fetchone()[0]==2
assert s._conn.execute("PRAGMA journal_mode").fetchone()[0]==mode
start=io()
for minute in range(60):
    users=[types.User(id=i,access_hash=1000+i,first_name="Synthetic",last_name=str(i),username=f"qa{i}") for i in range(1,31)]
    obj=types.contacts.ResolvedPeer(peer=types.PeerUser(1),users=users,chats=[])
    # Advance the entity recency clock by a real simulated minute rather
    # than accidentally measuring all rows in the same wall-clock second.
    stamp=datetime.datetime(2026,1,1,tzinfo=datetime.timezone.utc)+datetime.timedelta(minutes=minute)
    with patch("telethon.sessions.sqlite.time.time",return_value=stamp.timestamp()):
        s.process_entities(obj)
    for i in range(1,15):
        s.set_update_state(i,types.updates.State(pts=minute,qts=0,date=stamp,seq=minute,unread_count=0))
    s.save()
s.close()
time.sleep(1)
after=io()
r=cls(str(p))
assert r.auth_key.key==b"x"*256 and r.dc_id==2
assert r.get_entity_rows_by_id(30)==(30,1030)
assert r.get_update_state(14).pts==59
assert r._conn.execute("SELECT date FROM entities WHERE id=30").fetchone()[0]==int(stamp.timestamp())
r.close()
print(json.dumps({"mode":mode,"bytes":{k:v-start.get(k,0) for k,v in after.items()}}))
