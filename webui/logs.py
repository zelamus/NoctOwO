"""webui/logs.py — the Logs page, the ring buffer and its API.

``RingBuffer`` keeps the last 500 formatted records in memory, so the owner
can read the bot log from the browser without opening a console.  Nothing is
written to disk.

The page polls ``GET /api/logs`` every 5 seconds while the tab is visible.
Every line reaches the DOM through ``textContent``.
"""

from __future__ import annotations

import collections
import hashlib
import inspect
import json
import logging
import threading
import time

from aiohttp import web

import webui
from core import shared_state

log = logging.getLogger(__name__)

MAX_RECORDS = 500
MAX_TEXT = 2000
DEFAULT_LINES = 200
MAX_SEARCH = 200

LEVELS = ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG")
_LEVEL_VALUES = {name: logging.getLevelName(name) for name in LEVELS}

_BODY = """\
<div class="page-head">
  <div>
    <h1 class="page-title">Logs</h1>
    <p class="page-sub">The last 500 records from this process. The buffer is in memory and clears on a restart. A poll reads every 5 seconds while this tab is visible.</p>
  </div>
  <div class="page-actions">
    <span class="badge live" id="lg-live">auto</span>
    <span class="as-of" id="lg-updated">not read yet</span>
  </div>
</div>

<div class="stat-grid">
  <div class="stat"><span>Lines shown</span><b id="lg-shown">&mdash;</b><small>after filters</small></div>
  <div class="stat"><span>Errors</span><b id="lg-errors">&mdash;</b><small>ERROR or CRITICAL in shown lines</small></div>
</div>

<div class="app">
  <section class="card col-12">
    <div class="card-head">
      <div>
        <div class="card-label">filters</div>
        <div class="card-sub">Narrow the list by level, text or line count.</div>
      </div>
      <div class="card-actions">
        <button class="btn btn-sm" id="lg-refresh" type="button">Refresh</button>
        <button class="btn btn-sm" id="lg-copy" type="button">Copy</button>
      </div>
    </div>
    <div class="form-grid">
      <div class="field">
        <label class="field-label" for="lg-level">Minimum level</label>
        <select class="select" id="lg-level">
          <option value="">All levels</option>
          <option value="DEBUG">DEBUG</option>
          <option value="INFO">INFO</option>
          <option value="WARNING">WARNING</option>
          <option value="ERROR">ERROR</option>
          <option value="CRITICAL">CRITICAL</option>
        </select>
      </div>
      <div class="field">
        <label class="field-label" for="lg-search">Search text</label>
        <input class="input" type="search" id="lg-search" maxlength="200"
               placeholder="search text">
      </div>
      <div class="field">
        <label class="field-label" for="lg-lines">Line count</label>
        <input class="input" type="number" id="lg-lines" min="1" max="500" value="200">
      </div>
      <label class="field switch-field">
        <span class="field-label">Auto refresh</span>
        <input type="checkbox" id="lg-auto" checked>
        <small>Read again every 5 seconds.</small>
      </label>
    </div>
  </section>

  <section class="card col-12">
    <div class="card-head">
      <div>
        <div class="card-label">records</div>
        <div class="card-sub">Newest last. The list scrolls inside this card.</div>
      </div>
      <div class="card-actions">
        <span class="form-note" id="lg-meta"></span>
      </div>
    </div>
    <div style="max-height:62vh;overflow:auto">
      <table class="table">
        <thead><tr><th>Time</th><th>Kind</th><th>Text</th></tr></thead>
        <tbody id="lg-host" style="font-family:var(--mono);font-size:0.77rem"></tbody>
      </table>
    </div>
  </section>
</div>
"""

_SCRIPT = r"""
(function(){
'use strict';

const host = document.getElementById('lg-host');
if(!host) return;

const levelSel = document.getElementById('lg-level');
const searchBox = document.getElementById('lg-search');
const linesBox = document.getElementById('lg-lines');
const autoBox = document.getElementById('lg-auto');
const metaLine = document.getElementById('lg-meta');

let current = [];
let busy = false;
let refreshQueued = false;
let timer = null;
let etag = null;

function levelClass(level){
  const name = String(level || '').toUpperCase();
  if(name === 'ERROR' || name === 'CRITICAL') return 'err';
  if(name === 'WARNING') return 'warn';
  if(name === 'DEBUG') return '';
  return 'accent';
}

function setUpdated(){
  const el = document.getElementById('lg-updated');
  if(el) el.textContent = 'updated ' + new Date().toLocaleTimeString([], {hour12: false});
}

function paintLive(){
  const el = document.getElementById('lg-live');
  if(!el) return;
  const on = !!(autoBox && autoBox.checked);
  el.textContent = on ? 'auto' : 'paused';
  el.className = 'badge' + (on ? ' live' : '');
}

function emptyRow(){
  const row = document.createElement('tr');
  const cell = document.createElement('td');
  cell.colSpan = 3;
  const box = document.createElement('div');
  box.className = 'empty';
  const title = document.createElement('div');
  title.className = 'empty-title';
  title.textContent = 'No log lines match these filters.';
  box.append(title, 'Change a filter or wait for the next cycle.');
  cell.appendChild(box);
  row.appendChild(cell);
  host.appendChild(row);
}

function render(data){
  const pane = host.closest('div');
  const prevTop = pane ? pane.scrollTop : 0;
  const nearBottom = !!pane && (pane.scrollHeight - pane.scrollTop - pane.clientHeight <= 40);
  const items = (data && Array.isArray(data.lines)) ? data.lines : [];
  current = items;
  host.textContent = '';
  if(!items.length) emptyRow();
  items.forEach(function(item){
    const row = document.createElement('tr');
    const ts = document.createElement('td');
    ts.textContent = String(item.ts == null ? '' : item.ts);
    ts.style.whiteSpace = 'nowrap';
    ts.style.color = 'var(--ink-muted)';
    const lv = document.createElement('td');
    const tag = document.createElement('span');
    tag.className = 'badge ' + levelClass(item.level);
    tag.textContent = String(item.level == null ? '' : item.level);
    lv.appendChild(tag);
    const text = document.createElement('td');
    text.style.whiteSpace = 'pre-wrap';
    text.style.overflowWrap = 'anywhere';
    text.textContent = String(item.text == null ? '' : item.text);
    row.append(ts, lv, text);
    host.appendChild(row);
  });
  const matching = data && data.matching != null ? Number(data.matching)
    : (data && data.filtered_total != null ? Number(data.filtered_total)
    : (data && data.count != null ? Number(data.count) : items.length));
  const buffered = data && data.buffered != null ? Number(data.buffered)
    : (data && data.buffer_total != null ? Number(data.buffer_total)
    : (data && data.total != null ? Number(data.total) : matching));
  metaLine.textContent = items.length + ' shown of ' + matching + ' matching, '
    + buffered + ' buffered';
  const errors = items.filter(function(item){
    const name = String(item.level || '').toUpperCase();
    return name === 'ERROR' || name === 'CRITICAL';
  }).length;
  const shownEl = document.getElementById('lg-shown');
  if(shownEl) shownEl.textContent = String(items.length);
  const errorsEl = document.getElementById('lg-errors');
  if(errorsEl) errorsEl.textContent = String(errors);
  setUpdated();
  paintLive();
  if(pane){
    if(autoBox && autoBox.checked && nearBottom){
      pane.scrollTop = pane.scrollHeight;
    }else{
      pane.scrollTop = prevTop;
    }
  }
}

function params(){
  const out = new URLSearchParams();
  const count = parseInt(linesBox.value, 10);
  out.set('lines', String(Number.isFinite(count) ? count : 200));
  if(levelSel.value) out.set('level', levelSel.value);
  const search = searchBox.value.trim();
  if(search) out.set('search', search);
  return out.toString();
}

async function refresh(){
  if(document.hidden) return;
  if(busy){ refreshQueued = true; return; }
  busy = true;
  try{
    const opts = etag ? {headers: {'If-None-Match': etag}} : undefined;
    const data = await api('/api/logs?' + params(), opts);
    if(data && data.etag) etag = String(data.etag);
    render(data);
  }catch(e){
    if(!(e && e.status === 304)){   // 304: unchanged since the last poll
      metaLine.textContent = 'Could not read the log: ' + e.message;
      toast(e.message, 'error');
    }
  }finally{
    busy = false;
  }
  if(refreshQueued){ refreshQueued = false; await refresh(); }
}

function schedule(){
  if(timer) clearTimeout(timer);
  timer = setTimeout(refresh, 250);
}

async function copyAll(){
  const text = current.map(function(item){
    return [item.ts, item.level, item.name, item.text]
      .filter(function(part){ return part != null && part !== ''; })
      .join(' ');
  }).join('\n');
  if(!text){
    toast('Nothing to copy', 'warn');
    return;
  }
  let ok = false;
  try{
    await navigator.clipboard.writeText(text);
    ok = true;
  }catch(e){
    const box = document.createElement('textarea');
    box.value = text;
    box.setAttribute('readonly', '');
    box.style.position = 'fixed';
    box.style.top = '-1000px';
    document.body.appendChild(box);
    box.select();
    try{ ok = document.execCommand('copy'); }catch(err){ ok = false; }
    box.remove();
  }
  toast(ok ? 'Copied ' + current.length + ' line(s)' : 'Copy failed',
        ok ? 'ok' : 'error');
}

levelSel.addEventListener('change', refresh);
linesBox.addEventListener('change', refresh);
searchBox.addEventListener('input', schedule);
autoBox.addEventListener('change', function(){
  paintLive();
  if(this.checked) refresh();
});
document.getElementById('lg-refresh').addEventListener('click', refresh);
document.getElementById('lg-copy').addEventListener('click', copyAll);
document.addEventListener('visibilitychange', function(){
  if(!document.hidden) refresh();
});

setInterval(function(){
  if(document.hidden) return;
  if(!autoBox.checked) return;
  refresh();
}, 5000);

refresh();

})();
"""

_HANDLER: RingBuffer | None = None
_HANDLER_LOCK = threading.Lock()


def _stamp(created: float) -> str:
    """Return a local timestamp with milliseconds, or an empty string."""
    try:
        moment = float(created)
    except (TypeError, ValueError):
        return ""
    try:
        whole = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(moment))
    except (OSError, ValueError):
        return ""
    return f"{whole}.{int((moment % 1.0) * 1000):03d}"


class RingBuffer(logging.Handler):
    """Keep the last ``capacity`` formatted records in memory."""

    def __init__(self, capacity: int = MAX_RECORDS) -> None:
        super().__init__()
        try:
            size = int(capacity)
        except (TypeError, ValueError):
            size = MAX_RECORDS
        self.capacity = max(1, size)
        self.records: collections.deque = collections.deque(maxlen=self.capacity)

    def emit(self, record: logging.LogRecord) -> None:
        """Format one record and keep it.  Never raises."""
        try:
            text = self.format(record)
        except Exception:
            self.handleError(record)
            return
        self.records.append({
            "ts": _stamp(record.created),
            "level": str(record.levelname or "INFO"),
            "name": str(record.name or ""),
            "text": str(text)[:MAX_TEXT],
        })

    def clear(self) -> None:
        """Drop every record."""
        self.records.clear()


def install_handler() -> RingBuffer:
    """Add the ring buffer to the root logger, once per process."""
    global _HANDLER
    with _HANDLER_LOCK:
        if _HANDLER is not None:
            return _HANDLER
        handler = RingBuffer()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logging.getLogger().addHandler(handler)
        _HANDLER = handler
        return handler


def _level_value(name: object) -> int:
    """Return the numeric level of a name, or 0 for an unknown name."""
    text = str(name or "").strip().upper()
    value = _LEVEL_VALUES.get(text)
    return int(value) if isinstance(value, int) else 0


def _level_floor(level: object) -> int | None:
    """Return the minimum numeric level for a filter, or None for no filter."""
    text = str(level or "").strip().upper()
    value = _LEVEL_VALUES.get(text)
    return int(value) if isinstance(value, int) else None


def _records() -> list[dict]:
    """Return the buffered records, oldest first."""
    handler = _HANDLER
    if handler is None:
        return []
    try:
        return list(handler.records)
    except Exception:
        return []


def _fallback() -> list[dict]:
    """Return the shared_state activity log when the buffer is empty."""
    entries: list[str] = []
    try:
        snapshot = shared_state.get_snapshot()
    except Exception:
        snapshot = None
    if inspect.isawaitable(snapshot):
        close = getattr(snapshot, "close", None)
        if callable(close):
            close()
        snapshot = None
    if isinstance(snapshot, dict):
        raw = snapshot.get("activity_log")
        if isinstance(raw, list):
            entries = [str(item) for item in raw]
    if not entries:
        getter = getattr(shared_state, "get_state_sync", None)
        if callable(getter):
            try:
                state = getter()
            except Exception:
                state = None
            raw = getattr(state, "activity_log", None)
            if isinstance(raw, list):
                entries = [str(item) for item in raw]
    return [
        {"ts": "", "level": "INFO", "name": "activity", "text": text[:MAX_TEXT]}
        for text in reversed(entries)
    ]


def _filtered_records(
    level: str | None = None,
    search: str | None = None,
) -> tuple[list[dict], int]:
    """Return every matching record and the total number buffered."""
    items = _records() or _fallback()
    floor = _level_floor(level)
    needle = str(search or "").strip().lower()

    selected: list[dict] = []
    for item in items:
        if floor is not None and _level_value(item.get("level")) < floor:
            continue
        if needle and needle not in str(item.get("text", "")).lower():
            continue
        selected.append(item)
    return selected, len(items)


def read_lines(
    limit: int = DEFAULT_LINES,
    level: str | None = None,
    search: str | None = None,
) -> list[dict]:
    """Return the newest matching records, newest last.

    ``level`` is a minimum level name.  ``search`` is a case-insensitive
    substring of the text.  ``limit`` is clamped to 1..500.
    """
    try:
        count = int(limit)
    except (TypeError, ValueError):
        count = DEFAULT_LINES
    count = max(1, min(MAX_RECORDS, count))

    selected, _buffered = _filtered_records(level=level, search=search)
    return selected[-count:]


def _if_none_match(request) -> str:
    """Return the If-None-Match value, or "" when the request has none."""
    try:
        value = request.headers.get("If-None-Match")
    except Exception:
        return ""
    return str(value or "").strip()


async def handle_logs(request, dashboard=None) -> web.Response:
    """GET /api/logs?lines=100&level=WARNING&search=text"""
    query = request.query
    try:
        lines = int(query.get("lines", DEFAULT_LINES))
    except (TypeError, ValueError):
        lines = DEFAULT_LINES
    lines = max(1, min(MAX_RECORDS, lines))

    level = str(query.get("level") or "").strip().upper()
    if level not in LEVELS:
        level = ""
    search = str(query.get("search") or "").strip()[:MAX_SEARCH]

    matching, buffered = _filtered_records(
        level=level or None,
        search=search or None,
    )
    items = matching[-lines:]
    data = {
        "lines": items,
        "count": len(items),
        "matching": len(matching),
        "filtered_total": len(matching),
        "buffered": buffered,
        "buffer_total": buffered,
        "total": buffered,
    }
    etag = hashlib.sha1(
        json.dumps(data, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if _if_none_match(request) == etag:
        return web.Response(status=304, headers=headers)
    data["etag"] = etag
    return web.json_response(data, headers=headers)


def register(app, dashboard) -> None:
    """Register the Logs page, its buffer and its guarded route."""
    install_handler()
    webui.register(webui.Page(
        slug="logs",
        title="Logs",
        nav="Logs",
        body=_BODY,
        script=_SCRIPT,
        order=75,
        admin=True,
        needs_bot=False,
    ))

    async def get_logs(request):
        return await handle_logs(request, dashboard)

    app.router.add_get("/api/logs", dashboard.guard(get_logs))
