"""webui/shell.py — the HTML document skeleton shared by every page.

One document, one header, one helper script.  A page supplies its own body
HTML (or a callable that builds it) and optional inline CSS and JS.
"""

from __future__ import annotations

import html

from core import config

SHELL_CSS = """\
body{min-height:100vh}
#page{max-width:1240px;margin:0 auto 20px}
#toast{
  position:fixed;right:18px;bottom:18px;z-index:300;
  display:flex;flex-direction:column;gap:8px;
  max-width:min(360px,90vw);pointer-events:none;
}
.toast{
  pointer-events:auto;
  font-family:var(--mono,monospace);font-size:0.81rem;line-height:1.4;
  padding:9px 12px;border-radius:var(--radius-sm,6px);
  background:color-mix(in srgb, var(--surface,#111111) 92%, transparent);color:var(--ink,#F5F5F5);
  border:1px solid var(--hairline,#2A2A2A);
  box-shadow:0 8px 24px rgba(0,0,0,0.5);
  overflow-wrap:anywhere;
}
.toast.ok{border-color:var(--green,#7ED99A);color:var(--green,#7ED99A)}
.toast.warn{border-color:var(--amber,#FFB347);color:var(--amber,#FFB347)}
.toast.error{border-color:var(--red,#FF6467);color:var(--red,#FF6467)}
.confirm-overlay{position:fixed;inset:0;z-index:400;background:rgba(5,6,10,0.66);display:flex;align-items:center;justify-content:center;padding:16px}
.confirm-box{max-width:440px;width:100%;padding:18px}
.confirm-text{font-size:0.9rem;line-height:1.5;color:var(--ink,#F5F5F5);margin:0 0 16px}
.confirm-row{display:flex;justify-content:flex-end;gap:10px}
"""

FOOTER_HTML = """<footer id="page-foot">
  <span class="foot-brand">NoctOwo</span>
  <span class="foot-sep"></span>
  <span class="foot-item"><b id="foot-cycle">&mdash;</b> cycles</span>
  <span class="foot-sep"></span>
  <span class="foot-item"><b id="foot-uptime">&mdash;</b> uptime</span>
  <span class="foot-sep"></span>
  <span class="foot-item">snapshot <b id="foot-age">&mdash;</b> old</span>
  <span class="foot-sep"></span>
  <span class="foot-item"><span class="dot" id="conn-dot"></span> <span id="conn-label">online</span></span>
</footer>"""

HELPERS_JS = r"""
(function(){
'use strict';

window.escapeHtml = function escapeHtml(s){
  const d = document.createElement('div');
  d.textContent = String(s == null ? '' : s);
  return d.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;');
};

window.refreshIcons = function(){ if(window.lucide && window.lucide.createIcons){ window.lucide.createIcons(); } };

window.fmtNum = function fmtNum(n){
  if(n == null || n === '') return '\u2014';
  const v = Number(n);
  return Number.isFinite(v) ? v.toLocaleString('en-US') : String(n);
};

window.fmtAge = function fmtAge(secs){
  if(secs == null || !Number.isFinite(Number(secs))) return '\u2014';
  const s = Math.max(0, Math.floor(Number(secs)));
  if(s < 60) return s + 's';
  if(s < 3600) return Math.floor(s / 60) + 'm';
  if(s < 86400) return Math.floor(s / 3600) + 'h ' + Math.floor((s % 3600) / 60) + 'm';
  return Math.floor(s / 86400) + 'd ' + Math.floor((s % 86400) / 3600) + 'h';
};

window.toast = function toast(msg, kind){
  const host = document.getElementById('toast');
  if(!host) return;
  const text = String(msg == null ? '' : msg);
  const el = document.createElement('div');
  el.className = 'toast ' + (kind || 'info');
  el.textContent = String(msg == null ? '' : msg);
  host.appendChild(el);
  let timer = setTimeout(function(){ el.remove(); }, 4000);
  if(typeof el.addEventListener === 'function'){
    el.addEventListener('mouseenter', function(){ clearTimeout(timer); });
    el.addEventListener('mouseleave', function(){ timer = setTimeout(function(){ el.remove(); }, 4000); });
  }
};

window.confirmDialog = function confirmDialog(message, confirmLabel){
  return new Promise(function(resolve){
    const previouslyFocused = document.activeElement;
    let overlay = document.getElementById('confirm-overlay');
    if(overlay){ if(overlay._done) overlay._done(false); overlay.remove(); }
    overlay = document.createElement('div');
    overlay.id = 'confirm-overlay';
    overlay.className = 'confirm-overlay';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-label', 'Confirm');
    const box = document.createElement('div');
    box.className = 'confirm-box card';
    const textEl = document.createElement('p');
    textEl.className = 'confirm-text';
    textEl.textContent = String(message == null ? '' : message);
    const row = document.createElement('div');
    row.className = 'confirm-row';
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'btn btn-ghost';
    cancel.textContent = 'Cancel';
    const ok = document.createElement('button');
    ok.type = 'button';
    ok.className = 'btn btn-primary';
    ok.textContent = confirmLabel || 'Confirm';
    function done(value){ overlay._done = null; overlay.remove(); if(previouslyFocused && previouslyFocused.focus) previouslyFocused.focus({preventScroll: true}); resolve(value); }
    overlay._done = done;
    cancel.addEventListener('click', function(){ done(false); });
    ok.addEventListener('click', function(){ done(true); });
    overlay.addEventListener('click', function(event){ if(event.target === overlay) done(false); });
    overlay.setAttribute('tabindex', '-1');
    overlay.addEventListener('keydown', function(event){
      if(event.key === 'Escape') done(false);
      if(event.key === 'Tab'){ event.preventDefault(); (document.activeElement === ok ? cancel : ok).focus(); }
    });
    row.append(cancel, ok);
    box.append(textEl, row);
    overlay.appendChild(box);
    document.body.appendChild(overlay);
    cancel.focus();
  });
};

window.api = async function api(path, opts){
  const res = await fetch(path, opts || {});
  if(!res.ok){
    let detail = '';
    try {
      const data = await res.json();
      detail = (data && data.error) ? String(data.error) : '';
    } catch(e) { detail = ''; }
    const err = new Error(detail || 'Request failed. Please try again.');
    err.status = res.status;
    throw err;
  }
  if(res.status === 204) return null;
  const text = await res.text();
  return text ? JSON.parse(text) : null;
};

window.pollEvery = function pollEvery(fn, ms){
  const delay = (ms == null || !Number.isFinite(Number(ms)) || Number(ms) <= 0) ? 5000 : Number(ms)
  return setInterval(fn, delay)
};

/* Footer metrics.  One shared poll feeds the footer and the header chip. */
(function(){
  const cycle = document.getElementById('foot-cycle');
  if(!cycle) return;
  const uptime = document.getElementById('foot-uptime');
  const age = document.getElementById('foot-age');
  const dot = document.getElementById('conn-dot');
  const label = document.getElementById('conn-label');

  function span(secs){
    const s = Math.max(0, Math.floor(Number(secs) || 0));
    if(s < 60) return s + 's';
    if(s < 3600) return Math.floor(s / 60) + 'm';
    if(s < 86400) return Math.floor(s / 3600) + 'h ' + Math.floor((s % 3600) / 60) + 'm';
    return Math.floor(s / 86400) + 'd ' + Math.floor((s % 86400) / 3600) + 'h';
  }

  function apply(d){
    if(!d) return;
    cycle.textContent = Number(d.cycle || 0).toLocaleString('en-US');
    const started = Number(d.started_at || 0);
    uptime.textContent = started ? span(Date.now() / 1000 - started) : '\u2014';
    if(d._timestamp){
      const text = span(Date.now() / 1000 - d._timestamp);
      age.textContent = text;
    }
    if(dot) dot.className = 'dot';
    if(label && (label.textContent === 'online' || label.textContent === 'error')){
      label.textContent = 'live';
    }
    var pendingCaptcha = !!(d.captcha_detected || d.topgg_captcha_pending);
    document.querySelectorAll('[data-captcha-nav]').forEach(function(a){ a.style.display = pendingCaptcha ? '' : 'none'; });
  }

  async function tick(){
    if(document.visibilityState === 'hidden') return;
    try{
      const res = await fetch('/api/status', {cache: 'no-store'});
      if(!res.ok) throw new Error('HTTP ' + res.status);
      apply(await res.json());
    }catch(err){
      if(dot) dot.className = 'dot err';
      if(label && label.textContent !== 'error') label.textContent = 'error';
    }
  }

  tick();
  setInterval(tick, 15000);
})();

/* Keep the active tab visible in the scrolling mobile nav. Scroll the
   smallest amount that shows it. Update edge fades from scroll position. */
(function(){
  const nav = document.getElementById('nav');
  if(!nav) return;
  function fade(){
    const max = nav.scrollWidth - nav.clientWidth;
    if(max <= 4){ nav.dataset.fade = 'none'; return; }
    const left = nav.scrollLeft > 4;
    const right = nav.scrollLeft < max - 4;
    nav.dataset.fade = left && right ? 'both' : (left ? 'left' : 'right');
  }
  function visibleTab(el){
    if(!el) return null;
    const r = el.getBoundingClientRect();
    return (r.width > 0 && r.height > 0) ? el : null;
  }
  const activeTab = visibleTab(nav.querySelector('a[aria-current="page"]')) || visibleTab(nav.querySelector('.group-active'));
  const oldSpacer = nav.querySelector('.nav-end-spacer');
  if(oldSpacer) oldSpacer.remove();
  if(activeTab){
    const spacer = document.createElement('span');
    spacer.className = 'nav-end-spacer';
    spacer.setAttribute('aria-hidden', 'true');
    spacer.style.flex = '0 0 auto';
    spacer.style.width = Math.max(0, nav.clientWidth - activeTab.offsetWidth - 12) + 'px';
    nav.appendChild(spacer);
  }
  if(activeTab){
    const nr = activeTab.getBoundingClientRect();
    const vr = nav.getBoundingClientRect();
    nav.scrollLeft += (nr.left - vr.left) - 12;
  }
  fade();
  nav.addEventListener('scroll', fade, {passive: true});
  window.addEventListener('resize', fade);
})();

/* Top-bar menus: open on click, close on outside click, Escape or a link. */
(function(){
  const groups = Array.prototype.slice.call(document.querySelectorAll('#nav .nav-group'));
  function closeAll(except){
    groups.forEach(function(group){
      if(group === except) return;
      group.classList.remove('open');
      const trigger = group.querySelector('.nav-trigger');
      if(trigger) trigger.setAttribute('aria-expanded', 'false');
    });
  }
  groups.forEach(function(group){
    const trigger = group.querySelector('.nav-trigger');
    if(!trigger) return;
    trigger.addEventListener('click', function(event){
      event.stopPropagation();
      const open = group.classList.toggle('open');
      trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
      closeAll(group);
    });
  });
  document.addEventListener('click', function(){ closeAll(null); });
  document.addEventListener('keydown', function(event){
    if(event.key === 'Escape') closeAll(null);
  });
  document.querySelectorAll('#nav .nav-menu a').forEach(function(link){
    link.addEventListener('click', function(){ closeAll(null); });
  });
})();

/* ── SVG charts: line, bars, donut.  No library, no network. ───────── */
window.chart = (function(){
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  function el(name, attrs){
    const node = document.createElementNS(NS, name);
    if(attrs) Object.keys(attrs).forEach(k => node.setAttribute(k, attrs[k]));
    return node;
  }
  function css(name, fallback){
    try{
      const value = getComputedStyle(document.documentElement).getPropertyValue(name);
      return (value || '').trim() || fallback;
    }catch(e){ return fallback; }
  }
  function fmtShort(n, digits){
    const v = Number(n) || 0;
    const abs = Math.abs(v);
    const fixed = function(unit, auto){
      return (v / unit).toFixed(digits == null ? auto : digits);
    };
    if(abs >= 1e9) return fixed(1e9, abs >= 1e10 ? 0 : 1) + 'B';
    if(abs >= 1e6) return fixed(1e6, abs >= 1e7 ? 0 : 1) + 'M';
    if(abs >= 1e4) return fixed(1e3, 0) + 'k';
    if(abs >= 1e3) return fixed(1e3, 1) + 'k';
    return String(Math.round(v));
  }
  function size(host, height){
    const width = Math.max(220, host.clientWidth || 600);
    return {width, height: height || 220};
  }
  function frame(host, height){
    const dim = size(host, height);
    host.textContent = '';
    const svg = el('svg', {
      viewBox: '0 0 ' + dim.width + ' ' + dim.height,
      width: '100%', height: String(dim.height),
      preserveAspectRatio: 'none', role: 'img'
    });
    svg.style.display = 'block';
    svg.style.overflow = 'visible';
    host.appendChild(svg);
    return {svg, width: dim.width, height: dim.height};
  }
  function smoothPath(points){
    if(!points.length) return '';
    if(points.length < 3) return points.map((p,i) => (i ? 'L ' : 'M ') + p[0] + ',' + p[1]).join(' ');
    let d = 'M ' + points[0][0] + ',' + points[0][1];
    for(let i = 0; i < points.length - 1; i++){
      const p0 = points[i - 1] || points[i];
      const p1 = points[i];
      const p2 = points[i + 1];
      const p3 = points[i + 2] || p2;
      const c1x = p1[0] + (p2[0] - p0[0]) / 6;
      const c1y = p1[1] + (p2[1] - p0[1]) / 6;
      const c2x = p2[0] - (p3[0] - p1[0]) / 6;
      const c2y = p2[1] - (p3[1] - p1[1]) / 6;
      d += ' C ' + c1x + ',' + c1y + ' ' + c2x + ',' + c2y + ' ' + p2[0] + ',' + p2[1];
    }
    return d;
  }
  function axes(svg, box, opts){
    const cells = opts.yTicks || 3;
    const color = css('--hairline', '#2A2A2A');
    const ink = css('--ink-muted', '#9A9A9A');
    for(let i = 0; i <= cells; i++){
      const y = box.top + (box.height / cells) * i;
      const line = el('line', {x1: box.left, x2: box.left + box.width, y1: y, y2: y,
        stroke: color, 'stroke-width': 1, 'stroke-dasharray': i === cells ? '0' : '3 4'});
      svg.appendChild(line);
    }
    if(opts.yLabels){
      opts.yLabels.forEach(item => {
        const text = el('text', {x: box.left - 8, y: item.y + 3, 'text-anchor': 'end',
          fill: ink, 'font-size': '10', 'font-family': 'var(--mono)'});
        text.textContent = item.label;
        svg.appendChild(text);
      });
    }
    (opts.xLabels || []).forEach(item => {
      const text = el('text', {x: item.x, y: box.top + box.height + 16,
        'text-anchor': item.anchor || 'middle', fill: ink,
        'font-size': '10', 'font-family': 'var(--mono)'});
      text.textContent = item.label;
      svg.appendChild(text);
    });
  }
  function line(host, series, opts){
    if(!host) return;
    opts = opts || {};
    const values = (series || []).map(p => Number(p && (p.value != null ? p.value : p.balance)) || 0);
    if(values.length < 2){
      host.innerHTML = '<div class="chart-empty">' + (opts.empty || 'No data yet') + '</div>';
      return;
    }
    const {svg, width, height} = frame(host, opts.height || 220);
    const box = {left: 44, top: 14, width: width - 58, height: height - 38};
    let min = Math.min.apply(null, values);
    let max = Math.max.apply(null, values);
    if(min === max){
      // A flat series would sit on the floor while the axis labels span
      // down to zero.  Pad the domain so the line reads as level.
      const pad = Math.abs(max) * 0.1 || 1;
      min -= pad;
      max += pad;
    }
    const span = (max - min) || 1;
    const xy = values.map((v, i) => [
      box.left + (box.width * i) / (values.length - 1),
      box.top + box.height - ((v - min) / span) * box.height
    ]);
    const yTicks = opts.yTicks || 3;
    const yLabels = [];
    for(let i = 0; i <= yTicks; i++){
      yLabels.push({y: box.top + (box.height / yTicks) * i,
        label: (opts.yFormat || fmtShort)(max - (span / yTicks) * i)});
    }
    const xLabels = [];
    const step = Math.max(1, Math.round(values.length / (opts.xTicks || 4)));
    for(let i = 0; i < values.length; i += step){
      const point = series[i];
      xLabels.push({x: xy[i][0], label: (opts.xFormat || function(p){ return p && p.t ? String(p.t).slice(11, 16) : ''; })(point)});
    }
    if((values.length - 1) % step !== 0){
      const last = series[values.length - 1];
      const lastX = xy[xy.length - 1][0];
      const prevX = xLabels.length ? xLabels[xLabels.length - 1].x : 0;
      if(lastX - prevX > 64){
        xLabels.push({x: lastX, anchor: 'end',
          label: (opts.xFormat || function(p){ return p && p.t ? String(p.t).slice(11, 16) : ''; })(last)});
      }
    }
    axes(svg, box, {yTicks, yLabels, xLabels});
    const color = opts.color || css('--accent', '#366FFB');
    const id = 'cg-' + Math.random().toString(36).slice(2, 9);
    const path = smoothPath(xy);
    if(opts.fill !== false){
      const grad = el('linearGradient', {id, x1: '0', y1: '0', x2: '0', y2: '1'});
      grad.appendChild(el('stop', {offset: '0%', 'stop-color': color, 'stop-opacity': '0.22'}));
      grad.appendChild(el('stop', {offset: '100%', 'stop-color': color, 'stop-opacity': '0'}));
      const defs = el('defs'); defs.appendChild(grad); svg.appendChild(defs);
      svg.appendChild(el('path', {
        d: path + ' L ' + xy[xy.length - 1][0] + ',' + (box.top + box.height)
          + ' L ' + xy[0][0] + ',' + (box.top + box.height) + ' Z',
        fill: 'url(#' + id + ')', stroke: 'none'
      }));
    }
    svg.appendChild(el('path', {d: path, fill: 'none', stroke: color,
      'stroke-width': opts.width || 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round'}));
    const last = xy[xy.length - 1];
    svg.appendChild(el('circle', {cx: last[0], cy: last[1], r: 3, fill: color}));
    if(opts.dots){
      xy.forEach((p, i) => {
        const dot = el('circle', {cx: p[0], cy: p[1], r: 8, fill: 'transparent'});
        dot.style.cursor = 'crosshair';
        const title = el('title');
        title.textContent = (series[i] && series[i].t ? series[i].t + ' · ' : '') + fmtShort(values[i]);
        dot.appendChild(title);
        svg.appendChild(dot);
      });
    }
  }
  function bars(host, series, opts){
    if(!host) return;
    opts = opts || {};
    const rows = series || [];
    if(!rows.length){
      host.innerHTML = '<div class="chart-empty">' + (opts.empty || 'No data yet') + '</div>';
      return;
    }
    const {svg, width, height} = frame(host, opts.height || 190);
    const box = {left: 44, top: 12, width: width - 58, height: height - 36};
    const values = rows.map(r => Number(r.value) || 0);
    const values2 = rows.map(r => Number(r.value2) || 0);
    const max = Math.max.apply(null, values.map((v, i) => v + values2[i])) || 1;
    const slot = box.width / rows.length;
    const barWidth = Math.max(2, Math.min(opts.maxBar || 26, slot * 0.58));
    const yTicks = opts.yTicks || 3;
    const yLabels = [];
    for(let i = 0; i <= yTicks; i++){
      yLabels.push({y: box.top + (box.height / yTicks) * i, label: fmtShort(max - (max / yTicks) * i)});
    }
    const xLabels = [];
    const wanted = Math.min(rows.length, opts.xTicks || 6);
    const stride = Math.max(1, Math.ceil((rows.length - 1) / Math.max(1, wanted - 1)));
    for(let i = 0; i < rows.length; i += stride){
      xLabels.push({x: box.left + slot * i + slot / 2, label: rows[i].label || ''});
    }
    if(rows.length > 1 && (rows.length - 1) % stride !== 0){
      xLabels.push({
        x: box.left + slot * (rows.length - 1) + slot / 2,
        label: rows[rows.length - 1].label || '',
        anchor: 'end'
      });
    }
    axes(svg, box, {yTicks, yLabels, xLabels});
    const color = opts.color || css('--accent', '#366FFB');
    const color2 = opts.color2 || css('--red', '#FF6467');
    rows.forEach((row, i) => {
      const v = values[i], v2 = values2[i];
      const x = box.left + slot * i + (slot - barWidth) / 2;
      const h1 = (v / max) * box.height;
      const h2 = (v2 / max) * box.height;
      const bar = el('rect', {x, y: box.top + box.height - h1, width: barWidth,
        height: Math.max(0, h1), rx: 3, fill: color, opacity: opts.opacity || 0.9});
      const title = el('title');
      title.textContent = (row.label || '') + ' · ' + fmtShort(v) + (v2 ? ' (+' + fmtShort(v2) + ')' : '');
      bar.appendChild(title);
      svg.appendChild(bar);
      if(v2 > 0){
        svg.appendChild(el('rect', {x, y: box.top + box.height - h1 - h2, width: barWidth,
          height: Math.max(0, h2), rx: 3, fill: color2, opacity: 0.85}));
      }
    });
  }
  function donut(host, slices, opts){
    if(!host) return;
    opts = opts || {};
    const items = (slices || []).filter(s => Number(s.value) > 0);
    if(!items.length){
      host.innerHTML = '<div class="chart-empty">' + (opts.empty || 'No data yet') + '</div>';
      return;
    }
    const total = items.reduce((sum, s) => sum + Number(s.value), 0);
    const dim = Math.min(opts.size || 150, Math.max(120, host.clientWidth || 150));
    const svg = el('svg', {viewBox: '0 0 ' + dim + ' ' + dim, width: String(dim), height: String(dim)});
    const r = dim / 2 - 6;
    const cx = dim / 2, cy = dim / 2;
    let angle = -Math.PI / 2;
    const colors = [css('--accent', '#366FFB'), css('--green', '#4ADE80'),
      css('--amber', '#FFB900'), css('--pink', '#FF7AB6'), css('--cyan', '#38BDF8'),
      css('--violet', '#A78BFA'), css('--red', '#FF6467')];
    items.forEach((slice, i) => {
      const share = Number(slice.value) / total;
      const end = angle + share * Math.PI * 2;
      const large = share > 0.5 ? 1 : 0;
      const x1 = cx + r * Math.cos(angle), y1 = cy + r * Math.sin(angle);
      const x2 = cx + r * Math.cos(end), y2 = cy + r * Math.sin(end);
      const path = el('path', {
        d: 'M ' + cx + ' ' + cy + ' L ' + x1 + ' ' + y1
          + ' A ' + r + ' ' + r + ' 0 ' + large + ' 1 ' + x2 + ' ' + y2 + ' Z',
        fill: slice.color || colors[i % colors.length], opacity: 0.92
      });
      const title = el('title');
      title.textContent = slice.label + ' · ' + fmtShort(slice.value) + ' (' + Math.round(share * 100) + '%)';
      path.appendChild(title);
      svg.appendChild(path);
      angle = end;
    });
    svg.appendChild(el('circle', {cx, cy, r: r * 0.62, fill: css('--surface', '#111111')}));
    const value = el('text', {x: cx, y: cy - 5, 'text-anchor': 'middle',
      fill: css('--ink', '#F5F5F5'), 'font-size': '16', 'font-weight': '650'});
    value.textContent = opts.center || fmtShort(total);
    svg.appendChild(value);
    const label = el('text', {x: cx, y: cy + 15, 'text-anchor': 'middle',
      fill: css('--ink-muted', '#9A9A9A'), 'font-size': '9',
      'letter-spacing': '0.08em', 'font-family': 'var(--mono)'});
    label.textContent = opts.centerLabel || 'total';
    svg.appendChild(label);
    host.textContent = '';
    host.appendChild(svg);
  }
  return {line, bars, donut, fmtShort};
})();

})();
"""

_HEADER = """<header id="header" class="glass">
  <a class="brand" href="/" aria-label="Overview">
    <span class="brand-mark" id="pulse-heart" aria-hidden="true"><img src="/brand.png" alt=""></span>
    <span class="brand-name">NoctOwo</span>
  </a>
  <nav id="nav">{nav}</nav>
  {logout}
</header>"""

LOGOUT_HTML = (
    '<form method="post" action="/logout">'
    '<button class="btn" type="submit">Log out</button></form>'
)

_DOC_HEAD = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="icon" href="/favicon.ico" type="image/png">
<script>try{{var t=localStorage.getItem('owo-theme');if(t&&t!=='t3stock'&&['current','t3plum','electric','ocean','ember'].indexOf(t)>-1)document.documentElement.dataset.theme=t;}}catch(e){{}}</script>
<script src="/assets/lucide.min.js"></script>
<style>
"""

_DOC_TAIL = """</style>
</head>
<body>

"""


def page_doc(title, nav, body, script="", extra_css="", chrome=True, show_logout=None):
    """Return a full HTML document for one page.

    ``nav`` is the inner HTML of the nav element, normally the output of
    ``webui.nav_html``.  ``script`` is inline JS placed before ``</body>``.
    ``chrome`` adds the header and the footer.  The first-run setup server
    turns it off, because those links point at pages it does not serve.
    ``show_logout`` adds the logout form to the header.  ``None`` follows
    the password gate.  The login page passes ``False``.
    ``__REFRESH_MS__`` is replaced with the configured polling interval.
    """
    from webui import base_css

    if chrome and show_logout is None:
        try:
            from webui import auth as _auth

            show_logout = _auth.gate_enabled()
        except Exception:
            show_logout = False
    logout_html = LOGOUT_HTML if (chrome and show_logout) else ""

    _title_text = str(title)
    if not _title_text.startswith("NoctOwo"):
        _title_text = f"NoctOwo \u00b7 {_title_text}"
    parts = [
        _DOC_HEAD.format(title=html.escape(_title_text)),
        SHELL_CSS,
        base_css() or "",
        extra_css or "",
        _DOC_TAIL,
    ]
    if chrome:
        parts.extend([
            _HEADER.format(nav=nav or "", logout=logout_html),
            "\n\n<main id=\"page\">\n",
            body or "",
            "\n</main>\n\n", FOOTER_HTML,
            "\n\n<div id=\"toast\" role=\"status\" aria-live=\"polite\"></div>\n",
        ])
    else:
        parts.extend([
            "\n<main id=\"page\" class=\"bare\">\n",
            body or "",
            "\n</main>\n\n<div id=\"toast\" role=\"status\" aria-live=\"polite\"></div>\n",
        ])
    parts.extend([
        "<script>",
        HELPERS_JS,
        "</script>\n",
    ])
    if script:
        parts.extend(["<script>\n", script, "\n</script>\n"])
    parts.append("<script>if(window.refreshIcons){window.refreshIcons();}</script>\n")
    parts.append("</body>\n</html>")

    try:
        refresh_ms = max(1, int(config.get("dashboard.refresh_secs", 5))) * 1000
    except (TypeError, ValueError):
        refresh_ms = 5000
    return "".join(parts).replace("__REFRESH_MS__", str(refresh_ms))
