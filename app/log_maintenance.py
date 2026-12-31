"""Workspace-scoped visible logs and conservative storage maintenance.

Dispatch reservation rows are permanent idempotency records. Pruning removes
only display events and snapshot metadata and advances a persisted display
cutoff; it never updates or deletes any dispatch key or its execution status.
"""
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import os
import re
import stat
import time

from . import db
from app import workspaces as registry

TABS = ("system", "forward", "schedule")
AUTOMATION_TABS = ("forward", "schedule")
MAX_DAYS = 3650
ORPHAN_AGE_SECONDS = 86400
KINDS = ("files", "photos", "videos", "audios", "texts")
PART_RE = re.compile(r"\.tg-([0-9a-f]{24})\.part\Z")
# Old versions wrote the same send as both dispatch and event. The dispatch
# row is authoritative; preserve other operational/configuration events.
_DUPLICATE = """NOT ((kind='forward' AND (detail='转发任务完成' OR detail LIKE '转发未确认：%'
                        OR detail LIKE '转发规则「% · 转发完成' OR detail LIKE '转发规则「% · 转发未确认：%'))
                      OR (kind='schedule' AND (detail='定时任务发送成功' OR detail LIKE '发送结果未确认：%'
                        OR detail LIKE '定时任务「% · 定时任务发送成功' OR detail LIKE '定时任务「% · 发送结果未确认：%')))"""


def init(conn):
    first_activity = not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recent_activity'").fetchone()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS dispatch_log_meta(
            key TEXT PRIMARY KEY REFERENCES dispatch(key) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            source_title TEXT NOT NULL DEFAULT '',
            target TEXT NOT NULL DEFAULT '',
            target_title TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS log_visibility(
            tab TEXT PRIMARY KEY,
            cutoff TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS dispatch_log_activity(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT NOT NULL UNIQUE REFERENCES dispatch(key) ON DELETE CASCADE,
            changed TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS dispatch_log_activity_insert AFTER INSERT ON dispatch
        BEGIN
            INSERT OR REPLACE INTO dispatch_log_activity(key,changed)
            VALUES(NEW.key,NEW.created);
        END;
        CREATE TRIGGER IF NOT EXISTS dispatch_log_activity_update AFTER UPDATE OF status,error ON dispatch
        WHEN OLD.status<>NEW.status OR OLD.error<>NEW.error
        BEGIN
            INSERT OR REPLACE INTO dispatch_log_activity(key,changed)
            VALUES(NEW.key,strftime('%Y-%m-%dT%H:%M:%f+00:00','now'));
        END;
        CREATE INDEX IF NOT EXISTS dispatch_log_kind_date ON dispatch(kind,created);
        CREATE INDEX IF NOT EXISTS dispatch_log_task ON dispatch_log_meta(kind,task_id);
        CREATE INDEX IF NOT EXISTS events_kind_date ON events(kind,date);
        CREATE TABLE IF NOT EXISTS recent_activity(
            id INTEGER PRIMARY KEY,date TEXT NOT NULL,level TEXT NOT NULL,kind TEXT NOT NULL,detail TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS recent_activity_insert AFTER INSERT ON events
        WHEN NEW.detail NOT LIKE '清空最近活动：%' AND NEW.detail NOT LIKE '% · 实时归档成功 · 消息 #%'
            AND (NEW.level IN ('warning','error') OR
                (NEW.kind IN ('account','auth','config','maintenance','system','workspace') AND NEW.level='info') OR
                (NEW.kind IN ('archive','download','forward','schedule') AND
                (NEW.detail LIKE '%完成%' OR NEW.detail LIKE '%成功%' OR NEW.detail LIKE '%已保存%' OR NEW.detail LIKE '%已删除%')))
        BEGIN
            INSERT INTO recent_activity(id,date,level,kind,detail) VALUES(NEW.id,NEW.date,NEW.level,NEW.kind,NEW.detail);
            DELETE FROM recent_activity WHERE id NOT IN (SELECT id FROM recent_activity ORDER BY id DESC LIMIT 10);
        END;
    """)
    if first_activity:
        conn.execute("""INSERT OR IGNORE INTO recent_activity(id,date,level,kind,detail)
            SELECT id,date,level,kind,detail FROM events WHERE detail NOT LIKE '清空最近活动：%'
            AND detail NOT LIKE '% · 实时归档成功 · 消息 #%'
            AND (level IN ('warning','error') OR (kind IN ('account','auth','config','maintenance','system','workspace') AND level='info')
            OR (kind IN ('archive','download','forward','schedule') AND (detail LIKE '%完成%' OR detail LIKE '%成功%' OR detail LIKE '%已保存%' OR detail LIKE '%已删除%')))
            ORDER BY id DESC LIMIT 10""")


def recent_activity():
    return db.rows("SELECT * FROM recent_activity ORDER BY id DESC LIMIT 10")


def clear_recent_activity():
    # Physically remove only the independent dashboard summary records.
    # The audit event belongs exclusively to the retained runtime log.
    with db.conn(barrier=True) as c:
        c.execute("BEGIN IMMEDIATE")
        count=c.execute("SELECT COUNT(*) FROM recent_activity").fetchone()[0]
        c.execute("DELETE FROM recent_activity")
        if count:c.execute("INSERT INTO events(date,level,kind,detail) VALUES(?,?,?,?)",
            (db.utcnow(),"info","system",f"清空最近活动：{count} 条，运行日志保留"))
    return count



def _clean(value, limit=200):
    return str(value or "")[:limit]


def dispatch_snapshot(key, kind, *, task_id="", name="", source="", source_title="",
                      target="", target_title=""):
    """Persist a once-only display snapshot immediately after reservation.

    There is intentionally no message/body column. If an older row already
    exists its original snapshot is never overwritten by a later edit.
    """
    if kind not in AUTOMATION_TABS:
        raise ValueError("未知自动化日志类型")
    with db.conn() as c:
        c.execute("""INSERT OR IGNORE INTO dispatch_log_meta
            (key,kind,task_id,name,source,source_title,target,target_title)
            SELECT key,kind,?,?,?,?,?,? FROM dispatch WHERE key=? AND kind=?""",
            (_clean(task_id), _clean(name), _clean(source), _clean(source_title),
             _clean(target), _clean(target_title), key, kind))


def _event_condition(tab):
    if tab == "system":
        return "kind NOT IN ('forward','schedule')", ()
    return "kind=? AND " + _DUPLICATE, (tab,)


def _cutoff(c, tab):
    row = c.execute("SELECT cutoff FROM log_visibility WHERE tab=?", (tab,)).fetchone()
    return row[0] if row else ""


def _automation_sql(tab, selected_alias="selected", visible_alias="visible", activity=False):
    """Return a CTE for one automation tab, both dispatch and unique events.

    Legacy keys encode rule/task ID before the first following colon. Snapshot
    fields take precedence; only snapshot-free rows refer to current config.
    """
    forward = tab == "forward"
    table = "rules" if forward else "schedules"
    prefix = "fwd:" if forward else "sched:"
    start = len(prefix) + 1
    legacy = f"""CASE WHEN substr(d.key,1,{len(prefix)})='{prefix}'
                        AND instr(substr(d.key,{start}),':')>0
                    THEN substr(d.key,{start},instr(substr(d.key,{start}),':')-1)
                    ELSE '' END"""
    source = "COALESCE(r.source,'')" if forward else "''"
    source_title = "COALESCE(NULLIF(r.source_title,''),s.title,'')" if forward else "''"
    source_join = "LEFT JOIN sources s ON s.chat=r.source" if forward else ""
    deleted_name = "已删除规则" if forward else "已删除任务"
    success = "转发成功" if forward else "定时消息发送成功"
    activity_join = "LEFT JOIN dispatch_log_activity a ON a.key=d.key" if activity else ""
    activity_date = "COALESCE(a.changed,d.created)" if activity else "d.created"
    return f"""WITH {selected_alias} AS (
        SELECT d.*,COALESCE(NULLIF(m.task_id,''),{legacy}) task_id,
               m.key snapshot_key,m.name snapshot_name,m.source snapshot_source,
               m.source_title snapshot_source_title,m.target snapshot_target,m.target_title snapshot_target_title,
               {activity_date} log_date
        FROM dispatch d LEFT JOIN dispatch_log_meta m ON m.key=d.key {activity_join}
        WHERE d.kind=? AND ({activity_date}>=? OR d.status='sending')
    ), {visible_alias} AS (
        SELECT 'd:'||d.key id,d.log_date date,d.kind,d.status,d.task_id,
            CASE WHEN d.snapshot_key IS NOT NULL THEN d.snapshot_name
                 ELSE COALESCE(NULLIF(r.name,''),CASE WHEN d.task_id<>'' THEN '{deleted_name}' ELSE '自动化任务' END) END name,
            CASE WHEN d.snapshot_key IS NOT NULL THEN d.snapshot_source ELSE {source} END source,
            CASE WHEN d.snapshot_key IS NOT NULL THEN d.snapshot_source_title ELSE {source_title} END source_title,
            CASE WHEN d.snapshot_key IS NOT NULL THEN d.snapshot_target ELSE COALESCE(r.target,'') END target,
            CASE WHEN d.snapshot_key IS NOT NULL THEN d.snapshot_target_title
                 ELSE COALESCE(NULLIF(r.target_title,''),t.title,'') END target_title,
            CASE WHEN d.status='sent' THEN '{success}'
                 WHEN d.status='sending' THEN '正在执行'
                 WHEN d.status='uncertain' THEN '结果未确认，不会自动重发'
                 WHEN d.status='failed' THEN '执行失败'
                 ELSE '执行结果' END ||
                 CASE WHEN d.error<>'' THEN '：'||d.error ELSE '' END detail,
            'dispatch' origin
        FROM {selected_alias} d LEFT JOIN {table} r ON r.id=d.task_id
        {source_join} LEFT JOIN sources t ON t.chat=r.target
        UNION ALL
        SELECT 'e:'||id,date,kind,level,'','','','','','',detail,'event'
        FROM events WHERE kind=? AND {_DUPLICATE}
    )"""


def _system_sql(visible_alias="visible"):
    return f"""WITH {visible_alias} AS (
        SELECT 'e:'||id id,date,kind,level status,'' task_id,'' name,
               '' source,'' source_title,'' target,'' target_title,detail,'event' origin
        FROM events WHERE kind NOT IN ('forward','schedule')
    )"""


def _day(value, tz, end=False):
    if not value:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日期格式不正确（YYYY-MM-DD）")
    try:
        parsed = date.fromisoformat(value) + (timedelta(days=1) if end else timedelta())
        return datetime.combine(parsed, dt_time.min, tzinfo=tz).astimezone(timezone.utc).isoformat()
    except (OverflowError, ValueError):
        raise ValueError("日期无效") from None


def _tasks(c, tab, sql, base_args):
    if tab == "system":
        return []
    table = "rules" if tab == "forward" else "schedules"
    current = {r["id"]: r["name"] or r["id"] for r in c.execute(
        f"SELECT id,name FROM {table} ORDER BY name COLLATE NOCASE,id")}
    # Historical deleted IDs remain selectable; use their latest available
    # snapshot. An existing task's current name is used in the selector only.
    rows = c.execute(sql + """, ranked AS (
            SELECT task_id,name,date,ROW_NUMBER() OVER(PARTITION BY task_id ORDER BY date DESC,id DESC) rn
            FROM visible WHERE task_id<>''
        ) SELECT task_id,name FROM ranked WHERE rn=1 ORDER BY date DESC LIMIT 1000""", base_args)
    for r in rows:
        current.setdefault(r["task_id"], r["name"] or r["task_id"])
    return [{"id": k, "name": v} for k, v in current.items()]


def event_page(tab="system", start="", end="", status="", task="", page=1, page_size=50, module=""):
    """Paginated visible logs with local-calendar date boundaries (UTC storage)."""
    if tab not in TABS:
        raise ValueError("未知日志类型")
    allowed = {"info", "warning", "error"} | ({"sent", "uncertain", "sending", "failed"} if tab != "system" else set())
    if status and status not in allowed:
        raise ValueError("未知日志状态")
    if task and (tab == "system" or len(task) > 200):
        raise ValueError("无效任务筛选")
    if module and (tab != "system" or len(module) > 100):
        raise ValueError("无效日志模块")
    cfg = db.settings()
    tz = ZoneInfo(cfg["timezone"])
    start_at = _day(start, tz)
    end_at = _day(end, tz, end=True)
    if start_at and end_at and start_at >= end_at:
        raise ValueError("开始日期不能晚于结束日期")
    size = max(1, min(200, int(page_size)))
    where = []
    args = []
    if start_at:
        where.append("date>=?")
        args.append(start_at)
    if end_at:
        where.append("date<?")
        args.append(end_at)
    if status:
        where.append("status=?")
        args.append(status)
    if task:
        where.append("task_id=?")
        args.append(task)
    if module:
        where.append("kind=?")
        args.append(module)
    clause = " WHERE " + " AND ".join(where) if where else ""
    with db.conn(visible=True) as c:
        c.execute("BEGIN")
        if tab == "system":
            sql, base_args = _system_sql(), ()
        else:
            sql, base_args = _automation_sql(tab, activity=True), (tab, _cutoff(c, tab), tab)
        total = c.execute(sql + " SELECT COUNT(*) FROM visible" + clause, (*base_args, *args)).fetchone()[0]
        pages = max(1, (total + size - 1) // size)
        page = max(1, min(pages, int(page)))
        rows = [dict(r) for r in c.execute(
            sql + " SELECT * FROM visible" + clause + " ORDER BY date DESC,id DESC LIMIT ? OFFSET ?",
            (*base_args, *args, size, (page - 1) * size))]
        tasks = _tasks(c, tab, sql, base_args)
        modules = [r[0] for r in c.execute("SELECT DISTINCT kind FROM events WHERE kind NOT IN ('forward','schedule') ORDER BY kind")] if tab=="system" else []
    return {"items": rows, "total": total, "page": page, "page_size": size,
            "pages": pages, "tasks": tasks, "modules": modules, "timezone": cfg["timezone"]}


def _validate_kind(kind, allow_empty=True):
    if kind in ("", "all") and allow_empty:
        return ""
    if not isinstance(kind, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,99}", kind):
        raise ValueError("无效日志类型")
    return kind


def live_cursor():
    """A clear-screen cursor is stable across pending commits and restarts."""
    with db.BUFFER_LOCK:
        # Clearing is an explicit user action. Make its log-ID boundary
        # durable before returning, while keeping every retained log.
        db.flush_pending(durable=True)
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE" if db.buffer_active else "BEGIN")
            if db.buffer_active:
                c.execute("UPDATE sqlite_sequence SET seq=seq+1 WHERE name='events'")
            seq={r["name"]:r["seq"] for r in c.execute(
                "SELECT name,seq FROM sqlite_sequence WHERE name IN ('events','dispatch_log_activity')")}
    return {"event":int(seq.get("events",0)), "dispatch":int(seq.get("dispatch_log_activity",0))}


def unified_page(kind="", start="", end="", status="", task="", page=1, page_size=50,
                 live=False, event_after=None, dispatch_after=None):
    """One chronologically merged log stream; legacy event_page remains valid.

    A severity filter spans both system events and dispatch outcomes. A
    successful/in-progress dispatch is info, uncertain is warning, and a
    failed dispatch is error. The real status is still retained per row.
    """
    kind = _validate_kind(kind)
    allowed = {"info", "warning", "error", "sent", "uncertain", "sending", "failed"}
    if status and status not in allowed:
        raise ValueError("未知日志状态")
    if task and (kind not in ("", *AUTOMATION_TABS) or len(task) > 200):
        raise ValueError("无效任务筛选")
    cfg = db.settings()
    tz = ZoneInfo(cfg["timezone"])
    start_at, end_at = _day(start, tz), _day(end, tz, end=True)
    if start_at and end_at and start_at >= end_at:
        raise ValueError("开始日期不能晚于结束日期")
    size = max(1, min(200, int(page_size)))
    where, args = [], []
    if kind == "system":
        where.append("kind<>'download'")
    elif kind and kind not in TABS:
        where.append("kind=?");args.append(kind)
    if (event_after is None) != (dispatch_after is None):
        raise ValueError("实时日志游标不完整")
    if event_after is not None:
        if not live or any(type(v) is not int or not 0<=v<2**63 for v in (event_after,dispatch_after)):
            raise ValueError("实时日志游标无效")
        where.append("((origin='event' AND CAST(substr(id,3) AS INTEGER)>?) OR "
                     "(origin='dispatch' AND substr(id,3) IN (SELECT key FROM dispatch_log_activity WHERE id>?)))")
        args.extend((event_after,dispatch_after))
    if start_at:
        where.append("date>=?");args.append(start_at)
    if end_at:
        where.append("date<?");args.append(end_at)
    if status:
        where.append(("level" if status in ("info", "warning", "error") else "status") + "=?")
        args.append(status)
    if task:
        where.append("task_id=?");args.append(task)
    clause = " WHERE " + " AND ".join(where) if where else ""
    with db.conn(visible=True) as c:
        c.execute("BEGIN")
        # Include only the necessary partitions when filtered, with one
        # transaction and global database ordering/pagination for mixed logs.
        ctes, sources, base_args = [], [], []
        if kind not in AUTOMATION_TABS:
            ctes.append(_system_sql("system_visible").removeprefix("WITH "))
            sources.append("SELECT * FROM system_visible")
        for tab in AUTOMATION_TABS:
            if kind and kind != tab:
                continue
            alias = tab + "_visible"
            ctes.append(_automation_sql(tab, tab + "_selected", alias, activity=True).removeprefix("WITH "))
            sources.append("SELECT * FROM " + alias)
            base_args.extend((tab, _cutoff(c, tab), tab))
        sql = "WITH " + ",".join(ctes) + ", visible AS (" + " UNION ALL ".join(sources) + """), graded AS (
            SELECT *,CASE WHEN status IN ('error','failed') THEN 'error'
                          WHEN status IN ('warning','uncertain') THEN 'warning'
                          ELSE 'info' END level
            FROM visible
        )"""
        # The initial console is a bounded recent view. Once explicitly
        # cleared, every new matching row is accessible; history has no cap.
        visible_query = sql + ", filtered AS (SELECT * FROM graded" + clause + (
            " ORDER BY date DESC,id DESC LIMIT 100" if live and event_after is None else "") + ")"
        total = c.execute(visible_query + " SELECT COUNT(*) FROM filtered", (*base_args,*args)).fetchone()[0]
        pages = max(1, (total + size - 1) // size)
        page = max(1, min(pages, int(page)))
        rows = [dict(r) for r in c.execute(
            visible_query + " SELECT * FROM filtered ORDER BY date DESC,id DESC LIMIT ? OFFSET ?",
            (*base_args,*args,size,(page-1)*size))]
        tasks = _tasks(c,kind,sql,base_args) if kind in AUTOMATION_TABS else []
        modules = [r[0] for r in c.execute(
            "SELECT DISTINCT kind FROM events WHERE kind NOT IN ('forward','schedule') ORDER BY kind")]
    return {"items":rows,"total":total,"page":page,"page_size":size,"pages":pages,
            "tasks":tasks,"modules":modules,"timezone":cfg["timezone"]}


def _validate_days(days):
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= MAX_DAYS:
        raise ValueError("日志保留天数必须为 0–3650 的整数")
    return days


def _prune(tabs, days):
    _validate_days(days)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    counts = {tab: 0 for tab in TABS}
    with db.conn(barrier=True) as c:
        c.execute("BEGIN IMMEDIATE")
        for tab in tabs:
            cond, args = _event_condition(tab)
            # Only count visible unique events, but remove legacy duplicate
            # execution events too once they expire.
            counts[tab] = c.execute(
                "SELECT COUNT(*) FROM events WHERE date<? AND " + cond, (cutoff, *args)).fetchone()[0]
            if tab not in AUTOMATION_TABS:
                c.execute("DELETE FROM events WHERE date<? AND " + cond, (cutoff, *args))
                continue
            c.execute("DELETE FROM events WHERE date<? AND kind=?", (cutoff, tab))
            previous = _cutoff(c, tab)
            if cutoff > previous:
                counts[tab] += c.execute("""SELECT COUNT(*) FROM dispatch
                    WHERE kind=? AND status<>'sending' AND COALESCE((SELECT changed FROM dispatch_log_activity WHERE key=dispatch.key),created)>=? AND COALESCE((SELECT changed FROM dispatch_log_activity WHERE key=dispatch.key),created)<?""",
                    (tab, previous, cutoff)).fetchone()[0]
                c.execute("""INSERT INTO log_visibility(tab,cutoff) VALUES(?,?)
                    ON CONFLICT(tab) DO UPDATE SET cutoff=excluded.cutoff""", (tab, cutoff))
            # Release obsolete name/title snapshots, NEVER the reservation keys,
            # statuses, or other metadata used by automation_store.autoLast.
            # A currently sending task remains visible even if its time is old.
            c.execute("""DELETE FROM dispatch_log_meta WHERE kind=? AND key IN
                (SELECT key FROM dispatch WHERE kind=? AND status<>'sending' AND
                 COALESCE((SELECT changed FROM dispatch_log_activity WHERE key=dispatch.key),created)<?)""",
                (tab, tab, max(previous, cutoff)))
            c.execute("""DELETE FROM dispatch_log_activity WHERE changed<? AND key IN
                (SELECT key FROM dispatch WHERE kind=? AND status<>'sending' AND created<?)""",
                (max(previous, cutoff),tab,max(previous, cutoff)))
    counts["total"] = sum(counts.values())
    return counts


def prune_logs(tab="all", days=365):
    """Remove visible rows older than days; zero means all currently visible.

    Specific system-module scopes are safe, parameterized event deletes.
    They never advance a dispatch display cutoff or touch another module.
    """
    scope = _validate_kind(tab)
    if scope and scope not in TABS:
        with db.conn(barrier=True) as c:
            if not c.execute("SELECT 1 FROM events WHERE kind=? LIMIT 1",(scope,)).fetchone():
                # A stale empty module filter is harmless.
                return {"system":0,"forward":0,"schedule":0,scope:0,"total":0}
    return _prune(TABS if not scope else (scope,), days)


def _safe_dir(path):
    try:
        return path.is_absolute() and path.resolve() == path and stat.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def _scan_orphans(*, cleanup=False, busy=None):
    """Only orphaned application-generated partial files, older than 24 hours.

    Every jobs ID, regardless of status, is protected. Use open directory
    descriptors to avoid following a symlink swapped in after a path check.
    No archive, session or saved file directories are recursively traversed.
    """
    result = {"temp_files": 0, "temp_bytes": 0, "temp_skipped": 0}
    root = Path(db.DOWNLOADS)
    if not registry.writes_allowed(db.WORKSPACE_ID) or not _safe_dir(root):
        return result
    row = registry.get(db.WORKSPACE_ID)
    if row and row.get("state", "active") != "active":
        return result
    cutoff = time.time() - ORPHAN_AGE_SECONDS
    # Snapshot for the summary and initial scan; recheck every unlink under a
    # write transaction to protect even a job inserted during maintenance.
    with db.conn() as c:
        existing = {r[0] for r in c.execute("SELECT id FROM jobs")}
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        rootfd = os.open(root, flags)
    except OSError:
        return result
    try:
        for kind in KINDS:
            try:
                fd = os.open(kind, flags, dir_fd=rootfd)
            except OSError:
                continue
            try:
                for name in os.listdir(fd):
                    match = PART_RE.fullmatch(name)
                    if not match:
                        continue
                    try:
                        s = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    except OSError:
                        continue
                    jid = match[1]
                    if s.st_mtime >= cutoff:
                        continue
                    if jid == busy or jid in existing or not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
                        result["temp_skipped"] += 1
                        continue
                    if cleanup:
                        # Account layout or deletion may have started since
                        # the scan; stop rather than operate on a stale root.
                        row = registry.get(db.WORKSPACE_ID)
                        if Path(db.DOWNLOADS) != root or not registry.writes_allowed(db.WORKSPACE_ID) or (
                                row and row.get("state", "active") != "active"):
                            return result
                        try:
                            with db.conn() as c:
                                c.execute("BEGIN IMMEDIATE")
                                if c.execute("SELECT 1 FROM jobs WHERE id=?", (jid,)).fetchone():
                                    result["temp_skipped"] += 1
                                    continue
                                current = os.stat(name, dir_fd=fd, follow_symlinks=False)
                                if (current.st_ino, current.st_dev, current.st_mtime_ns, current.st_size,
                                    current.st_mode, current.st_nlink) != (s.st_ino, s.st_dev, s.st_mtime_ns,
                                    s.st_size, s.st_mode, s.st_nlink):
                                    result["temp_skipped"] += 1
                                    continue
                                os.unlink(name, dir_fd=fd)
                        except OSError:
                            result["temp_skipped"] += 1
                            continue
                    result["temp_files"] += 1
                    result["temp_bytes"] += s.st_size
            except OSError:
                result["temp_skipped"] += 1
            finally:
                os.close(fd)
    finally:
        os.close(rootfd)
    return result


def cleanup_orphans(*, busy=None):
    return _scan_orphans(cleanup=True, busy=busy)


def maintenance(max_age_days=365, *, cleanup=True, busy=None):
    """Periodic retention of all visible logs; zero means permanent."""
    _validate_days(max_age_days)
    logs = (_prune(TABS, max_age_days) if max_age_days
            else {"system": 0, "forward": 0, "schedule": 0, "total": 0})
    temp = cleanup_orphans(busy=busy) if cleanup else {"temp_files": 0, "temp_bytes": 0, "temp_skipped": 0}
    return {"logs": logs, **temp}


def maintenance_summary():
    with db.conn(visible=True) as c:
        counts = {}
        for tab in TABS:
            cond, args = _event_condition(tab)
            counts[tab + "_logs"] = c.execute("SELECT COUNT(*) FROM events WHERE " + cond, args).fetchone()[0]
            if tab != "system":
                counts[tab + "_logs"] += c.execute("""SELECT COUNT(*) FROM dispatch
                    WHERE kind=? AND (COALESCE((SELECT changed FROM dispatch_log_activity WHERE key=dispatch.key),created)>=? OR status='sending')""", (tab, _cutoff(c, tab))).fetchone()[0]
    counts["visible_logs"] = sum(counts.values())
    return {**counts, **_scan_orphans(), "orphan_age_hours": ORPHAN_AGE_SECONDS // 3600}
