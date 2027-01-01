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
# A hard subprocess exit leaves WAL frames behind; NORMAL is not used.
code="""from app.telethon_session import DurableSQLiteSession
from telethon.crypto import AuthKey
from telethon import types
from datetime import datetime,timezone
import os
s=DurableSQLiteSession(%r)
s.auth_key=AuthKey(data=bytes([3])*256)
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
print("PASS: WAL/FULL Engine factory, legacy v7 migration, auth and cache durability, reconnect, backup read, in-memory clone and process crash/logout cleanup")
