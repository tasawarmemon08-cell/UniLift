"""Minimal sqlite3-compatible adapter for Turso's Hrana HTTP v2 pipeline API."""

from __future__ import annotations

import base64
import http.client
import json
import re
import sqlite3
import ssl
from urllib.parse import urlparse

_LOCAL_ONLY_PRAGMAS = frozenset({'journal_mode', 'busy_timeout', 'synchronous'})
_DML_RE = re.compile(r'^\s*(?:INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|DROP)\b', re.IGNORECASE)
_BEGIN_RE = re.compile(r'^\s*BEGIN(?:\s+(?:DEFERRED|IMMEDIATE|EXCLUSIVE))?(?:\s+TRANSACTION)?\s*;?\s*$', re.IGNORECASE)
_COMMIT_RE = re.compile(r'^\s*(?:COMMIT|END)(?:\s+TRANSACTION)?\s*;?\s*$', re.IGNORECASE)
_ROLLBACK_RE = re.compile(r'^\s*ROLLBACK(?:\s+TRANSACTION)?\s*;?\s*$', re.IGNORECASE)
_PRAGMA_NAME_RE = re.compile(r'^\s*PRAGMA\s+(?:[A-Za-z_][A-Za-z0-9_]*\.)?([A-Za-z_][A-Za-z0-9_]*)', re.IGNORECASE)


def _normalize_http_url(raw_url: str) -> str:
    url = (raw_url or '').strip().rstrip('/')
    if url.startswith('libsql://'):
        url = 'https://' + url[len('libsql://'):]
    elif url.startswith('wss://'):
        url = 'https://' + url[len('wss://'):]
    elif url.startswith('ws://'):
        url = 'http://' + url[len('ws://'):]
    return url


def _encode_arg(value):
    if value is None:
        return {'type': 'null'}
    if isinstance(value, bool):
        return {'type': 'integer', 'value': '1' if value else '0'}
    if isinstance(value, int):
        return {'type': 'integer', 'value': str(value)}
    if isinstance(value, float):
        return {'type': 'float', 'value': value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {'type': 'blob', 'base64': base64.b64encode(bytes(value)).decode('ascii')}
    return {'type': 'text', 'value': str(value)}


def _decode_cell(cell):
    kind = cell.get('type')
    if kind == 'null':
        return None
    if kind == 'integer':
        return int(cell['value'])
    if kind == 'float':
        return float(cell['value'])
    if kind == 'blob':
        return base64.b64decode(cell['base64'])
    return cell.get('value')


def _is_local_only_pragma(sql: str) -> bool:
    m = _PRAGMA_NAME_RE.match(sql)
    return bool(m and m.group(1).lower() in _LOCAL_ONLY_PRAGMAS)


def _split_sql_statements(script: str) -> list[str]:
    """Split a SQL script on semicolons outside quotes and comments."""
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(script)
    in_single = False
    in_double = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        ch = script[i]
        nxt = script[i + 1] if i + 1 < n else ''

        if in_line_comment:
            if ch == '\n':
                in_line_comment = False
                buf.append(ch)
            i += 1
            continue

        if in_block_comment:
            if ch == '*' and nxt == '/':
                in_block_comment = False
                i += 2
            else:
                i += 1
            continue

        if in_single:
            buf.append(ch)
            if ch == "'":
                if nxt == "'":
                    buf.append(nxt)
                    i += 2
                    continue
                in_single = False
            i += 1
            continue

        if in_double:
            buf.append(ch)
            if ch == '"':
                if nxt == '"':
                    buf.append(nxt)
                    i += 2
                    continue
                in_double = False
            i += 1
            continue

        if ch == '-' and nxt == '-':
            in_line_comment = True
            i += 2
            continue

        if ch == '/' and nxt == '*':
            in_block_comment = True
            i += 2
            continue

        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue

        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue

        if ch == ';':
            stmt = ''.join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf.clear()
            i += 1
            continue

        buf.append(ch)
        i += 1

    tail = ''.join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


class TursoRow:
    """Row wrapper matching sqlite3.Row dict-key and integer-index access."""

    __slots__ = ('_cols', '_vals', '_index')

    def __init__(self, cols: list[str], vals: tuple):
        self._cols = cols
        self._vals = vals
        self._index = {col: idx for idx, col in enumerate(cols)}

    def keys(self) -> list[str]:
        return list(self._cols)

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._vals[key]
        if isinstance(key, str):
            return self._vals[self._index[key]]
        raise TypeError(f'Indices must be integers, slices, or strings, not {type(key).__name__}')

    def __iter__(self):
        return iter(self._vals)

    def __len__(self) -> int:
        return len(self._vals)

    def __repr__(self) -> str:
        return f'TursoRow({dict(zip(self._cols, self._vals))!r})'


class TursoCursor:
    """Cursor wrapper exposing fetchone/fetchall/iteration/lastrowid/rowcount."""

    def __init__(self, rows: list[TursoRow] | None = None, lastrowid=None, rowcount: int = -1):
        self._rows = rows or []
        self._pos = 0
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def fetchone(self):
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self):
        rest = self._rows[self._pos:]
        self._pos = len(self._rows)
        return rest

    def fetchmany(self, size: int = 1):
        end = min(self._pos + max(0, size), len(self._rows))
        chunk = self._rows[self._pos:end]
        self._pos = end
        return chunk

    def __iter__(self):
        return iter(self._rows[self._pos:])


class TursoConnection:
    """Minimal sqlite3-compatible connection backed by Turso's /v2/pipeline HTTP API."""

    def __init__(self, url: str, auth_token: str = '', timeout: float = 15.0):
        self._base_url = _normalize_http_url(url)
        if not self._base_url:
            raise ValueError('TURSO_DATABASE_URL cannot be empty.')
        self._token = (auth_token or '').strip()
        self._timeout = timeout
        self._baton: str | None = None
        self._in_tx = False
        self._closed = False
        self._http_conn: http.client.HTTPConnection | None = None
        self._http_target: tuple[str, str, int | None, str] | None = None
        self.row_factory = None
        self.outbox: list = []

    def _ensure_http(self, base_url: str):
        parsed = urlparse(base_url)
        scheme = parsed.scheme or 'https'
        host = parsed.hostname or ''
        port = parsed.port
        prefix = parsed.path.rstrip('/')
        target = (scheme, host, port, prefix)
        if self._http_conn is not None and self._http_target == target:
            return self._http_conn, prefix
        if self._http_conn is not None:
            try:
                self._http_conn.close()
            except Exception:
                pass
        if scheme == 'https':
            self._http_conn = http.client.HTTPSConnection(
                host, port or 443, timeout=self._timeout, context=ssl.create_default_context()
            )
        else:
            self._http_conn = http.client.HTTPConnection(host, port or 80, timeout=self._timeout)
        self._http_target = target
        return self._http_conn, prefix

    def _post_pipeline(self, requests: list[dict], allow_retry: bool = False) -> dict:
        payload_dict: dict = {'requests': requests}
        if self._baton:
            payload_dict['baton'] = self._baton
        body = json.dumps(payload_dict).encode('utf-8')
        headers = {'Content-Type': 'application/json'}
        if self._token:
            headers['Authorization'] = f'Bearer {self._token}'

        attempts = 2 if allow_retry else 1
        last_exc: Exception | None = None
        for attempt in range(attempts):
            conn, prefix = self._ensure_http(self._base_url)
            try:
                conn.request('POST', f'{prefix}/v2/pipeline', body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status >= 400:
                    msg = raw.decode('utf-8', errors='replace')
                    raise sqlite3.OperationalError(f'Turso HTTP {resp.status}: {msg}')
                data = json.loads(raw.decode('utf-8'))
                if 'baton' in data:
                    self._baton = data['baton']
                if data.get('base_url'):
                    self._base_url = _normalize_http_url(data['base_url'])
                return data
            except (http.client.HTTPException, OSError) as exc:
                last_exc = exc
                try:
                    conn.close()
                except Exception:
                    pass
                self._http_conn = None
                if attempt == 0 and allow_retry:
                    continue
                raise sqlite3.OperationalError(f'Turso connection failed: {exc}') from exc
        raise sqlite3.OperationalError(f'Turso connection failed: {last_exc}')

    @staticmethod
    def _raise_for_error(err: dict):
        code = str(err.get('code') or '')
        message = str(err.get('message') or 'Turso query error')
        if code.startswith('SQLITE_CONSTRAINT'):
            raise sqlite3.IntegrityError(message)
        raise sqlite3.OperationalError(f'{code}: {message}' if code else message)

    @staticmethod
    def _cursor_from_result(result: dict) -> TursoCursor:
        cols = [c['name'] for c in result.get('cols', [])]
        rows = [
            TursoRow(cols, tuple(_decode_cell(cell) for cell in row))
            for row in result.get('rows', [])
        ]
        lastrowid = result.get('last_insert_rowid')
        if lastrowid is not None:
            lastrowid = int(lastrowid)
        rowcount = result.get('affected_row_count')
        rowcount = int(rowcount) if rowcount is not None else -1
        return TursoCursor(rows=rows, lastrowid=lastrowid, rowcount=rowcount)

    @staticmethod
    def _stmt(sql: str, params=()) -> dict:
        stmt: dict = {'sql': sql}
        if params:
            stmt['args'] = [_encode_arg(p) for p in params]
        return stmt

    def execute(self, sql: str, params=()) -> TursoCursor:
        if self._closed:
            raise sqlite3.ProgrammingError('Cannot operate on a closed database.')
        if _is_local_only_pragma(sql):
            return TursoCursor()

        if _BEGIN_RE.match(sql):
            if self._in_tx:
                return TursoCursor()
            data = self._post_pipeline([{'type': 'execute', 'stmt': self._stmt(sql)}], allow_retry=not self._baton)
            res = data['results'][0]
            if res.get('type') == 'error':
                self._raise_for_error(res['error'])
            self._in_tx = True
            return TursoCursor()

        if _COMMIT_RE.match(sql):
            self.commit()
            return TursoCursor()

        if _ROLLBACK_RE.match(sql):
            self.rollback()
            return TursoCursor()

        requests = []
        started_tx = False
        if not self._in_tx and _DML_RE.match(sql):
            requests.append({'type': 'execute', 'stmt': {'sql': 'BEGIN'}})
            started_tx = True

        requests.append({'type': 'execute', 'stmt': self._stmt(sql, params)})
        # Allow socket-reuse retry only if we have no active baton yet (first call on idle connection)
        data = self._post_pipeline(requests, allow_retry=(self._baton is None))

        if started_tx:
            begin_res = data['results'][0]
            if begin_res.get('type') == 'error':
                self._raise_for_error(begin_res['error'])
            self._in_tx = True
            exec_res = data['results'][1]
        else:
            exec_res = data['results'][0]

        if exec_res.get('type') == 'error':
            self._raise_for_error(exec_res['error'])
        return self._cursor_from_result(exec_res['response']['result'])

    def executescript(self, sql_script: str) -> TursoCursor:
        if self._closed:
            raise sqlite3.ProgrammingError('Cannot operate on a closed database.')
        if self._in_tx:
            self.commit()
        stmts = [s for s in _split_sql_statements(sql_script) if not _is_local_only_pragma(s)]
        if not stmts:
            return TursoCursor()
        requests = [{'type': 'execute', 'stmt': {'sql': s}} for s in stmts]
        data = self._post_pipeline(requests, allow_retry=(self._baton is None))
        last_cursor = TursoCursor()
        for item in data.get('results', []):
            if item.get('type') == 'error':
                self._raise_for_error(item['error'])
            if item.get('response', {}).get('type') == 'execute':
                last_cursor = self._cursor_from_result(item['response']['result'])
        return last_cursor

    def commit(self):
        if self._closed or not self._in_tx:
            return
        try:
            data = self._post_pipeline([{'type': 'execute', 'stmt': {'sql': 'COMMIT'}}])
            res = data['results'][0]
            if res.get('type') == 'error':
                self._raise_for_error(res['error'])
        finally:
            self._in_tx = False

    def rollback(self):
        if self._closed or not self._in_tx:
            return
        try:
            self._post_pipeline([{'type': 'execute', 'stmt': {'sql': 'ROLLBACK'}}])
        except Exception:
            pass
        finally:
            self._in_tx = False

    def close(self):
        if self._closed:
            return
        try:
            if self._baton:
                try:
                    self._post_pipeline([{'type': 'close'}])
                except Exception:
                    pass
                self._baton = None
            if self._http_conn is not None:
                try:
                    self._http_conn.close()
                except Exception:
                    pass
                self._http_conn = None
        finally:
            self._in_tx = False
            self._closed = True
