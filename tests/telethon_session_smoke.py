"""Offline session migration, Engine factory, and durable close/crash regression."""
import os, sqlite3, subprocess, sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from telethon import types
from telethon.sessions import SQLiteSession
from telethon.crypto import AuthKey
from app import db,engine,credential_backup as backup
from app.telethon_session import DurableSQLiteSession
assert not db.DB.exists()
db.init()
p=db.DATA/"user.session"
assert not p.exists()
def key(n):
    return bytes([n])*256
legacy=SQLiteSession(str(p))
legacy.set_dc(2,"192.0.2.1",443)
legacy.auth_key=AuthKey(data=key(1))
u=types.User(id=123,access_hash=456,first_name="synthetic",username="qa")
entity=types.contacts.ResolvedPeer(peer=types.PeerUser(123),users=[u],chats=[])
legacy.process_entities(entity)
legacy.set_update_state(0,types.updates.State(pts=7,qts=0,date=datetime.now(timezone.utc),seq=8,unread_count=0))
legacy.save();legacy.close()
# Recreate Telethon v7 schema to exercise upstream migration to v8 together
# with the journal-mode transition. No real session is ever read.
with closing(sqlite3.connect(p)) as c:
    assert c.execute("PRAGMA journal_mode").fetchone()[0]=="delete"
    c.execute("ALTER TABLE sessions DROP COLUMN tmp_auth_key")
    c.execute("UPDATE version SET version=7")
    c.commit()
def check(s):
    assert s._conn.execute("PRAGMA journal_mode").fetchone()[0]=="wal"
    assert s._conn.execute("PRAGMA synchronous").fetchone()[0]==2
cfg={"api_id":12345,"api_hash":"0"*32}
e=engine.Engine()
client=e.client("user",cfg)
s=client.session
assert isinstance(s,DurableSQLiteSession)
check(s)
assert s.auth_key.key==key(1) and s.dc_id==2
assert s.get_entity_rows_by_username("qa")== (123,456)
assert s.get_update_state(0).pts==7
assert s._conn.execute("SELECT version FROM version").fetchone()[0]==8
# Cache reads can share an ordinary cache transaction without promoting it;
# its rows remain invisible to separate readers until Telethon calls save.
from unittest.mock import patch
def sync(s):return s._conn.execute("PRAGMA synchronous").fetchone()[0]
def state(pts):return types.updates.State(pts=pts,qts=0,date=datetime(2026,1,1,tzinfo=timezone.utc),seq=pts,unread_count=0)
assert s._cache_allowed
s.set_update_state(1,state(10))
assert sync(s)==1 and s._conn.in_transaction
assert s.get_update_state(1).pts==10 and dict(s.get_update_states())[1].pts==10
assert sync(s)==1
with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True)) as c:
    assert c.execute("SELECT pts FROM update_state WHERE id=1").fetchone() is None
s.save();assert sync(s)==2
with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True)) as c:
    assert c.execute("SELECT pts FROM update_state WHERE id=1").fetchone()==(10,)
# Identical state or entity rows need no physical update, but changed dates
# and usernames still use ordinary upstream username recency/eviction rules.
before=s._conn.total_changes
s.set_update_state(1,state(10));assert s._conn.total_changes==before
s.save()
with patch("app.telethon_session.time.time",return_value=1000):
    s.process_entities(entity)
    assert sync(s)==1
    before=s._conn.total_changes
    s.process_entities(entity);assert s._conn.total_changes==before
    s.save()
with patch("app.telethon_session.time.time",return_value=2000):
    other=types.User(id=124,access_hash=457,first_name="new",username="qa")
    s.process_entities(types.contacts.ResolvedPeer(peer=types.PeerUser(124),users=[other],chats=[]))
    assert s.get_entity_rows_by_username("qa")== (124,457)
    assert sync(s)==1
    s.save()
assert s.get_entity_rows_by_id(123)==(123,456)
# A credential setter must not remain NORMAL when cache writes are pending.
# Preserve its original save boundary, committing only the prior cache txn.
s.set_update_state(1,state(11));assert sync(s)==1
s.auth_key=AuthKey(data=key(2));assert sync(s)==2 and s._conn.in_transaction
with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True)) as c:
    assert c.execute("SELECT pts FROM update_state WHERE id=1").fetchone()==(11,)
    assert c.execute("SELECT auth_key FROM sessions").fetchone()[0]==key(1)
# When a FULL transaction is already pending, later cache writes stay FULL.
s.set_update_state(1,state(12));assert sync(s)==2
s.save();assert sync(s)==2
# Other session-table metadata changes also promote before mutation.
s.set_update_state(1,state(13));assert sync(s)==1
s.takeout_id=42;assert sync(s)==2
s.save()
s.set_update_state(1,state(14));assert sync(s)==1
s.set_dc(2,"192.0.2.2",443);assert sync(s)==2
s.save()
# File-cache and any unknown write through the default cursor remain FULL.
s.set_update_state(1,state(15));assert sync(s)==1
s.cache_file(b"x"*16,4,types.InputDocument(9,10,b""));assert sync(s)==2
s.save()
s.set_update_state(1,state(16));assert sync(s)==1
cursor=s._cursor();assert sync(s)==2;cursor.close()
s.save()

# Backups read a committed snapshot even when the session is open and WAL
# contains a credential change; no copying/checkpointing of raw sidecars.
s.auth_key=AuthKey(data=key(2));s.save()
with closing(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True)) as c:
    assert c.execute("SELECT auth_key FROM sessions").fetchone()[0]==key(2)
s.close()
assert not Path(str(p)+"-wal").exists()
assert not Path(str(p)+"-shm").exists()
# Reopen same Session object in the way Telethon reconnects after close.
assert s.get_update_state(0).pts==7
check(s);s.close()
# Unexpected schema and version must fail closed (FULL), not execute NORMAL.
with closing(sqlite3.connect(p)) as c:
    c.execute("CREATE TRIGGER qa_extra AFTER INSERT ON entities BEGIN SELECT 1; END")
    c.commit()
unknown=DurableSQLiteSession(str(p))
assert not unknown._cache_allowed
unknown.set_update_state(1,state(17));assert sync(unknown)==2
unknown.save();unknown.close()
with closing(sqlite3.connect(p)) as c:
    c.execute("DROP TRIGGER qa_extra");c.commit()
with patch("app.telethon_session.telethon.__version__","future"):
    unknown=DurableSQLiteSession(str(p));assert not unknown._cache_allowed
    unknown.set_update_state(1,state(18));assert sync(unknown)==2
    unknown.save();unknown.close()

# Separate bot session and in-memory DC clone preserve behavior.
bot=e.client("bot-12345",cfg)
assert isinstance(bot.session,DurableSQLiteSession);check(bot.session)
clone=bot.session.clone()
assert clone.filename==":memory:"
assert clone._conn.execute("PRAGMA journal_mode").fetchone()[0]=="memory"
bot.session.close()
assert bot.session.delete()
assert not Path(bot.session.filename).exists()
assert not Path(bot.session.filename+"-wal").exists()
assert not Path(bot.session.filename+"-shm").exists()
# A hard subprocess exit leaves WAL frames behind; the critical auth save
# remains FULL even with subsequent ordinary cache writes.
code="""from app.telethon_session import DurableSQLiteSession
from telethon.crypto import AuthKey
from telethon import types
from datetime import datetime,timezone
import os
s=DurableSQLiteSession(%r)
s.set_update_state(1,types.updates.State(pts=19,qts=0,date=datetime.now(timezone.utc),seq=19,unread_count=0))
assert s._conn.execute("PRAGMA synchronous").fetchone()[0]==1
s.auth_key=AuthKey(data=bytes([3])*256)
assert s._conn.execute("PRAGMA synchronous").fetchone()[0]==2
s.set_update_state(0,types.updates.State(pts=99,qts=0,date=datetime.now(timezone.utc),seq=100,unread_count=0))
s.save()
os._exit(19)
"""%str(p)
assert subprocess.run([sys.executable,"-c",code]).returncode==19
assert Path(str(p)+"-wal").exists()
r=DurableSQLiteSession(str(p));check(r)
assert r.auth_key.key==key(3)
assert r.get_update_state(0).pts==99
assert r.get_entity_rows_by_id(123)==(123,456)
r.close();assert r.delete()
assert not p.exists() and not Path(str(p)+"-wal").exists() and not Path(str(p)+"-shm").exists()
print("PASS: selective WAL NORMAL caches, critical FULL interleaving/save boundaries, identical-row skip, unknown fallback, migration, Engine factory, reconnect, backup, clone and crash/logout cleanup")
