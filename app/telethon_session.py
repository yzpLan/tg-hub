"""Keep Telegram credentials durable while lowering ordinary cache writes."""
import sqlite3,time
from contextlib import contextmanager
import telethon
from telethon.sessions import SQLiteSession


class DurableSQLiteSession(SQLiteSession):
    """Persistent WAL sessions: FULL for auth/schema, NORMAL for known cache-only transactions.

    Telethon 1.46.0 writes session identity/DC/auth through _update_session_table
    and commits them via save(). Entity and update-state caches share the SQLite
    connection but are replayable. An auth/unknown write promotes to FULL *before*
    mutating by first committing any outstanding cache-only transaction. Existing
    FULL transactions never downgrade. Unknown versions/schema stay FULL.
    """
    _SCHEMA={
        "version":("version",),
        "sessions":("dc_id","server_address","port","auth_key","takeout_id","tmp_auth_key"),
        "entities":("id","hash","username","phone","name","date"),
        "sent_files":("md5_digest","file_size","type","id","hash"),
        "update_state":("id","pts","qts","date","seq"),
    }

    def __init__(self,*args,**kwargs):
        self._initialized=False
        self._cache_allowed=False
        self._access=None
        self._normal=False
        super().__init__(*args,**kwargs)
        self._initialized=True
        if self.filename!=":memory:":
            cursor=super()._cursor()
            try:self._cache_allowed=self._check_cache_schema(cursor)
            finally:cursor.close()

    def _check_cache_schema(self,cursor):
        if telethon.__version__!="1.46.0":return False
        try:
            if cursor.execute("PRAGMA journal_mode").fetchone()[0]!="wal":return False
            if cursor.execute("SELECT version FROM version").fetchone()!=(8,):return False
            if cursor.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' LIMIT 1").fetchone():return False
            for table,expected in self._SCHEMA.items():
                if tuple(r[1] for r in cursor.execute("PRAGMA table_info("+table+")"))!=expected:return False
            return True
        except sqlite3.Error:return False

    def _set_full(self):
        if self._conn is not None and self._normal:
            # SQLite does not permit changing synchronous within a transaction.
            # Only known cache-only rows can be pending while NORMAL is set;
            # commit them at this rare boundary before any critical mutation.
            self._conn.commit()
            self._conn.execute("PRAGMA synchronous=FULL")
            self._normal=False

    @contextmanager
    def _cache(self,access):
        previous=self._access
        self._access=access
        try:yield
        finally:self._access=previous

    def _cursor(self):
        opening=self._conn is None
        cursor=super()._cursor()
        if opening and self.filename!=":memory:":
            try:
                cursor.execute("PRAGMA synchronous=FULL")
                self._normal=False
                try:
                    cursor.execute("PRAGMA journal_mode=WAL").fetchone()
                except sqlite3.OperationalError:
                    # Unsupported/occupied legacy journal keeps its mode.
                    pass
                self._cache_allowed=self._initialized and self._check_cache_schema(cursor)
            except BaseException:
                cursor.close()
                self._conn.close()
                self._conn=None
                raise
        try:
            if self._cache_allowed and self._access=="write":
                if not self._normal and not self._conn.in_transaction:
                    cursor.execute("PRAGMA synchronous=NORMAL")
                    self._normal=True
            elif self._access!="read":
                self._set_full()
            return cursor
        except BaseException:
            cursor.close()
            raise

    def save(self):
        super().save()
        self._set_full()

    def close(self):
        super().close()
        self._normal=False

    def _execute(self,stmt,*values):
        # Known 1.46 read helpers all use SELECT, with no side effects.
        # Other inherited statements (e.g. sent_files) remain FULL.
        if self._cache_allowed and stmt.lstrip().lower().startswith("select "):
            with self._cache("read"):return super()._execute(stmt,*values)
        return super()._execute(stmt,*values)

    def get_update_states(self):
        with self._cache("read"):return super().get_update_states()

    def get_entity_rows_by_username(self,username):
        # Upstream may evict duplicate stale username assignments. Keep the
        # exact implementation including timestamp-based recency ordering.
        with self._cache("write"):return super().get_entity_rows_by_username(username)

    def _ensure_cache_policy(self):
        if self._conn is None:
            cursor=self._cursor()
            cursor.close()
        return self._cache_allowed

    def process_entities(self,tlo):
        if telethon.__version__!="1.46.0":return super().process_entities(tlo)
        if not self.save_entities:return
        rows=self._entities_to_rows(tlo)
        if not rows:return
        if not self._ensure_cache_policy():return super().process_entities(tlo)
        with self._cache("write"):
            cursor=self._cursor()
            try:
                now=(int(time.time()),)
                cursor.executemany("""INSERT INTO entities VALUES (?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET hash=excluded.hash,username=excluded.username,
                    phone=excluded.phone,name=excluded.name,date=excluded.date
                    WHERE entities.hash IS NOT excluded.hash OR entities.username IS NOT excluded.username
                    OR entities.phone IS NOT excluded.phone OR entities.name IS NOT excluded.name
                    OR entities.date IS NOT excluded.date""",[row+now for row in rows])
            finally:cursor.close()

    def set_update_state(self,entity_id,state):
        if not self._ensure_cache_policy():return super().set_update_state(entity_id,state)
        with self._cache("write"):
            return super()._execute("""INSERT INTO update_state VALUES (?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET pts=excluded.pts,qts=excluded.qts,date=excluded.date,seq=excluded.seq
                WHERE update_state.pts IS NOT excluded.pts OR update_state.qts IS NOT excluded.qts
                OR update_state.date IS NOT excluded.date OR update_state.seq IS NOT excluded.seq""",
                entity_id,state.pts,state.qts,state.date.timestamp(),state.seq)
