"""SQLite-compatible PyMySQL adapter for Lazaro Private Resort (DB_BACKEND=mysql).

Allows the existing `?`-placeholder queries, `row['col']` / `row[0]` access,
PRAGMA schema introspection, DDL migrations, and transactions to run on MySQL 8
or MariaDB using `DATABASE_URL=mysql://USER:PASSWORD@HOST:3306/DATABASE?charset=utf8mb4`.
"""
import re
from urllib.parse import parse_qs, unquote, urlparse

try:
    import pymysql
    import pymysql.err as mysql_err
    HAS_PYMYSQL = True
    MYSQL_ERROR = pymysql.MySQLError
    MYSQL_INTEGRITY_ERROR = pymysql.IntegrityError
    MYSQL_OPERATIONAL_ERROR = pymysql.OperationalError
except ImportError:  # pragma: no cover
    pymysql = None
    mysql_err = None
    HAS_PYMYSQL = False
    MYSQL_ERROR = Exception
    MYSQL_INTEGRITY_ERROR = Exception
    MYSQL_OPERATIONAL_ERROR = Exception


class MySQLRow:
    """Row object matching sqlite3.Row: supports both row['col'] and row[idx]."""
    __slots__ = ('_cols', '_vals', '_map')

    def __init__(self, cols, vals):
        self._cols = tuple(cols)
        self._vals = tuple(vals)
        self._map = {c: i for i, c in enumerate(self._cols)}

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._vals[key]
        return self._vals[self._map[key]]

    def keys(self):
        return list(self._cols)

    def get(self, key, default=None):
        idx = self._map.get(key)
        return self._vals[idx] if idx is not None else default

    def __len__(self):
        return len(self._vals)

    def __iter__(self):
        return iter(self._vals)

    def __repr__(self):
        return f'MySQLRow({dict(zip(self._cols, self._vals))!r})'


def parse_database_url(url):
    parsed = urlparse(str(url or '').strip())
    if parsed.scheme not in ('mysql', 'mysql+pymysql'):
        raise ValueError('DATABASE_URL must start with mysql://')
    qs = parse_qs(parsed.query)
    return {
        'host': parsed.hostname or '127.0.0.1',
        'port': int(parsed.port or 3306),
        'user': unquote(parsed.username or ''),
        'password': unquote(parsed.password or ''),
        'database': unquote((parsed.path or '/').lstrip('/')),
        'charset': (qs.get('charset') or ['utf8mb4'])[0],
    }


def _replace_qmarks(sql):
    """Replace ? parameter placeholders with %s outside quoted string literals."""
    out = []
    in_single = False
    in_double = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < n and sql[i + 1] == "'":
                out.append("''")
                i += 2
                continue
            in_single = not in_single
            out.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            out.append(ch)
        elif ch == '?' and not in_single and not in_double:
            out.append('%s')
        else:
            out.append(ch)
        i += 1
    return ''.join(out)


def _translate_ddl(stmt):
    """Translate SQLite CREATE TABLE / ALTER TABLE / CREATE INDEX DDL to MySQL 8."""
    s = stmt.strip()
    upper = s.upper()
    if upper.startswith('CREATE TABLE'):
        s = re.sub(r'\s*CHECK\s*\(\s*id\s*=\s*1\s*\)', '', s, flags=re.I)
        s = re.sub(r'\bINTEGER\s+PRIMARY\s+KEY(?:\s+AUTOINCREMENT)?\b', 'INT AUTO_INCREMENT PRIMARY KEY', s, flags=re.I)
        s = re.sub(r'\bREAL\b', 'DOUBLE', s, flags=re.I)
        # Indexed / UNIQUE TEXT columns need bounded VARCHAR(191) in utf8mb4 MySQL/MariaDB
        s = re.sub(
            r'(\b(?:verify_key|reference|email|phone|target_type|key|idempotency_key|receipt_number)\b\s+)TEXT\b',
            r'\1VARCHAR(191)', s, flags=re.I,
        )
        # Long freeform TEXT columns cannot have DEFAULT '' in MySQL 8/MariaDB strict mode
        s = re.sub(
            r'(\b(?:description|message|details|notes|reason|resolution|amenities|policies|payment_instructions|id_descriptor|selfie_descriptor|failure_reason|decline_reason|internal_note|old_value|new_value|payload)\b\s+)TEXT(?:\s+NOT\s+NULL)?\s+DEFAULT\s+\'[^\']*\'',
            r'\1TEXT', s, flags=re.I,
        )
        # Remaining defaulted or NOT NULL short TEXT columns -> VARCHAR(191) so multi-column indexes fit within 3072 bytes
        s = re.sub(r'\bTEXT(\s+NOT\s+NULL)?\s+DEFAULT\s+\'([^\']*)\'', r"VARCHAR(191)\1 DEFAULT '\2'", s, flags=re.I)
        s = re.sub(r'\bTEXT\s+NOT\s+NULL\b', 'VARCHAR(191) NOT NULL', s, flags=re.I)
        # Long freeform TEXT columns
        if not s.rstrip().endswith(';'):
            s += ';'
        s = s.rstrip(';') + ' ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci'
        return s
    if upper.startswith('ALTER TABLE'):
        s = re.sub(r'\bTEXT(\s+NOT\s+NULL)?\s+DEFAULT\s+\'([^\']*)\'', r"VARCHAR(191)\1 DEFAULT '\2'", s, flags=re.I)
        s = re.sub(r'\bREAL\b', 'DOUBLE', s, flags=re.I)
        return s
    if re.match(r'^CREATE\s+(?:UNIQUE\s+)?INDEX\b', upper):
        has_where = bool(re.search(r'\bWHERE\b', s, re.I))
        s = re.sub(r'\bWHERE\b.*$', '', s, flags=re.I | re.S).strip()
        if has_where:
            s = re.sub(r'^CREATE\s+UNIQUE\s+INDEX\b', 'CREATE INDEX', s, flags=re.I)
        return re.sub(r'^CREATE\s+(UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+', r'CREATE \1INDEX ', s, flags=re.I)
    return s


def _translate_dml(sql):
    s = sql.strip()
    upper = s.upper()
    if upper == 'BEGIN IMMEDIATE':
        return 'START TRANSACTION'
    if upper.startswith('PRAGMA FOREIGN_KEYS'):
        return 'SET FOREIGN_KEY_CHECKS = 1' if 'ON' in upper or '1' in upper else 'SET FOREIGN_KEY_CHECKS = 0'
    s = re.sub(r'\bINSERT\s+OR\s+IGNORE\s+INTO\b', 'INSERT IGNORE INTO', s, flags=re.I)
    s = re.sub(r'\bINSERT\s+OR\s+REPLACE\s+INTO\b', 'REPLACE INTO', s, flags=re.I)
    s = re.sub(
        r"FROM\s+sqlite_master\s+WHERE\s+type\s*=\s*'table'\s+AND\s+name\s*=\s*'([^']+)'",
        r"FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = '\1'",
        s, flags=re.I,
    )
    s = re.sub(r"datetime\s*\(\s*'now'\s*\)", 'NOW()', s, flags=re.I)
    s = re.sub(r"date\s*\(\s*'now'\s*\)", 'CURDATE()', s, flags=re.I)
    s = re.sub(r"date\s*\(\s*([^,]+?)\s*,\s*'([+-]\d+)\s+days?'\s*\)", r'CAST(DATE_ADD(\1, INTERVAL \2 DAY) AS CHAR CHARACTER SET utf8mb4) COLLATE utf8mb4_unicode_ci', s, flags=re.I)
    return _replace_qmarks(s)


def _split_script(script):
    """Split SQL script into executable statements, keeping CREATE TRIGGER ... BEGIN ... END intact."""
    stmts = []
    buf = []
    in_trigger = False
    for raw_line in str(script or '').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('--'):
            continue
        buf.append(raw_line)
        joined = '\n'.join(buf)
        if re.match(r'^\s*CREATE\s+TRIGGER\b', joined, re.I):
            in_trigger = True
        if in_trigger:
            if re.search(r'\bEND\s*;\s*$', joined, re.I):
                stmts.append(joined.strip())
                buf = []
                in_trigger = False
        elif line.endswith(';'):
            stmts.append(joined.strip())
            buf = []
    if buf:
        rem = '\n'.join(buf).strip()
        if rem:
            stmts.append(rem)
    return stmts


class MySQLCursorWrapper:
    def __init__(self, cur, rows=None):
        self._cur = cur
        self._rows = rows

    @property
    def lastrowid(self):
        return self._cur.lastrowid if self._cur else 0

    @property
    def rowcount(self):
        return self._cur.rowcount if self._cur else 0

    def fetchone(self):
        if self._rows is not None:
            return self._rows[0] if self._rows else None
        raw = self._cur.fetchone()
        if raw is None:
            return None
        cols = [d[0] for d in self._cur.description]
        return MySQLRow(cols, raw)

    def fetchall(self):
        if self._rows is not None:
            return list(self._rows)
        raw_rows = self._cur.fetchall()
        if not self._cur.description:
            return []
        cols = [d[0] for d in self._cur.description]
        return [MySQLRow(cols, r) for r in raw_rows]

    def __iter__(self):
        return iter(self.fetchall())


class MySQLConnectionWrapper:
    def __init__(self, database_url):
        if not HAS_PYMYSQL:
            raise RuntimeError('PyMySQL is not installed.')
        cfg = parse_database_url(database_url)
        db_name = cfg.pop('database')
        # Ensure target database exists if user has permission
        boot = pymysql.connect(autocommit=True, **cfg)
        try:
            with boot.cursor() as c:
                c.execute(f"CREATE DATABASE IF NOT EXISTS `{db_name.replace('`', '')}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        finally:
            boot.close()
        self._conn = pymysql.connect(database=db_name, autocommit=True, **cfg)
        self._ensure_meta()

    def _ensure_meta(self):
        cur = self._conn.cursor()
        try:
            cur.execute(
                'CREATE TABLE IF NOT EXISTS _schema_meta '
                '(k VARCHAR(64) PRIMARY KEY, v VARCHAR(255) NOT NULL)'
            )
        finally:
            cur.close()

    def execute(self, sql, params=()):
        s = str(sql or '').strip()
        upper = s.upper()
        if upper == 'PRAGMA USER_VERSION':
            cur = self._conn.cursor()
            cur.execute("SELECT CAST(v AS UNSIGNED) AS user_version FROM _schema_meta WHERE k='user_version'")
            row = cur.fetchone()
            val = int(row[0]) if row else 0
            cur.close()
            return MySQLCursorWrapper(None, [MySQLRow(('user_version',), (val,))])
        m_uv = re.fullmatch(r'PRAGMA\s+user_version\s*=\s*(\d+)', s, re.I)
        if m_uv:
            cur = self._conn.cursor()
            cur.execute(
                "INSERT INTO _schema_meta(k, v) VALUES('user_version', %s) "
                "ON DUPLICATE KEY UPDATE v=VALUES(v)",
                (m_uv.group(1),),
            )
            cur.close()
            return MySQLCursorWrapper(None, [])
        m_ti = re.fullmatch(r'PRAGMA\s+table_info\(\s*([A-Za-z0-9_]+)\s*\)', s, re.I)
        if m_ti:
            tbl = m_ti.group(1)
            cur = self._conn.cursor()
            cur.execute(
                "SELECT ordinal_position - 1 AS cid, column_name AS name, column_type AS type, "
                "CASE WHEN is_nullable='NO' THEN 1 ELSE 0 END AS notnull, "
                "column_default AS dflt_value, "
                "CASE WHEN column_key='PRI' THEN 1 ELSE 0 END AS pk "
                "FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = %s "
                "ORDER BY ordinal_position",
                (tbl,),
            )
            rows = [MySQLRow(('cid', 'name', 'type', 'notnull', 'dflt_value', 'pk'), r) for r in cur.fetchall()]
            cur.close()
            return MySQLCursorWrapper(None, rows)

        if upper.startswith(('CREATE TABLE', 'ALTER TABLE', 'CREATE INDEX', 'CREATE UNIQUE INDEX')):
            translated = _translate_ddl(s)
        else:
            translated = _translate_dml(s)

        cur = self._conn.cursor()
        try:
            cur.execute(translated, tuple(params) if params is not None else ())
            return MySQLCursorWrapper(cur)
        except pymysql.err.OperationalError as exc:
            # Ignore duplicate index creation in CREATE INDEX IF NOT EXISTS emulation
            if exc.args and exc.args[0] == 1061 and 'IF NOT EXISTS' in upper:
                return MySQLCursorWrapper(cur, [])
            raise

    def executescript(self, script):
        for stmt in _split_script(script):
            upper = stmt.upper()
            if upper.startswith('CREATE TRIGGER'):
                m = re.match(
                    r"CREATE\s+TRIGGER\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z0-9_]+)\s+"
                    r"(BEFORE|AFTER)\s+(INSERT|UPDATE(?:\s+OF\s+[A-Za-z0-9_,\s]+)?|DELETE)\s+ON\s+([A-Za-z0-9_]+)\s+"
                    r"(?:WHEN\s+(.*?)\s+)?BEGIN\s+SELECT\s+RAISE\s*\(\s*ABORT\s*,\s*'([^']*)'\s*\)\s*;\s*END\s*;?",
                    stmt, re.I | re.S,
                )
                if m:
                    tname, timing, event, tbl, when_cond, msg = m.groups()
                    event_kw = event.split()[0].upper()
                    cur = self._conn.cursor()
                    try:
                        cur.execute(f'DROP TRIGGER IF EXISTS `{tname}`')
                        if when_cond:
                            wc = re.sub(
                                r"date\(\s*([^,]+?)\s*,\s*'\+1 day'\s*\)",
                                r'DATE_ADD(\1, INTERVAL 1 DAY)',
                                when_cond.strip(),
                                flags=re.I,
                            )
                            body = f"IF ({wc}) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = %s; END IF;"
                        else:
                            body = "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = %s;"
                        cur.execute(
                            f"CREATE TRIGGER `{tname}` {timing.upper()} {event_kw} ON `{tbl}` "
                            f"FOR EACH ROW BEGIN {body} END",
                            (msg,),
                        )
                    finally:
                        cur.close()
                    continue
            self.execute(stmt.rstrip(';'))

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()
