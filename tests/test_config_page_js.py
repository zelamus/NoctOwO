"""Run the Settings page script under node with a minimal DOM shim.

The Python suite never executes page JavaScript, which let a
ReferenceError ship in renderForm. This smoke test extracts the config
script from the served page, runs it against a stub DOM with a fixture
schema, and asserts the form, sidebar and section switching render.
"""

import json
import re
import shutil
import subprocess

import pytest

from cogs import dashboard

SHIM = r"""
'use strict';
const fs = require('fs');

const allEls = [];
let escMode = new WeakSet();

function escapeHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

class El {
  constructor(tag) {
    this.tagName = (tag || 'div').toUpperCase();
    this.children = [];
    this.dataset = {};
    this.style = {};
    this._listeners = {};
    this._innerHTML = '';
    this._text = '';
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.id = '';
    this.className = '';
    this._classes = new Set();
    const self = this;
    this.classList = {
      add(c) { self._classes.add(c); },
      remove(c) { self._classes.delete(c); },
      toggle(c, force) {
        if (force === undefined) { self._classes.has(c) ? self._classes.delete(c) : self._classes.add(c); }
        else if (force) { self._classes.add(c); } else { self._classes.delete(c); }
      },
      contains(c) { return self._classes.has(c); },
    };
    allEls.push(this);
  }
  set textContent(v) { this._text = String(v == null ? '' : v); escMode.add(this); }
  get textContent() { return this._text; }
  set innerHTML(v) {
    this._innerHTML = String(v);
    this._hosts = null;
    this._labels = null;
    this._buttons = null;
    if (this.id === 'config-sections') {
      this._buttons = [];
      const re = /<button[^>]*class="([^"]*)"[^>]*(?:data-section|data-group)="([^"]+)"/g;
      let m;
      while ((m = re.exec(this._innerHTML))) {
        const b = new El('button');
        m[1].split(/\s+/).forEach(c => { if (c) b._classes.add(c); });
        if (this._innerHTML.indexOf('data-section="' + m[2] + '"') >= 0 && m[1].indexOf('section-btn') >= 0) {
          b.dataset.section = m[2];
        } else {
          b.dataset.group = m[2];
        }
        this._buttons.push(b);
      }
    }
  }
  get innerHTML() {
    if (escMode.has(this) && this._innerHTML === '') return escapeHtml(this._text);
    return this._innerHTML;
  }
  closest(sel) {
    const name = sel.replace(/^\./, '');
    return this._classes.has(name) ? this : null;
  }
  appendChild(c) { this.children.push(c); return c; }
  addEventListener(n, f) { (this._listeners[n] = this._listeners[n] || []).push(f); }
  setAttribute(k, v) { this['_attr_' + k] = String(v); }
  getAttribute(k) { return this['_attr_' + k]; }
  querySelectorAll(sel) {
    if (sel === '.config-control') {
      if (!this._hosts) {
        this._hosts = [];
        const re = /<div class="config-control" data-path="([^"]+)"/g;
        let m;
        while ((m = re.exec(this._innerHTML))) {
          const h = new El('div');
          h.dataset.path = m[1];
          this._hosts.push(h);
        }
      }
      return this._hosts;
    }
    if (sel === 'input') return this.children.filter(c => c.tagName === 'INPUT');
    return [];
  }
  querySelector(sel) {
    const m = sel.match(/\[data-path="([^"]+)"\]/);
    if (m) {
      if (!this._labels) {
        this._labels = {};
        const re = /<label class="config-label" data-path="([^"]+)"/g;
        let x;
        while ((x = re.exec(this._innerHTML))) this._labels[x[1]] = new El('label');
      }
      return this._labels[m[1]] || null;
    }
    return null;
  }
}

const byId = {};
function reg(id, tag) {
  const e = new El(tag || 'div');
  e.id = id;
  byId[id] = e;
  return e;
}
const els = {
  '#config-feedback': reg('config-feedback'),
  '#config-form': reg('config-form'),
  '#config-sections': reg('config-sections'),
  '#config-search': reg('config-search', 'input'),
  '#config-dirty': reg('config-dirty'),
  '#btn-config-save': reg('btn-config-save', 'button'),
  '#btn-config-reset': reg('btn-config-reset', 'button'),
  '#config-section-select': reg('config-section-select', 'select'),
};

const domReady = [];
global.document = {
  querySelector(s) { return els[s] || null; },
  querySelectorAll() { return []; },
  createElement(t) { return new El(t); },
  addEventListener(n, f) { if (n === 'DOMContentLoaded') domReady.push(f); },
  getElementById(id) { return byId[id] || null; },
};
global.window = {
  addEventListener() {},
  scrollTo() {},
  location: { search: '?section=Schedule', href: 'http://local/config?section=Schedule' },
};
global.history = { replaceState() {} };
global.fetch = async (path, opts) => {
  if (path === '/api/config' && !(opts && opts.method)) {
    return { ok: true, status: 200, json: async () => JSON.parse(fs.readFileSync(process.argv[3], 'utf8')) };
  }
  return { ok: true, status: 200, json: async () => ({ ok: true, changed: [], values: {} }) };
};

const code = fs.readFileSync(process.argv[2], 'utf8');

function fail(msg) {
  console.error('SMOKE-FAIL: ' + msg);
  process.exit(1);
}

async function flush() {
  for (let i = 0; i < 8; i++) await new Promise(r => setTimeout(r, 5));
}

(async () => {
  try {
    eval(code);
    for (const f of domReady) f();
    await flush();

    const form = els['#config-form'];
    const html = form.innerHTML;
    if (!html.includes('Daily window for this bot')) fail('schedule form missing daily toggle');
    if (!html.includes('section-subhead')) fail('schedule subgroups missing');
    if (!html.includes('Daily window') || !html.includes('Weekly schedule')) fail('subheads missing');
    if (!html.includes('Weekly schedule')) fail('weekly toggle missing');

    const sidebar = els['#config-sections'].innerHTML;
    if (!sidebar.includes('data-section="Schedule"')) fail('sidebar missing Schedule');
    if (!sidebar.includes('data-group="Automation"')) fail('sidebar missing Automation group');

    const selects = allEls.filter(e => e.tagName === 'SELECT');
    const optionTexts = selects.flatMap(s => s.children.map(o => o.textContent));
    if (!optionTexts.includes('Start and stop the process')) fail('choice label not rendered: ' + optionTexts.join(','));

    const sectionsEl = els['#config-sections'];
    function clickSection(name) {
      const btn = (sectionsEl._buttons || []).find(b => b.dataset.section === name);
      if (!btn) fail('no sidebar button for ' + name);
      const handler = sectionsEl._listeners.click[0];
      handler({ target: btn });
    }

    clickSection('Gems');
    await flush();
    if (!form.innerHTML.includes('Required gem numbers')) fail('gems section did not render');

    clickSection('Custom commands');
    await flush();
    if (!form.innerHTML.includes('/p/gambling')) fail('entries editor link missing');
    if (!form.innerHTML.includes('Edit entries')) fail('entries editor label missing');

    clickSection('Schedule');
    await flush();
    if (!form.innerHTML.includes('Weekly mode')) fail('schedule section did not re-render');

    console.log('SMOKE-PASS');
  } catch (e) {
    fail(e && e.stack ? e.stack : String(e));
  }
})();
"""

FIXTURE = {
    "values": {
        "general": {"command_prefix": "!", "startup_delay_secs": 2},
        "gems": {"numbers": [1, 3, 4]},
        "hunting": {"autohunt_buffer_secs": [7200, 14400]},
        "schedule": {"enabled": False, "mode": "full"},
        "humanizer": {"schedule_enabled": False},
        "custom_commands": {"entries": []},
    },
    "schema": [
        {"path": "general.command_prefix", "type": "str", "default": "!",
         "label": "Command prefix", "section": "General", "help": "Prefix.",
         "restart": True, "read_only": False, "hidden": False},
        {"path": "general.startup_delay_secs", "type": "int", "default": 2,
         "min": 0, "max": 120, "label": "Startup delay (s)", "section": "General",
         "help": "Pause.", "restart": False, "read_only": False, "hidden": False},
        {"path": "gems.numbers", "type": "int_list", "default": [1, 3, 4],
         "label": "Required gem numbers", "section": "Gems", "help": "Gems.",
         "restart": False, "read_only": False, "hidden": False},
        {"path": "hunting.autohunt_buffer_secs", "type": "pair_int",
         "default": [7200, 14400], "label": "Autohunt buffer (s)",
         "section": "Hunting", "help": "Wait.", "restart": False,
         "read_only": False, "hidden": False},
        {"path": "humanizer.schedule_enabled", "type": "bool", "default": False,
         "label": "Daily window for this bot", "section": "Schedule",
         "help": "Rest.", "restart": False, "read_only": False, "hidden": False},
        {"path": "schedule.enabled", "type": "bool", "default": False,
         "label": "Weekly schedule", "section": "Schedule", "help": "Grid.",
         "restart": False, "read_only": False, "hidden": False},
        {"path": "schedule.mode", "type": "choice", "default": "full",
         "choices": [
             {"value": "full", "label": "Start and stop the process"},
             {"value": "start_only", "label": "Only start the process"},
         ],
         "label": "Weekly mode", "section": "Schedule", "help": "Mode.",
         "restart": False, "read_only": False, "hidden": False},
        {"path": "custom_commands.entries", "type": "json", "default": [],
         "label": "Entries", "section": "Custom commands", "help": "Rows.",
         "restart": False, "read_only": False, "hidden": False,
         "editor": "link:/p/gambling",
         "editor_label": "Edit entries on the Gambling page"},
    ],
}


def _config_script() -> str:
    blocks = re.findall(r"<script>(.*?)</script>", dashboard.CONFIG_PAGE, re.S)
    for block in blocks:
        if "function renderForm" in block:
            return block
    raise AssertionError("config page script not found")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_config_page_script_renders(tmp_path):
    """The served settings script renders sections with no exception."""
    shim = tmp_path / "shim.js"
    script = tmp_path / "page.js"
    fixture = tmp_path / "fixture.json"
    shim.write_text(SHIM, encoding="utf-8")
    script.write_text(_config_script(), encoding="utf-8")
    fixture.write_text(json.dumps(FIXTURE), encoding="utf-8")

    result = subprocess.run(
        ["node", str(shim), str(script), str(fixture)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "SMOKE-PASS" in result.stdout, result.stdout + result.stderr
    assert result.returncode == 0


TOAST_SHIM = r"""
'use strict';
const fs = require('fs');
let host = { children: [], appendChild(c) { this.children.push(c); } };
global.document = {
  getElementById(id) { return id === 'toast' ? host : null; },
  createElement(tag) { return { className: '', textContent: '', remove() {} }; },
};
global.window = {};
const code = fs.readFileSync(process.argv[2], 'utf8');
eval(code);
window.toast('Settings saved', 'ok');
window.toast('Settings saved', 'ok');
window.toast('Could not save', 'error');
if (host.children.length !== 3) {
  console.error('expected 3 toasts, got ' + host.children.length);
  process.exit(1);
}
console.log('TOAST-PASS');
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_shared_toast_runs_in_strict_mode(tmp_path):
    """The shared toast helper must not throw in strict mode."""
    from webui.shell import HELPERS_JS

    match = re.search(r"window\.toast = function toast\(msg, kind\)\{.*?\n\};", HELPERS_JS, re.S)
    assert match, "toast helper not found"
    shim = tmp_path / "toast_shim.js"
    snippet = tmp_path / "toast.js"
    shim.write_text(TOAST_SHIM, encoding="utf-8")
    snippet.write_text(match.group(0), encoding="utf-8")

    result = subprocess.run(
        ["node", str(shim), str(snippet)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "TOAST-PASS" in result.stdout, result.stdout + result.stderr
    assert result.returncode == 0
