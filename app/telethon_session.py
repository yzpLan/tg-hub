"""Keep Telethon session commits durable while reducing rollback-journal churn."""
import sqlite3
from telethon.sessions import SQLiteSession


class DurableSQLiteSession(SQLiteSession):
    """WAL/FULL on the persistent session, without changing what Telethon saves.

    Telethon 1.46.0 opens/reopens its connection through _cursor(), including
    schema initialization and reconnect after close(). Memory-only auxiliary
    sessions remain under Telethon's original behavior.
    """
    def _cursor(self):
        opening=self._conn is None
        cursor=super()._cursor()
        if opening and self.filename!=":memory:":
            try:
                # FULL protects the session's auth key and update state at
                # every normal Telethon commit; never trade credentials for I/O.
                cursor.execute("PRAGMA synchronous=FULL")
                try:
                    cursor.execute("PRAGMA journal_mode=WAL").fetchone()
                except sqlite3.OperationalError:
                    # An unsupported filesystem or briefly occupied legacy
                    # database keeps its original journal mode. FULL remains.
                    # Normal schema/read operations still report real errors.
                    pass
            except BaseException:
                cursor.close()
                self._conn.close()
                self._conn=None
                raise
        return cursor
