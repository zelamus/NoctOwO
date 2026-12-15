/* demo/app.js — interactive static demo of every NoctOwo dashboard page.
   All data comes from data.js. Buttons show a toast. Nothing is sent. */
(function () {
  'use strict';
  var A = window.DEMO.accounts;
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };

  function esc(s) { var d = document.createElement('div'); d.textContent = String(s == null ? '' : s); return d.innerHTML; }
  function num(n) { return Number(n || 0).toLocaleString('en-US'); }
  function compact(n) {
    n = Number(n || 0);
    if (Math.abs(n) >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, '') + 'M';
    if (Math.abs(n) >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, '') + 'k';
    return String(n);
  }
  function ago(ts) {
    var s = Math.max(0, Math.floor((Date.now() - ts) / 1000));
    if (s < 60) return s + 's ago';
    if (s < 3600) return Math.floor(s / 60) + 'm ago';
    if (s < 86400) return Math.floor(s / 3600) + 'h ago';
    return Math.floor(s / 86400) + 'd ago';
  }
  function clock(ts) { var d = new Date(ts); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); }
  function refreshIcons() { if (window.lucide && window.lucide.createIcons) window.lucide.createIcons(); }
  function toast(msg, kind) {
    var host = $('#toast'); if (!host) return;
    var el = document.createElement('div'); el.className = 'toast ' + (kind || 'info');
    el.textContent = msg; host.appendChild(el);
    setTimeout(function () { el.remove(); }, 4200);
  }
  function demoToast(what) { toast('Demo only: ' + what + ' was not sent.', 'warn'); }
  function byName(name) { for (var i = 0; i < A.length; i++) if (A[i].name === name) return A[i]; return A[0]; }
  function online() { return A.filter(function (a) { return a.online; }); }
  function totalCash() { return A.reduce(function (s, a) { return s + a.cash; }, 0); }
  function totalCycles() { return A.reduce(function (s, a) { return s + a.cycles; }, 0); }
  function stateBadge(a) {
    if (a.captcha.detected) return '<span class="badge err">captcha</span>';
    if (!a.online) return '<span class="badge">offline</span>';
    if (!a.scheduleActive) return '<span class="badge warn">scheduled off</span>';
    return '<span class="badge ok">running</span>';
  }
  function spark(hist, color) {
    var w = 560, h = 64, pad = 4;
    var vals = hist.map(function (p) { return p.balance; });
    var min = Math.min.apply(null, vals), max = Math.max.apply(null, vals), range = (max - min) || 1;
    var pts = hist.map(function (p, i) {
      return (pad + i * (w - 2 * pad) / (hist.length - 1)).toFixed(1) + ',' + (h - pad - (p.balance - min) / range * (h - 2 * pad)).toFixed(1);
    }).join(' ');
    return '<svg class="spark" viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none" aria-hidden="true">' +
      '<polyline points="' + pts + '" fill="none" stroke="' + color + '" stroke-width="2"/></svg>';
  }
  function donut(parts, centerTop, centerSub) {
    var total = parts.reduce(function (s, p) { return s + p.v; }, 0) || 1;
    var r = 52, c = 2 * Math.PI * r, off = 0, segs = '';
    parts.forEach(function (p) {
      var len = p.v / total * c;
      segs += '<circle cx="70" cy="70" r="' + r + '" fill="none" stroke="' + p.color + '" stroke-width="16" stroke-dasharray="' + len + ' ' + (c - len) + '" stroke-dashoffset="' + (-off) + '" transform="rotate(-90 70 70)"/>';
      off += len;
    });
    return '<svg width="140" height="140" viewBox="0 0 140 140" aria-hidden="true">' + segs +
      '<text x="70" y="68" text-anchor="middle" fill="#F5F5F5" font-size="17" font-weight="700">' + esc(centerTop) + '</text>' +
      '<text x="70" y="86" text-anchor="middle" fill="#9A9A9A" font-size="10">' + esc(centerSub) + '</text></svg>';
  }
  function legend(parts) {
    return '<div class="legend">' + parts.map(function (p) {
      return '<span><span class="sw" style="background:' + p.color + '"></span>' + esc(p.label) + ' · <b>' + num(p.v) + '</b></span>';
    }).join('') + '</div>';
  }
  function kv(k, v) { return '<div class="kv"><span class="k">' + esc(k) + '</span><span class="val">' + v + '</span></div>'; }
  function kitty(a, cls) { return '<img class="avatar ' + (cls || '') + '" src="' + a.kitty + '" alt="Kitty profile picture for ' + esc(a.discord_name) + '">'; }
  function head(title, icon, sub, right) {
    return '<div class="page-head"><div><h1 class="page-title"><i data-lucide="' + icon + '"></i>' + esc(title) + '</h1>' +
      (sub ? '<p class="page-sub">' + sub + '</p>' : '') + '</div><div>' + (right || '') + '</div></div>';
  }
  function stat(label, value, sub) {
    return '<div class="card stat"><div class="kpi-label">' + esc(label) + '</div><div class="v">' + value + '</div><div class="s">' + esc(sub || '') + '</div></div>';
  }

  var S = {
    sel: 'all', evFilter: 'all', analytics: 'all', analyticsHours: '24',
    schedAcct: 'zelamus', schedUndo: [], captchaPending: true, captchaTried: 0,
    captchaPeriod: '7d', welcomeStep: 1, welcomeTimer: null,
    gambling: { bets: 42, wins: 19, losses: 21, pushes: 2, net: 3400, dayNet: 3400, sessionNet: 3400, best: 4, worst: -3, streak: 1, nextBet: 100, stop: 'clear' },
    giveawayChecked: false, cfgSection: 'General', cfgDirty: false,
    logsAuto: true, lastTick: Date.now()
  };

  /* ---------- schedule hours (generated, deterministic) ---------- */
  var SCHED = {};
  A.forEach(function (a, ai) {
    var days = [], hours = [];
    for (var d = 0; d < 7; d++) {
      var weekend = d >= 5;
      var on = a.weekEnabled && (ai === 3 ? d < 5 : true);
      var from = weekend ? 10 : 8, to = weekend ? 22 : (ai === 4 ? 20 : 23);
      if (ai === 2) { to = 18; }
      days.push(on);
      var row = [];
      for (var h = 0; h < 24; h++) row.push(on && h >= from && h < to);
      hours.push(row);
    }
    if (ai === 3) { days = [true, true, true, true, true, false, false]; }
    SCHED[a.name] = { days: days, hours: hours, enabled: a.weekEnabled };
  });
  function hoursCount(name) {
    var n = 0; SCHED[name].hours.forEach(function (r) { r.forEach(function (v) { if (v) n++; }); }); return n;
  }

  /* ---------- nav ---------- */
  var NAV = [
    { href: '#/', label: 'Overview', icon: 'layout-dashboard', test: '/' },
    { href: '#/p/analytics', label: 'Analytics', icon: 'chart-line', test: '/p/analytics' },
    { href: '#/p/accounts', label: 'Accounts', icon: 'users', test: '/p/accounts' },
    { href: '#/p/captcha', label: 'Captcha', icon: 'shield-alert', test: '/p/captcha' },
    {
      group: 'Automation', icon: 'bot', links: [
        { href: '#/p/giveaway', label: 'Giveaway', icon: 'gift', desc: 'Auto-join and join history' },
        { href: '#/p/schedule', label: 'Schedule', icon: 'calendar-clock', desc: 'Active hours each week' }
      ]
    },
    {
      group: 'Economy', icon: 'coins', links: [
        { href: '#/p/gambling', label: 'Gambling', icon: 'dices', desc: 'Coinflip, slots, blackjack and limits' }
      ]
    },
    {
      group: 'System', icon: 'server', links: [
        { href: '#/p/watchdog', label: 'Watchdog', icon: 'heart-pulse', desc: 'Stall detection and restarts' },
        { href: '#/p/logs', label: 'Logs', icon: 'file-text', desc: 'Event log and filters' },
        { href: '#/p/maintenance', label: 'Maintenance', icon: 'refresh-ccw', desc: 'Version, backup and restart' }
      ]
    },
    { href: '#/config', label: 'Settings', icon: 'settings', test: '/config' }
  ];
  function buildNav(route) {
    var html = '';
    NAV.forEach(function (n) {
      if (n.group) {
        var active = n.links.some(function (l) { return route === l.href.slice(1); });
        html += '<div class="nav-group"><button type="button" class="nav-trigger' + (active ? ' active' : '') + '" aria-haspopup="true">' +
          '<i data-lucide="' + n.icon + '"></i>' + n.group + '<i data-lucide="chevron-down"></i></button><div class="nav-menu">' +
          n.links.map(function (l) {
            return '<a href="' + l.href + '"' + (route === l.href.slice(1) ? ' class="active"' : '') + '><i data-lucide="' + l.icon + '"></i>' + l.label + '<small>' + esc(l.desc) + '</small></a>';
          }).join('') + '</div></div>';
      } else {
        html += '<a href="' + n.href + '"' + (route === n.test ? ' class="active"' : '') + '><i data-lucide="' + n.icon + '"></i>' + n.label + '</a>';
      }
    });
    $('#nav').innerHTML = html;
  }

  /* ---------- Overview ---------- */
  function railHTML() {
    var hunting = A.filter(function (a) { return a.hunting; }).length;
    var rows = '<button type="button" class="acct-row' + (S.sel === 'all' ? ' active' : '') + '" data-sel="all">' +
      '<img class="avatar" src="assets/brand.png" alt=""><span style="flex:1;min-width:0"><span class="acct-name">All accounts</span><br>' +
      '<span class="acct-sub">' + online().length + ' / ' + A.length + ' online · ' + compact(totalCash()) + ' cash · ' + hunting + ' hunting</span></span></button>';
    A.forEach(function (a) {
      rows += '<button type="button" class="acct-row' + (S.sel === a.name ? ' active' : '') + '" data-sel="' + a.name + '">' + kitty(a) +
        '<span style="flex:1;min-width:0"><span class="acct-name">' + esc(a.discord_name) + (a.is_self ? ' <span class="acct-sub">· this</span>' : '') + '</span><br>' +
        '<span class="acct-sub">' + esc(a.name) + ' · ' + (a.online ? compact(a.cash) + ' · ' + a.cycleShare + '% cash' : a.state) + '</span></span>' +
        '<span class="dot ' + (!a.online ? 'off' : a.captcha.detected ? 'err' : '') + '"></span></button>';
    });
    return '<aside class="card"><div class="card-label"><i data-lucide="users"></i>Accounts</div><div class="card-sub">Pick an account, or view the whole fleet.</div>' +
      rows + '<p class="hint mt">Cash values are live balances in the real bot. In this demo the numbers tick up every 5 seconds. Cycle share counts cycles since each process started.</p></aside>';
  }

  function overviewAll() {
    var tc = totalCash() || 1;
    var cashBars = A.map(function (a) {
      var pct = Math.round(a.cash / tc * 100);
      return '<div class="bar-row"><span>' + esc(a.discord_name) + '</span><div class="bar-track"><div class="bar-fill" style="width:' + pct + '%;background:' + a.color + '"></div></div><span>' + pct + '% · ' + compact(a.cash) + '</span></div>';
    }).join('');
    var sorted = A.slice().sort(function (x, y) { return y.cash - x.cash; });
    function leader(label, a, val) {
      return '<div class="card stat"><div class="kpi-label">' + label + '</div><div style="display:flex;gap:9px;align-items:center;margin-top:7px">' + kitty(a, 'sm') +
        '<span><b>' + esc(a.discord_name) + '</b><br><span class="muted small">' + val + '</span></span></div></div>';
    }
    var richest = sorted[0];
    var busiest = A.slice().sort(function (x, y) { return y.cycles - x.cycles; })[0];
    var fastest = A.slice().sort(function (x, y) { return y.cashPerHour - x.cashPerHour; })[0];
    var stocked = A.slice().sort(function (x, y) { return (y.lootboxes + y.crates) - (x.lootboxes + x.crates); })[0];
    var rows = A.map(function (a) {
      var onCount = a.requiredGems.filter(function (g) { return a.activeGems.indexOf(g) >= 0; }).length;
      var missing = a.requiredGems.filter(function (g) { return a.activeGems.indexOf(g) < 0; });
      var gems = '<span class="muted small">gem ' + a.requiredGems.join(', ') + ' · ' + onCount + '/' + a.requiredGems.length + ' on</span>' +
        (missing.length ? ' <span class="badge err">missing gem ' + missing.join(', ') + '</span>' : '') + (a.starActive ? ' <span class="badge accent">star</span>' : '');
      return '<tr><td><div style="display:flex;gap:8px;align-items:center">' + kitty(a, 'sm') + '<span><strong>' + esc(a.discord_name) + '</strong><br><span class="acct-sub">' + esc(a.name) + '</span></span></div></td>' +
        '<td>' + stateBadge(a) + '</td><td>' + num(a.cash) + '</td><td>' + num(a.cycles) + '</td><td>' + num(a.cashPerHour) + '</td>' +
        '<td>' + a.lootboxes + '</td><td>' + a.crates + '</td><td>' + a.questsDone + ' done</td><td>' + gems + (a.starActive ? ' <span class="badge accent">star</span>' : '') + '</td><td>' + a.estHunts + '</td></tr>';
    }).join('');
    var merged = {};
    online().forEach(function (a) { a.inventory.forEach(function (it) { merged[it.name] = merged[it.name] || { label: it.label, icon: it.icon, qty: 0 }; merged[it.name].qty += it.qty; }); });
    var inv = Object.keys(merged).map(function (k) {
      var m = merged[k];
      return '<div class="inv-cell"><i data-lucide="' + m.icon + '"></i><div class="n">' + num(m.qty) + '</div><div class="t">' + esc(m.label) + '</div></div>';
    }).join('');
    var attention = A.filter(function (a) { return !a.online || a.captcha.detected || a.activeGems.length < a.requiredGems.length; }).map(function (a) {
      var why = !a.online ? 'offline (exit code 0)' : a.captcha.detected ? 'captcha hold — bot paused' : 'missing required gem ' + a.requiredGems.filter(function (g) { return a.activeGems.indexOf(g) < 0; }).join(', ');
      return '<div class="kv"><span><b>' + esc(a.discord_name) + '</b> <span class="muted small">' + esc(why) + '</span></span><a href="#/p/captcha">open</a></div>';
    }).join('');
    return head('Overview', 'layout-dashboard', 'Live state for the selected account. Demo data ticks every 5 seconds.', '<span class="pill ok"><span class="dot"></span>demo online</span><span class="as-of" id="ov-updated"> updated just now</span>') +
      '<div class="layout">' + railHTML() + '<div>' +
      '<div class="kpis">' +
      '<div class="card"><div class="kpi-label"><i data-lucide="coins"></i>cash</div><div class="kpi-val">' + num(totalCash()) + '</div><div class="kpi-sub">cowoncy on hand, all accounts</div></div>' +
      '<div class="card"><div class="kpi-label"><i data-lucide="repeat"></i>cycles</div><div class="kpi-val">' + num(totalCycles()) + '</div><div class="kpi-sub">automation loops run</div></div>' +
      '<div class="card"><div class="kpi-label"><i data-lucide="timer"></i>uptime</div><div class="kpi-val">1d 2h</div><div class="kpi-sub">oldest running account</div></div>' +
      '<div class="card"><div class="kpi-label"><i data-lucide="activity"></i>last update</div><div class="kpi-val" style="font-size:1.1rem">just now</div><div class="kpi-sub">snapshot age 0s (demo)</div></div>' +
      '</div>' +
      '<div class="card mb"><div class="card-label"><i data-lucide="chart-pie"></i>share of the fleet</div><div class="card-sub">Each slice is one account, in the rail avatar colour.</div>' +
      '<div class="card-label mt">cash share</div>' + cashBars + '</div>' +
      '<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(190px,1fr))" class="mb">' +
      leader('richest', richest, compact(richest.cash) + ' cowoncy') + leader('busiest', busiest, num(busiest.cycles) + ' cycles') +
      leader('fastest cash', fastest, compact(fastest.cashPerHour) + ' / h') + leader('most stocked', stocked, (stocked.lootboxes + stocked.crates) + ' boxes + crates') + '</div>' +
      '<div class="card mb mt"><div class="card-label"><i data-lucide="table"></i>accounts</div><div class="sched-wrap"><table><thead><tr><th>Account</th><th>State</th><th>Cash</th><th>Cycles</th><th>Cash / h</th><th>Stock boxes</th><th>Stock crates</th><th>Quests</th><th>Gems</th><th>Est. hunts</th></tr></thead><tbody>' + rows + '</tbody></table></div></div>' +
      '<div class="grid" style="grid-template-columns:1fr 1fr"><div class="card"><div class="card-label"><i data-lucide="package"></i>combined inventory</div><div class="card-sub">Quantities summed across online accounts.</div><div class="inv-grid">' + inv + '</div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="triangle-alert"></i>needs attention</div><div class="card-sub">Offline, paused, captcha and missing gems.</div>' + attention + '</div></div>' +
      '</div></div>';
  }

  var GEM_NAMES = { 1: 'gem 1 · hunt yield', 3: 'gem 3 · Lucky', 4: 'gem 4 · Empowering' };
  function gemStrip(a) {
    var req = a.requiredGems.map(function (g) {
      var on = a.activeGems.indexOf(g) >= 0;
      return '<span class="badge ' + (on ? 'ok' : 'err') + '" title="' + (GEM_NAMES[g] || ('gem ' + g)) + '">' + (GEM_NAMES[g] || ('gem ' + g)) + '</span>';
    }).join(' ');
    var onCount = a.requiredGems.filter(function (g) { return a.activeGems.indexOf(g) >= 0; }).length;
    var missing = a.requiredGems.filter(function (g) { return a.activeGems.indexOf(g) < 0; });
    return '<div class="gem-strip">' + req + '<span class="badge ' + (a.starActive ? 'accent' : '') + '" title="star gem">star</span></div>' +
      '<p class="hint mt">gem ' + a.requiredGems.join(', ') + ' · ' + onCount + '/' + a.requiredGems.length + ' on' +
      (missing.length ? ' · missing gem ' + missing.join(', ') : '') + '. Gem 1 drains per hunt. Gem 3 (Lucky) drains per animal caught. Gem 4 (Empowering) drains per animal doubled.</p>';
  }

  function overviewOne(a) {
    var delta = a.history[a.history.length - 1].balance - a.history[0].balance;
    var cap = a.captcha.detected && S.captchaPending && a.name === 'zelamus5';
    var capHtml = cap ? '<div class="alert-box err"><div class="card-label"><i data-lucide="shield-alert"></i>captcha detected — bot paused</div>' +
      '<div class="small mt mb">Kind: letterword · Letters: 5 · Answers tried: ' + (a.captcha.tried + S.captchaTried) + ' · Detected: ' + ago(Date.now() - 11 * 60000) + '</div>' +
      '<div style="display:flex;gap:8px;flex-wrap:wrap"><input id="ov-cap-input" style="max-width:220px" placeholder="enter answer… (demo hint: meow)"><button class="btn btn-primary" id="ov-cap-send">Send answer</button><button class="btn" id="ov-cap-resume">Resume</button></div>' +
      '<p class="hint mt">The real bot resumes only on OwO proof or an admin force. This demo accepts the answer “meow”.</p></div>' : '';
    var gridItems = a.inventory.filter(function (it) { return it.name !== 'box' && it.name !== 'crate'; });
    var inv = gridItems.length ? gridItems.map(function (it) {
      var pic = it.img ? '<img class="item-pic" src="' + it.img + '" alt="' + esc(it.label) + ' item picture" loading="lazy">' : '<i data-lucide="' + it.icon + '"></i>';
      return '<div class="inv-cell">' + pic + '<div class="n">' + num(it.qty) + '</div><div class="t">' + esc(it.label) + '</div></div>';
    }).join('') : '<p class="muted small">no items cached</p>';
    var HUES = { orange: '#FB923C', red: '#FF6467', green: '#4ADE80', purple: '#A78BFA', blue: '#38BDF8', gray: '#9A9A9A' };
    var questRows = a.quests.map(function (q) {
      var pct = q.target > 0 ? Math.min(100, Math.round(q.current / q.target * 100)) : (q.done ? 100 : 0);
      var prog = q.done && q.target === 0 ? 'COMPLETED' : q.progress;
      var pills = (q.rewards || []).map(function (r) {
        return '<span class="reward-pill"><span class="hue-dot" style="background:' + (HUES[r.icon] || '#9A9A9A') + '"></span>' + num(r.amount) + ' ' + esc(r.icon) + '</span>';
      }).join(' ');
      return '<div class="mb"><div style="display:flex;justify-content:space-between;gap:10px"><span><b>' + esc(q.text) + '</b> <span class="badge">' + esc(q.kind) + '</span></span><span class="muted small">' + esc(prog) + '</span></div>' +
        '<div class="progress mt"><div style="width:' + pct + '%"></div></div><div class="small muted mt">Completion rewards ' + pills + (q.done ? ' · ' + '<button class="btn btn-sm demo-act" data-what="claim quest button (quests:claim)">Claim</button>' : '') + '</div></div>';
    }).join('');
    var kinds = ['all', 'cash', 'zoo', 'autohunt', 'gem', 'flootbox', 'quest', 'boss', 'captcha', 'system'];
    var evs = a.events.filter(function (e) { return S.evFilter === 'all' || e.kind === S.evFilter; }).map(function (e) {
      return '<div class="tl-row"><span class="tl-time">' + clock(e.ts) + '</span><span class="tl-kind ' + e.priority + '">' + esc(e.kind) + '</span><span>' + esc(e.text) + '</span></div>';
    }).join('');
    return '<div class="layout">' + railHTML() + '<div>' +
      '<div class="card mb kitty-hero">' + kitty(a, 'lg') + '<div style="flex:1;min-width:220px"><h1 class="page-title">' + esc(a.discord_name) + '</h1>' +
      '<p class="page-sub" style="margin:2px 0 0">' + esc(a.name) + (a.is_self ? ' · this account' : '') + ' · channel #' + esc(a.channel) + ' · dashboard port ' + a.port + (a.pid ? ' · pid ' + a.pid : '') + '</p></div>' + stateBadge(a) + '</div>' +
      capHtml +
      '<div class="kpis">' +
      '<div class="card"><div class="kpi-label"><i data-lucide="coins"></i>cash</div><div class="kpi-val">' + num(a.cash) + '</div><div class="kpi-sub">cowoncy on hand · <span class="badge ok">+' + num(delta) + ' session</span></div></div>' +
      '<div class="card"><div class="kpi-label"><i data-lucide="repeat"></i>cycles</div><div class="kpi-val">' + num(a.cycles) + '</div><div class="kpi-sub">automation loops run</div></div>' +
      '<div class="card"><div class="kpi-label"><i data-lucide="timer"></i>uptime</div><div class="kpi-val">' + Math.floor(a.startedMinsAgo / 60) + 'h ' + (a.startedMinsAgo % 60) + 'm</div><div class="kpi-sub">since process start</div></div>' +
      '<div class="card"><div class="kpi-label"><i data-lucide="activity"></i>last update</div><div class="kpi-val" style="font-size:1.1rem">just now</div><div class="kpi-sub">snapshot age 0s (demo)</div></div></div>' +
      '<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))">' +
      '<div class="card"><div class="card-head"><div><div class="card-label"><i data-lucide="coins"></i>cash balance</div><div class="card-sub">48 hourly points (demo history)</div></div><span class="badge ok">session history</span></div>' +
      '<div class="big-num">' + num(a.cash) + ' <span class="muted" style="font-size:.9rem">cowoncy</span></div>' + spark(a.history, a.color) +
      '<div class="small muted">min ' + compact(Math.min.apply(null, a.history.map(function (p) { return p.balance; }))) + ' · max ' + compact(Math.max.apply(null, a.history.map(function (p) { return p.balance; }))) + ' (demo)</div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="gauge"></i>engine</div><div class="card-sub">This account at a glance.</div>' +
      kv('autohunt', a.autohuntRunning ? 'running' : 'idle') + kv('loop', a.captcha.detected ? 'captcha hold' : a.online ? 'running' : 'stopped') + kv('cycle', num(a.cycles)) + kv('boss tickets', a.bossTickets + ' / 3') + kv('HuntBot level', a.huntbot.level) + kv('Animal Essence', num(a.huntbot.essence)) + kv('traits', Object.keys(a.huntbot.traits).length ? esc(Object.keys(a.huntbot.traits).map(function (k) { return k + ' ' + a.huntbot.traits[k]; }).join(' · ')) : '—') + '</div>' +
      '<div class="card"><div class="card-label"><i data-lucide="package"></i>inventory</div><div class="card-sub">Cached item counts. Pictures are the real OwO item emoji images. Lootboxes and weapon crates show as counts.</div><div class="inv-grid">' + inv + '</div>' + kv('lootboxes (box)', num(a.lootboxes)) + kv('weapon crates (crate)', num(a.crates)) + '</div>' +
      '<div class="card"><div class="card-label"><i data-lucide="gem"></i>active gems / required gems</div><div class="card-sub">Green is active. Red is missing. Star is the event gem.</div>' + gemStrip(a) +
      '<p class="hint mt">Estimated hunts to fill missing slots: ' + a.estHunts + ' (demo estimate).</p></div>' +
      '<div class="card"><div class="card-head"><div><div class="card-label"><i data-lucide="scroll-text"></i>quests</div><div class="card-sub">' + a.questsDone + ' done this cycle</div></div><span class="badge">' + a.quests.length + ' loaded</span></div>' + questRows + '</div>' +
      '<div class="card"><div class="card-label"><i data-lucide="list-checks"></i>checklist</div><div class="card-sub">Resets in ' + Math.floor(a.wclResetSecs / 3600) + 'h ' + Math.floor(a.wclResetSecs % 3600 / 60) + 'm. Dashboard state: ' + (a.lootWcl >= 3 && a.cratesWcl >= 3 ? 'done' : a.lootWcl < 3 ? 'hunting loot' : 'hunting crates') + '.</div>' +
      a.checklist.map(function (c) {
        var pct = c.total > 0 ? Math.min(100, Math.round(c.current / c.total * 100)) : 0;
        return '<div class="mb"><div style="display:flex;justify-content:space-between"><span>' + esc(c.label) + '</span><span class="muted small">' + c.current + '/' + c.total + (c.done ? ' ✓' : '') + '</span></div><div class="progress mt"><div style="width:' + pct + '%"></div></div></div>';
      }).join('') + '<p class="hint">Lootboxes found ' + a.lootWcl + '/3 · weapon crates found ' + a.cratesWcl + '/3' + (a.topggVote ? ' · top.gg vote: ' + esc(a.topggVote) : '') + '.</p></div>' +
      '<div class="card"><div class="card-head"><div><div class="card-label"><i data-lucide="activity"></i>activity</div></div><a class="btn btn-ghost btn-sm" href="#/p/logs"><i data-lucide="file-text"></i>full log</a></div>' +
      '<div class="chips">' + kinds.map(function (k) { return '<button type="button" class="chip ev-chip' + (S.evFilter === k ? ' active' : '') + '" data-kind="' + k + '">' + k + '</button>'; }).join('') + '</div>' +
      '<div class="timeline">' + evs + '</div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="zoo"></i>zoo</div><div class="card-sub">Last sale ' + (a.lastZooCycle ? 'at cycle ' + num(a.lastZooCycle) : '—') + '.</div>' +
      kv('cycle', a.lastZooCycle ? num(a.lastZooCycle) : '—') + kv('earned', a.lastZoo ? num(a.lastZoo) + ' cowoncy' : '—') + kv('session total', num(a.zooTotal) + ' cowoncy') + '</div>' +
      '<div class="card"><div class="card-label"><i data-lucide="swords"></i>boss tickets</div><div class="card-sub">Resets at Pacific midnight. Trigger in the real bot: “An OwO boss runs away!” with the guildboss_fight button.</div><div class="big-num">' + a.bossTickets + ' <span class="muted" style="font-size:.95rem">/ 3</span></div>' +
      '<div class="gem-strip mt">' + [1, 2, 3].map(function (i) { return '<span class="gem-slot ' + (i <= a.bossTickets ? 'on' : '') + '">🎟</span>'; }).join('') + '</div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="crosshair"></i>autohunt · this account</div><div class="card-sub">HuntBot automation state.</div>' +
      kv('running', a.autohuntRunning ? 'yes' : 'no') + kv('remaining', esc(a.autohuntRemaining)) + kv('captcha kind', a.captcha.detected ? 'letterword' : 'none') + kv('cycle', num(a.cycles)) + '</div>' +
      '<div class="card"><div class="card-label"><i data-lucide="gift"></i>giveaways · this account</div><div class="card-sub">Auto-join state for this account.</div>' +
      kv('enabled', 'yes') + kv('watched channels', '2') + kv('joined', '17') + kv('last joined', '“OwO plush giveaway”') + '</div>' +
      '</div>' +
      '<div class="card mt"><div class="card-head"><div><div class="card-label"><i data-lucide="terminal"></i>operator console</div><div class="card-sub">Demo only. Every button explains itself. Nothing is sent.</div></div><span class="badge">session locked · demo</span></div>' +
      '<p class="small muted mb">session</p><div style="display:flex;gap:8px;flex-wrap:wrap" class="mb">' +
      '<button class="btn demo-act" data-what="w restart">send w restart</button><button class="btn btn-danger demo-act" data-what="stop bot">stop bot</button><button class="btn demo-act" data-what="pause loop">pause loop</button></div>' +
      '<p class="small muted mb">data</p><div style="display:flex;gap:8px;flex-wrap:wrap" class="mb">' +
      ['check cash', 'refresh inventory', 'refresh wcl', 'sell zoo', 'open lootboxes'].map(function (w) { return '<button class="btn demo-act" data-what="' + w + '">' + w + '</button>'; }).join('') + '</div>' +
      '<p class="small muted mb">command</p><div style="display:flex;gap:8px"><input id="ov-cmd" placeholder="custom command… e.g. w pray" maxlength="200"><button class="btn btn-primary" id="ov-cmd-send">send</button></div>' +
      '<p class="hint mt">“w restart” asks OwO to restart its side. The real console needs the admin gates.</p></div>' +
      '</div></div>';
  }

  /* ---------- Accounts ---------- */
  function pageAccounts() {
    var running = A.filter(function (a) { return a.online; }).length;
    var exited = A.filter(function (a) { return a.exit_code !== null && a.exit_code !== undefined; }).length;
    var rows = A.map(function (a) {
      var st = !a.enabled ? '<span class="badge">disabled</span>' : a.online ? '<span class="badge ok">running</span>' : '<span class="badge warn">exited ' + a.exit_code + '</span>';
      return '<tr><td><div style="display:flex;gap:9px;align-items:center">' + kitty(a, 'sm') + '<span><strong>' + esc(a.discord_name) + '</strong><br><span class="acct-sub">' + esc(a.name) + (a.note ? ' · ' + esc(a.note) : '') + '</span></span></div></td>' +
        '<td><span class="badge ok">set</span> <span class="muted small">••••••</span></td>' +
        '<td>#' + esc(a.channel) + '<br><span class="muted small">' + esc(a.channel_id) + '</span></td><td>' + a.port + '</td><td>' + st + '</td>' +
        '<td><div style="display:flex;gap:6px;flex-wrap:wrap">' +
        (a.online ? '<button class="btn btn-sm demo-act" data-what="stop ' + a.name + '">Stop</button>' : '<button class="btn btn-sm btn-primary demo-act" data-what="start ' + a.name + '">Start</button>') +
        '<button class="btn btn-sm demo-act" data-what="edit ' + a.name + '">Edit</button><button class="btn btn-sm btn-danger demo-act" data-what="delete ' + a.name + '">Delete</button></div></td></tr>';
    }).join('');
    var secretKeys = [
      ['TOKEN', 1], ['PRAY_TOKEN', 0], ['CHANNEL_ID', 1], ['CAPTCHA_WEBHOOK_URL', 0],
      ['YESCAPTCHA_API_KEY', 1], ['DASHBOARD_ADMIN_IPS', 0], ['DASHBOARD_PASSWORD', 0]
    ];
    var secrets = secretKeys.map(function (k) {
      return '<div class="kv" style="align-items:center"><span><b>' + k[0] + '</b> <span class="badge ' + (k[1] ? 'ok' : '') + '">' + (k[1] ? 'set' : 'unset') + '</span></span>' +
        '<span style="display:flex;gap:6px;align-items:center"><input type="password" style="width:170px" placeholder="new value" aria-label="New value for ' + k[0] + '"><button class="btn btn-sm demo-act" data-what="save secret ' + k[0] + '">Save</button><button class="btn btn-sm btn-ghost demo-act" data-what="clear secret ' + k[0] + '">Clear</button></span></div>';
    }).join('');
    return head('Accounts', 'users', 'Each profile starts one <code>main.py</code> process. Tokens stay masked. This demo shows five profiles: zelamus to zelamus5.', '<span class="pill ok">' + running + ' running</span><span class="as-of"> updated just now</span>') +
      '<div class="stat-grid">' + stat('Accounts', A.length, 'stored') + stat('Running', running, 'live processes') + stat('Enabled', A.filter(function (a) { return a.enabled; }).length, 'may start') + stat('Exited', exited, 'with a code') + '</div>' +
      '<div class="card mb"><div class="card-label"><i data-lucide="users"></i>profiles</div><div class="card-sub">Kitty pictures are the demo avatars. The real bot uses the Discord avatar of the logged-in account.</div>' +
      '<div class="sched-wrap"><table><thead><tr><th>Account</th><th>Token</th><th>Channel</th><th>Port</th><th>State</th><th>Actions</th></tr></thead><tbody>' + rows + '</tbody></table></div></div>' +
      '<div class="layout-wide"><div>' +
      '<form class="card mb" id="acct-form"><div class="card-label"><i data-lucide="user-plus"></i>Add account</div><div class="card-sub">Demo form. Values never leave this page.</div>' +
      '<div class="field"><label for="af-name">Name</label><input id="af-name" placeholder="zelamus6" autocomplete="off"></div>' +
      '<div class="field"><label for="af-token">Token</label><input id="af-token" type="password" placeholder="•••••••• (stored value hidden)"></div>' +
      '<div class="field"><label for="af-pray">Pray token</label><input id="af-pray" type="password" placeholder="optional"></div>' +
      '<div class="field"><label class="switch"><input type="checkbox" id="af-clearpray"><span class="tr"></span></label> <span class="small">Clear pray token</span></div>' +
      '<div class="field"><label for="af-channel">Channel ID</label><input id="af-channel" type="number" placeholder="17 to 20 digits"></div>' +
      '<div class="field"><label for="af-port">Dashboard port</label><input id="af-port" type="number" value="8085"></div>' +
      '<div class="field"><label for="af-proxy">Proxy</label><input id="af-proxy" placeholder="unset"></div>' +
      '<div class="field"><label class="switch"><input type="checkbox" id="af-clearproxy"><span class="tr"></span></label> <span class="small">Clear proxy</span></div>' +
      '<div class="field"><label for="af-note">Note</label><input id="af-note" placeholder="optional note"></div>' +
      '<div class="field"><label class="switch"><input type="checkbox" id="af-enabled" checked><span class="tr"></span></label> <span class="small">Enabled</span></div>' +
      '<div style="display:flex;gap:8px"><button class="btn btn-primary" type="submit">Save account</button><button class="btn btn-ghost demo-act" type="button" data-what="cancel edit">Cancel</button></div></form>' +
      '<div class="card"><div class="card-label"><i data-lucide="triangle-alert"></i>risk</div><p class="small mt">More accounts raise ban risk. The supervisor starts and stops one process per profile. The dashboard never prints a full token. In this demo every token reads “set” or “unset” only.</p></div>' +
      '</div><div>' +
      '<div class="card"><div class="card-head"><div><div class="card-label"><i data-lucide="key-round"></i>secrets</div><div class="card-sub">Global keys in <code>.env</code>. Account keys live in the profile above.</div></div><span class="badge ok">polling</span></div>' +
      '<div class="grid" style="grid-template-columns:1fr 1fr;gap:8px" class="mb">' + stat('Set', '3', 'keys with a value') + stat('Unset', '4', 'keys with no value') + '</div>' + secrets +
      '<p class="hint mt">Demo values only. The real page shows the state of each key and nothing else.</p></div>' +
      '</div></div>';
  }

  /* ---------- Analytics ---------- */
  function pageAnalytics() {
    var sel = S.analytics === 'all' ? null : byName(S.analytics);
    var cash = sel ? sel.cash : totalCash();
    var cmds = sel ? Math.round(sel.cycles * 3.1) : Math.round(totalCycles() * 3.1);
    var rail = '<button type="button" class="acct-row an-row' + (S.analytics === 'all' ? ' active' : '') + '" data-acct="all"><span class="avatar" style="display:inline-flex;align-items:center;justify-content:center">Σ</span><span><span class="acct-name">All accounts</span><br><span class="acct-sub">' + compact(totalCash()) + ' cash</span></span></button>' +
      A.map(function (a) {
        return '<button type="button" class="acct-row an-row' + (S.analytics === a.name ? ' active' : '') + '" data-acct="' + a.name + '">' + kitty(a, 'sm') +
          '<span><span class="acct-name">' + esc(a.discord_name) + '</span><br><span class="acct-sub">' + (a.online ? compact(a.cash) + ' · ' + num(a.cycles * 3) + ' cmds' : 'offline') + '</span></span></button>';
      }).join('');
    var hist = sel ? sel.history : A[0].history.map(function (p, i) {
      var b = 0; A.forEach(function (a) { b += a.history[i] ? a.history[i].balance : 0; }); return { ts: p.ts, balance: b };
    });
    var cmdRows = [['wh', 159, 100, 475], ['wb', 157, 100, 480], ['w', 22, 100, 422], ['winv', 19, 100, 563], ['wlb', 5, 100, 449], ['wcl', 5, 100, 359], ['wah', 4, 100, 1015], ['wq', 1, 100, 331]];
    var cmdHtml = cmdRows.map(function (r) {
      return '<tr><td><code>' + r[0] + '</code></td><td>' + num(r[1]) + '</td><td>' + (r[1] / cmdRows[0][1] * 100).toFixed(1) + '%</td><td>' + r[2] + '%</td><td>' + num(r[3]) + '</td></tr>';
    }).join('');
    var daily = [];
    for (var i = 6; i >= 0; i--) daily.push('<tr><td>' + new Date(Date.now() - i * 86400000).toISOString().slice(0, 10) + '</td><td>' + num(Math.round(cmds / 30) + i * 137) + '</td><td>+' + compact(180000 + i * 9100) + '</td><td>' + (120 + i * 9) + '</td><td>' + compact(1400 + ((i * 37) % 9) * 120) + '</td></tr>');
    var compared = S.analytics === 'all' ? '<div class="card mt"><div class="card-label"><i data-lucide="scale"></i>accounts compared</div><div class="sched-wrap"><table><thead><tr><th>Account</th><th>Commands</th><th>Hunts</th><th>Cash now</th><th>Cash delta</th><th>Captcha</th><th>Quests done</th><th>Gamble net</th></tr></thead><tbody>' +
      A.map(function (a) { return '<tr><td><b>' + esc(a.discord_name) + '</b></td><td>' + num(a.cycles * 3) + '</td><td>' + num(a.cycles * 2) + '</td><td>' + compact(a.cash) + '</td><td>+' + compact(a.history[a.history.length - 1].balance - a.history[0].balance) + '</td><td>' + (a.captcha.detected ? '1 open' : '0') + '</td><td>' + a.questsDone + '</td><td>+' + compact(12000 + a.cycles) + '</td></tr>'; }).join('') +
      '</tbody></table></div></div>' : '';
    var bars = '';
    for (var b = 0; b < 16; b++) bars += '<div class="hbar" style="height:' + (18 + ((b * 53) % 80)) + '%"></div>';
    var bars2 = '';
    for (var b2 = 0; b2 < 16; b2++) bars2 += '<div class="hbar alt" style="height:' + (14 + ((b2 * 71) % 72)) + '%"></div>';
    return head('Analytics', 'chart-line', 'History, charts and totals from the local SQLite store. Demo numbers only.', '<span class="pill ok">demo data</span><span class="as-of"> updated just now</span>') +
      '<div style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end" class="mb">' +
      '<div style="min-width:200px"><label for="an-window">Time window</label><select id="an-window">' +
      [['1', 'Last hour'], ['6', 'Last 6 hours'], ['24', 'Last 24 hours'], ['168', 'Last 7 days'], ['720', 'Last 30 days']].map(function (o) { return '<option value="' + o[0] + '"' + (S.analyticsHours === o[0] ? ' selected' : '') + '>' + o[1] + '</option>'; }).join('') +
      '</select></div><button class="btn" id="an-flush">Flush buffer</button><a class="small" href="#/config">Settings &gt; Analytics</a></div>' +
      '<div class="layout"><aside class="card"><div class="card-label"><i data-lucide="users"></i>Accounts</div><div class="mt">' + rail + '</div></aside><div>' +
      '<div class="stat-grid">' + stat('Total commands', num(cmds), 'all time in window') + stat('Success rate', '98.4%', 'ok / total') + stat('Cash now', num(cash), 'cowoncy') +
      stat('Captcha solved', sel && sel.captcha.detected ? '0 open' : '41', 'in window') + stat('Quests done', sel ? sel.questsDone : A.reduce(function (s, a) { return s + a.questsDone; }, 0), 'claimed') + stat('Gambling net', '+184,500', 'cowoncy') + '</div>' +
      '<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))">' +
      '<div class="card"><div class="card-label"><i data-lucide="chart-line"></i>cash flow</div><div class="card-sub">Balance, low, high (demo series).</div>' + spark(hist, '#366FFB') + '<p class="hint">— balance · low ' + compact(Math.min.apply(null, hist.map(function (p) { return p.balance; }))) + ' · high ' + compact(Math.max.apply(null, hist.map(function (p) { return p.balance; }))) + '</p></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="chart-pie"></i>activity mix</div><div class="card-sub">Top commands by count.</div><div class="donut-wrap">' + donut([{ label: 'wh', v: 31240, color: '#366FFB' }, { label: 'wb', v: 28010, color: '#4ADE80' }, { label: 'ws', v: 9410, color: '#FFB900' }, { label: 'other', v: 5200, color: '#FF7AB6' }], '73.9k', 'commands') + legend([{ label: 'wh', v: 31240, color: '#366FFB' }, { label: 'wb', v: 28010, color: '#4ADE80' }, { label: 'ws', v: 9410, color: '#FFB900' }, { label: 'other', v: 5200, color: '#FF7AB6' }]) + '</div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="bar-chart-3"></i>automation rate</div><div class="card-sub">Hunts and battles per bucket.</div><div class="hbars">' + bars + '</div><p class="hint mt"><span class="badge accent">hunts</span> blue · <span class="badge ok">battles</span> green (demo)</p><div class="hbars">' + bars2 + '</div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="heart-pulse"></i>reliability</div><div class="card-sub">Command success in the window.</div><div class="donut-wrap">' + donut([{ label: 'ok', v: 984, color: '#4ADE80' }, { label: 'failed', v: 16, color: '#FF6467' }], '98.4%', 'ok') + '<div>' + kv('captcha solve', '39 / 41') + kv('quests done', sel ? String(sel.questsDone) : '8') + kv('avg latency', '412 ms') + '</div></div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="crosshair"></i>autohunt — this account</div>' + kv('remaining', esc(sel ? sel.autohuntRemaining : '3h 12m')) + kv('captcha kind', 'none') + kv('cycle', sel ? num(sel.cycles) : num(A[0].cycles)) + '</div>' +
      '<div class="card"><div class="card-label"><i data-lucide="gift"></i>giveaway — this account</div>' + kv('watched channels', '2') + kv('joined', '17') + kv('click delay', '20–240 s') + kv('last joined', '“OwO plush giveaway”') + '</div>' +
      '</div>' +
      '<div class="card mt"><div class="card-label"><i data-lucide="calendar"></i>daily totals</div><div class="sched-wrap"><table><thead><tr><th>Day</th><th>Commands</th><th>Net cash</th><th>Gambles</th><th>Trend</th></tr></thead><tbody>' + daily.join('') + '</tbody></table></div></div>' +
      '<div class="grid mt" style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))">' +
      '<div class="card"><div class="card-label"><i data-lucide="terminal"></i>commands</div><div class="sched-wrap"><table><thead><tr><th>Command</th><th>Count</th><th>Share</th><th>OK</th><th>Avg ms</th></tr></thead><tbody>' + cmdHtml + '</tbody></table></div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="scroll-text"></i>quests</div><table><thead><tr><th>Kind</th><th>Count</th><th>Done</th><th>Rerolls</th><th>Rate</th></tr></thead><tbody>' +
      [['gamble', 42, 38, 2, '90%'], ['owo', 37, 37, 0, '100%'], ['xp', 28, 19, 1, '68%'], ['curse', 14, 11, 3, '79%'], ['hunt_passive', 31, 29, 0, '94%']].map(function (r) { return '<tr><td>' + r[0] + '</td><td>' + r[1] + '</td><td>' + r[2] + '</td><td>' + r[3] + '</td><td>' + r[4] + '</td></tr>'; }).join('') + '</tbody></table></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="shield-alert"></i>captcha</div><table><thead><tr><th>Kind</th><th>Solver</th><th>Count</th><th>Solved</th><th>Conf.</th></tr></thead><tbody>' +
      [['letterword', 'onnx', 31, 30, '0.97'], ['hcaptcha', 'yescaptcha', 10, 9, '—'], ['huntbot', 'template', 4, 4, '0.92']].map(function (r) { return '<tr><td>' + r[0] + '</td><td>' + r[1] + '</td><td>' + r[2] + '</td><td>' + r[3] + '</td><td>' + r[4] + '</td></tr>'; }).join('') + '</tbody></table></div>' +
      '</div>' + compared + '</div></div>';
  }

  /* ---------- Captcha ---------- */
  function pageCaptcha() {
    var pending = S.captchaPending;
    var perBtn = ['24h', '7d', '30d'].map(function (p) { return '<button type="button" class="chip cap-period' + (S.captchaPeriod === p ? ' active' : '') + '" data-p="' + p + '">' + p + '</button>'; }).join('');
    var recent = [
      ['letterword', 'onnx', 'solved', '0.98', 'zelamus2'], ['hcaptcha', 'yescaptcha', 'solved', '—', 'zelamus'],
      ['letterword', 'onnx', 'solved', '0.91', 'zelamus3'], ['huntbot', 'template', 'solved', '0.95', 'zelamus'],
      ['letterword', 'manual', 'open', '—', 'zelamus5']
    ].map(function (r, i) {
      return '<tr><td>' + ago(Date.now() - (i + 2) * 3600000) + '</td><td>' + r[0] + '</td><td>' + r[1] + '</td><td>' + (pending && r[4] === 'zelamus5' ? '<span class="badge err">open</span>' : '<span class="badge ok">solved</span>') + '</td><td>' + r[3] + '</td><td>' + r[4] + '</td></tr>';
    }).join('');
    var hbars = '';
    for (var i = 0; i < 24; i++) hbars += '<div class="hbar" title="' + i + ':00" style="height:' + (6 + ((i * 47) % 92)) + '%"></div>';
    var perAccount = A.map(function (a) {
      var solved = a.captcha.detected ? 4 : 9 + a.cycles % 4, open = a.captcha.detected && pending ? 1 : 0;
      var tot = solved + open, pct = tot ? Math.round(solved / tot * 100) : 100;
      return '<div class="bar-row"><span>' + esc(a.discord_name) + '</span><div class="bar-track" style="display:flex"><div style="width:' + pct + '%;background:var(--green)"></div><div style="flex:1;background:var(--red)"></div></div><span>' + solved + ' solved · ' + open + ' open</span></div>';
    }).join('');
    return head('Captcha', 'shield-alert', 'Solve a pending captcha here. Check the balance and the history. Demo answer for the open letterword is “meow”.', '<span class="pill' + (pending ? ' err' : ' ok') + '">' + (pending ? '1 pending' : 'idle') + '</span><span class="as-of"> updated just now</span>') +
      '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap" class="mb">' + perBtn + '<span class="small muted">Values for this page live in <a href="#/config">Settings &gt; Captcha</a>.</span></div>' +
      '<div class="card mb"><div class="card-head"><div><div class="card-label"><i data-lucide="shield-alert"></i>pending captcha</div><div class="card-sub">' + (pending ? 'Captcha pending for zelamus5.' : 'No captcha is pending.') + '</div></div>' +
      (pending ? '<button class="btn" id="cap-resume">Resume bot</button>' : '') + '</div>' +
      (pending ? '<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(280px,1fr))">' +
        '<div><img class="avatar lg" style="border-radius:12px;width:180px;height:180px" src="assets/kittens/zelamus5.jpg" alt="Demo letterword captcha image (a kitten photo in this demo)">' +
        '<p class="hint mt">Demo image: a kitten photo stands in for the letterword image. The real bot shows the OwO image here.</p>' +
        '<div class="field mt"><label for="cap-answer">Letterword answer</label><input id="cap-answer" placeholder="answer (demo hint: meow)"></div>' +
        '<button class="btn btn-primary" id="cap-send">Send answer</button> <span class="small muted" id="cap-status">Answers tried: ' + S.captchaTried + '</span></div>' +
        '<div><div class="card-sub">hCaptcha</div><div class="alert-box"><span class="small">hCaptcha widget loads here in the real bot (sitekey from the pending hold). Manual passthrough is off in this demo data.</span></div>' +
        '<details><summary class="small" style="cursor:pointer">Paste a token instead</summary><div class="field mt"><label for="cap-token">hCaptcha token</label><input id="cap-token" placeholder="token"></div><button class="btn demo-act" data-what="submit hCaptcha token">Submit token</button></details></div>' +
        '</div>' : '<p class="small muted">zelamus5 is clear. Pick “zelamus5” on the Overview to see the cleared state.</p>') +
      '<div class="mt">' + kv('Kind', pending ? 'letterword' : 'none') + kv('Detected', pending ? ago(Date.now() - 11 * 60000) : '—') +
      kv('Letter count', pending ? '5' : '—') + kv('Answers tried', pending ? String(1 + S.captchaTried) : '0') + kv('Wrong answers', '0') +
      kv('Panel expires', pending ? 'in 4m 12s (demo)' : '—') + kv('Solver', pending ? 'onnx (letterword)' : '—') + kv('Last reminder', '—') + kv('Solver status', pending ? 'waiting for a human' : 'idle') + '</div>' +
      '<p class="hint mt">Manual passthrough is off. Turn it on in Settings &gt; Captcha.</p></div>' +
      '<div class="stat-grid">' + stat('Total captchas', '45', 'in this period') + stat('Solved', pending ? '43' : '44', 'in this period') + stat('Solve rate', pending ? '95.6%' : '97.8%', 'in this period') + stat('Busiest account', 'zelamus', 'in this period') + '</div>' +
      '<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))">' +
      '<div class="card"><div class="card-label"><i data-lucide="bar-chart-3"></i>Captchas per hour</div><div class="hbars">' + hbars + '</div><p class="hint mt">00:00 to 23:00 (demo)</p></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="chart-pie"></i>By kind</div><div class="donut-wrap mt">' + donut([{ label: 'letterword', v: 31, color: '#366FFB' }, { label: 'hcaptcha', v: 10, color: '#FFB900' }, { label: 'huntbot', v: 4, color: '#4ADE80' }], '45', 'captchas') + legend([{ label: 'letterword', v: 31, color: '#366FFB' }, { label: 'hcaptcha', v: 10, color: '#FFB900' }, { label: 'huntbot', v: 4, color: '#4ADE80' }]) + '</div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="users"></i>Per account</div><div class="card-sub">Solved (green) and unsolved (red), stacked.</div>' + perAccount + '</div>' +
      '<div class="card"><div class="card-label"><i data-lucide="wallet"></i>YesCaptcha balance</div><div class="card-sub">Points and solves left. Set the API key on the <a href="#/p/accounts">Secrets</a> page.</div>' +
      kv('Points', '12,480') + kv('Solves left', '1,248') + kv('Checked', 'just now (demo)') + kv('API key', '<span class="badge ok">set</span>') +
      '<button class="btn mt demo-act" data-what="refresh YesCaptcha balance">Refresh balance</button></div>' +
      '</div>' +
      '<div class="card mt"><div class="card-label"><i data-lucide="scroll-text"></i>Recent captchas</div><div class="sched-wrap"><table><thead><tr><th>Time</th><th>Kind</th><th>Solver</th><th>Result</th><th>Confidence</th><th>Account</th></tr></thead><tbody>' + recent + '</tbody></table></div></div>' +
      '<div class="card mt"><div class="card-label"><i data-lucide="table"></i>Kind and solver</div><div class="sched-wrap"><table><thead><tr><th>Kind</th><th>Solver</th><th>Count</th><th>Solved</th><th>Avg confidence</th></tr></thead><tbody>' +
      [['letterword', 'onnx', 31, 30, '0.97'], ['hcaptcha', 'yescaptcha', 10, 9, '—'], ['huntbot', 'template', 4, 4, '0.93']].map(function (r) { return '<tr><td>' + r[0] + '</td><td>' + r[1] + '</td><td>' + r[2] + '</td><td>' + r[3] + '</td><td>' + r[4] + '</td></tr>'; }).join('') + '</tbody></table></div></div>';
  }

  /* ---------- Gambling ---------- */
  function pageGambling() {
    var g = S.gambling;
    var ledgerRows = [['Bets', num(g.bets)], ['Wins', num(g.wins)], ['Losses', num(g.losses)], ['Pushes', num(g.pushes)], ['Net', (g.net >= 0 ? '+' : '') + num(g.net)], ['Session net', (g.sessionNet >= 0 ? '+' : '') + num(g.sessionNet)], ['Day net', '+' + num(g.dayNet)], ['Best streak', '+' + g.best], ['Worst streak', g.worst]]
      .map(function (r) { return '<tr><td>' + r[0] + '</td><td><b>' + r[1] + '</b></td></tr>'; }).join('');
    return head('Gambling', 'dices', 'Coinflip-style rounds with limits. Dry run is the default. This demo never sends a bet.', '<span class="pill">off in real settings</span> <span class="badge warn">dry run</span><span class="as-of"> updated just now</span>') +
      '<p class="small muted mb">Settings live in <a href="#/config">Settings &gt; Gambling</a>. Real defaults: base bet 100, max bet 1,000, stop loss 5,000.</p>' +
      '<div class="stat-grid">' + stat('Next bet', num(g.nextBet) + ' 🪙', 'base bet 100, max 1,000 (real defaults)') + stat('Streak', (g.streak >= 0 ? '+' : '') + g.streak, 'wins over losses') + stat('Session net', (g.sessionNet >= 0 ? '+' : '') + num(g.sessionNet), 'since the last reset') + '</div>' +
      '<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))">' +
      '<div class="card"><div class="card-head"><div><div class="card-label"><i data-lucide="shield"></i>risk</div><div class="card-sub">Guard rails for automated bets.</div></div><span class="badge warn">dry run is the default</span></div>' +
      kv('dry_run', 'true') + kv('game', 'coinflip (ws)') + kv('strategy', 'flat') + kv('max bet', '1,000') + kv('stop loss', '5,000') + kv('take profit', '10,000') + kv('daily loss limit', '20,000') + kv('cooldown', '120 s') + kv('martingale multiplier', '2.0') +
      '<p class="hint mt">Dry run logs the exact command and sends nothing. The real Run button confirms first.</p></div>' +
      '<div class="card"><div class="card-head"><div><div class="card-label"><i data-lucide="octagon-pause"></i>stop rule</div></div><span class="badge ' + (g.stop === 'clear' ? 'ok' : 'err') + '">' + g.stop + '</span></div>' +
      kv('state', g.stop) + kv('game', 'coinflip') + kv('strategy', 'flat') + kv('reason', g.stop === 'clear' ? 'limits not hit (stop loss 5,000 · daily loss limit 20,000)' : 'net below daily loss limit (demo)') + '</div>' +
      '<div class="card"><div class="card-label"><i data-lucide="book-open"></i>ledger</div><div class="sched-wrap"><table><thead><tr><th>Counter</th><th>Value</th></tr></thead><tbody id="gam-ledger">' + ledgerRows + '</tbody></table></div>' +
      '<div style="display:flex;gap:8px;flex-wrap:wrap" class="mt"><button class="btn btn-primary" id="gam-run"><i data-lucide="play"></i>Run one round</button><button class="btn" id="gam-reset">Reset session</button><span class="small muted" id="gam-result"></span></div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="chart-pie"></i>outcomes</div><div class="card-sub">Wins, losses and pushes.</div><div class="donut-wrap" id="gam-donut">' +
      donut([{ label: 'wins', v: g.wins, color: '#4ADE80' }, { label: 'losses', v: g.losses, color: '#FF6467' }, { label: 'pushes', v: g.pushes, color: '#9A9A9A' }], num(g.bets), 'bets') +
      '<div class="legend"><span><span class="sw" style="background:#4ADE80"></span>wins · <b>' + num(g.wins) + '</b></span><span><span class="sw" style="background:#FF6467"></span>losses · <b>' + num(g.losses) + '</b></span><span><span class="sw" style="background:#9A9A9A"></span>pushes · <b>' + num(g.pushes) + '</b></span></div></div></div>' +
      '</div>';
  }

  /* ---------- Giveaway ---------- */
  function pageGiveaway() {
    var resolved = S.giveawayChecked ? '<div class="mt">' +
      kv('#owo-giveaways', '<span class="badge ok">resolved</span>') + kv('#event-drops', '<span class="badge ok">resolved</span>') +
      '<p class="hint mt">2 of 2 channel(s) resolved. Missing: none.</p></div>' :
      '<p class="hint mt" id="gw-note">Channels not checked yet. Select Check channels to resolve the names.</p>';
    return head('Giveaways', 'gift', 'Auto-join giveaways in watched channels. Waits 20–240 s, then clicks the first enabled button.', '<span class="pill ok">enabled</span><span class="as-of"> updated just now</span>') +
      '<p class="small muted mb">Settings live in <a href="#/config">Settings &gt; Giveaway</a>.</p>' +
      '<div class="stat-grid">' + stat('Watched', '2', 'channels') + stat('Joined', '17', 'stored ids') + stat('Last joined', 'OwO plush giveaway', 'embed title') + stat('Click delay', '20–240 s', 'random wait') + '</div>' +
      '<div class="card"><div class="card-head"><div><div class="card-label"><i data-lucide="hash"></i>channels</div><div class="card-sub">Resolve the watched channel names through the bot.</div></div>' +
      '<button class="btn" id="gw-check"><i data-lucide="search-check"></i>Check channels</button></div>' + resolved +
      '<p class="hint mt">Joined ids persist in <code>giveaway_db.json</code> in the real bot. This demo stores nothing.</p></div>';
  }

  /* ---------- Logs ---------- */
  var LOG_WORDS = [
    ['INFO', 'main', 'cycle 1284 complete in 41.2s, cash +84,120'],
    ['DEBUG', 'main', 'inventory cache refreshed: 6 kinds'],
    ['INFO', 'autoquest', 'quest progress updated: gamble 17/25'],
    ['WARNING', 'humanizer', 'pause gate held the loop for 38s'],
    ['INFO', 'dashboard', 'snapshot served to 127.0.0.1 (200)'],
    ['ERROR', 'watchdog', 'stall probe missed one beat (demo line)'],
    ['INFO', 'bossbattle', 'boss join clicked, ticket 2 of 3 used'],
    ['DEBUG', 'components_v2', 'raw cache size 41, evicted oldest'],
    ['INFO', 'analytics', 'buffer flush wrote 128 rows'],
    ['INFO', 'schedule', 'zelamus4 outside its weekly hours, sleeping']
  ];
  function logLines() {
    var out = [];
    for (var i = 0; i < 48; i++) {
      var w = LOG_WORDS[i % LOG_WORDS.length];
      out.push({ ts: Date.now() - (48 - i) * 47000, level: w[0], name: w[1], text: w[2] + ' (#' + (i + 1) + ')' });
    }
    return out;
  }
  function pageLogs() {
    return head('Logs', 'file-text', 'Recent log lines with level, search and count filters. Filters work in this demo.', '<span class="badge ok" id="logs-badge">auto</span>') +
      '<div class="stat-grid" id="logs-stats"></div>' +
      '<form class="card mb" id="logs-form"><div class="card-label"><i data-lucide="sliders-horizontal"></i>filters</div><div class="card-sub">Read again every 5 seconds when auto refresh is on.</div>' +
      '<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr))">' +
      '<div class="field"><label for="lg-level">Minimum level</label><select id="lg-level"><option value="">All levels</option><option>DEBUG</option><option>INFO</option><option>WARNING</option><option>ERROR</option><option>CRITICAL</option></select></div>' +
      '<div class="field"><label for="lg-search">Search text</label><input id="lg-search" type="search" placeholder="search text" maxlength="200"></div>' +
      '<div class="field"><label for="lg-count">Line count</label><input id="lg-count" type="number" min="1" max="500" value="200"></div>' +
      '<div class="field"><label class="switch"><input type="checkbox" id="lg-auto" checked><span class="tr"></span></label> <span class="small">Auto refresh</span><div class="hint">Read again every 5 seconds.</div></div>' +
      '</div><div style="display:flex;gap:8px"><button class="btn" type="button" id="lg-refresh"><i data-lucide="refresh-ccw"></i>Refresh</button><button class="btn btn-ghost btn-sm" type="button" id="lg-copy">Copy</button></div></form>' +
      '<div class="card"><div class="card-label"><i data-lucide="scroll-text"></i>records</div><div class="card-sub" id="logs-meta"></div><div class="logs-box sched-wrap"><table><thead><tr><th>Time</th><th>Kind</th><th>Text</th></tr></thead><tbody id="logs-body"></tbody></table></div></div>';
  }
  function renderLogs() {
    var lvl = ($('#lg-level') || {}).value || '';
    var q = (($('#lg-search') || {}).value || '').toLowerCase();
    var rank = { DEBUG: 0, INFO: 1, WARNING: 2, ERROR: 3, CRITICAL: 4 };
    var all = logLines();
    var shown = all.filter(function (l) {
      return (!lvl || rank[l.level] >= rank[lvl]) && (!q || (l.text + ' ' + l.name).toLowerCase().indexOf(q) >= 0);
    });
    var errs = shown.filter(function (l) { return l.level === 'ERROR' || l.level === 'CRITICAL'; }).length;
    var st = $('#logs-stats');
    if (st) st.innerHTML = stat('Lines shown', shown.length, 'after filters') + stat('Errors', errs, 'ERROR or CRITICAL in shown lines');
    var meta = $('#logs-meta');
    if (meta) meta.textContent = shown.length + ' shown of ' + all.length + ' matching, ' + all.length + ' buffered (demo buffer)';
    var body = $('#logs-body');
    if (body) body.innerHTML = shown.length ? shown.map(function (l) {
      var cls = l.level === 'ERROR' || l.level === 'CRITICAL' ? 'err' : l.level === 'WARNING' ? 'warn' : 'ok';
      return '<tr><td class="muted small">' + clock(l.ts) + ':' + String(new Date(l.ts).getSeconds()).padStart(2, '0') + '</td><td><span class="badge ' + cls + '">' + l.level + '</span></td><td>' + esc(l.text) + ' <span class="muted small">[' + esc(l.name) + ']</span></td></tr>';
    }).join('') : '<tr><td colspan="3" class="muted">No log lines match these filters.</td></tr>';
    refreshIcons();
  }

  /* ---------- Watchdog ---------- */
  function pageWatchdog() {
    var histRows = [
      [Date.now() - 26 * 3600000, 'stall 12m with no cycle', 'restart sent'],
      [Date.now() - 3 * 86400000, 'stall 12m with no cycle', 'restart sent']
    ].map(function (r) { return '<tr><td>' + ago(r[0]) + '</td><td>' + esc(r[1]) + '</td><td>' + esc(r[2]) + '</td></tr>'; }).join('');
    return head('Watchdog', 'heart-pulse', 'Stall detection and restarts. If no cycle lands in time, the watchdog restarts the bot.', '<span class="badge ok" id="wd-state">ok</span><span class="as-of" id="wd-asof"> updated just now</span>') +
      '<p class="small muted mb">Settings live in <a href="#/config">Settings &gt; Watchdog</a>.</p>' +
      '<div class="stat-grid">' + stat('Last check', '<span id="wd-last">just now</span>', 'time since') + stat('Stall', '42s', 'idle time') + stat('Restarts', '2', 'this session') + stat('Reason', '—', 'last trigger') + '</div>' +
      '<div class="layout-wide"><div class="card"><div class="card-label"><i data-lucide="heart-pulse"></i>controls</div><div class="card-sub">Run one check now.</div>' +
      '<button class="btn btn-primary" id="wd-check"><i data-lucide="play"></i>Check now</button><span class="small muted" id="wd-result"></span>' +
      '<div class="mt">' + kv('limits', 'stall 12m · check 30s · max 4/h · grace 60s') + kv('state', 'ok') + kv('last check', '<span id="wd-last2">just now</span>') + '</div></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="history"></i>restart history</div><div class="sched-wrap"><table><thead><tr><th>Time</th><th>Reason</th><th>Action</th></tr></thead><tbody>' + histRows + '</tbody></table></div></div></div>';
  }

  /* ---------- Maintenance ---------- */
  function pageMaintenance() {
    return head('Maintenance', 'refresh-ccw', 'Version, update plan and restarts. This demo reads nothing from git and sends nothing.', '<span class="pill ok">clean tree</span><span class="as-of"> not read (demo)</span>') +
      '<div class="stat-grid">' + stat('Version', window.DEMO.commit, 'installed commit') + stat('Branch', window.DEMO.branch, 'current branch') + stat('Behind', window.DEMO.behind, 'commits') + stat('Working tree', 'clean', 'uncommitted changes') + stat('Remote', 'origin/main', 'upstream') + '</div>' +
      '<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))">' +
      '<div class="card"><div class="card-label"><i data-lucide="refresh-ccw"></i>updates</div><div class="card-sub">Plan: already up to date (demo). A dirty working tree is never reset.</div>' +
      kv('current', window.DEMO.commit) + kv('behind', '0') + kv('can_update', 'no — up to date') +
      '<div style="display:flex;gap:8px;margin-top:12px;flex-wrap:wrap"><button class="btn btn-primary" id="mt-check">Check for updates</button><button class="btn" disabled title="Enabled only when updates exist">Update now</button></div>' +
      '<p class="hint mt" id="mt-note">Not read yet. Check for updates reads the demo state.</p></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="power"></i>restart</div><div class="card-sub">Two kinds of restart. The process restart drops the dashboard for a moment.</div>' +
      '<div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn demo-act" data-what="Send w restart">Send w restart</button><button class="btn btn-danger demo-act" data-what="Restart process">Restart process</button></div>' +
      '<p class="hint mt">Confirm text in the real bot: “Restart the bot process now? The dashboard drops for a moment.”</p></div>' +
      '<div class="card"><div class="card-label"><i data-lucide="container"></i>docker healthcheck</div><div class="card-sub">Static note. The compose healthcheck reads /api/status.</div>' +
      '<pre class="code">docker inspect --format \x27{{.State.Health.Status}}\x27 owoselfbot</pre>' +
      '<p class="hint mt">In Docker, a process restart exits 1 and the restart policy starts the container again.</p></div>' +
      '</div>';
  }

  /* ---------- Schedule ---------- */
  function pageSchedule() {
    var now = new Date();
    var days = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
    var runningNow = A.filter(function (a) { return a.runningNow; }).length;
    var scheduledNow = A.filter(function (a) { return SCHED[a.name].hours[now.getDay() === 0 ? 6 : now.getDay() - 1][now.getHours()]; }).length;
    var rail = A.map(function (a) {
      var sc = SCHED[a.name];
      var st = !a.enabled ? 'account disabled on the Accounts page' : !sc.enabled ? 'this account is off' : sc.hours[now.getDay() === 0 ? 6 : now.getDay() - 1][now.getHours()] ? (a.runningNow ? 'on now · stops in 3h 12m (demo)' : 'on now') : 'off now · starts in 2h (demo)';
      return '<button type="button" class="acct-row sc-row' + (S.schedAcct === a.name ? ' active' : '') + '" data-acct="' + a.name + '">' + kitty(a, 'sm') +
        '<span class="sw" style="width:12px;height:12px;border-radius:4px;background:' + a.color + ';display:inline-block"></span>' +
        '<span style="flex:1"><span class="acct-name">' + esc(a.discord_name) + '</span><br><span class="acct-sub">' + hoursCount(a.name) + 'h · ' + esc(st) + '</span></span>' +
        '<span class="dot ' + (a.runningNow ? '' : a.online ? 'warn' : 'off') + '"></span></button>';
    }).join('') + '<div class="field mt"><label class="switch"><input type="checkbox" id="sc-enabled"><span class="tr"></span></label> <span class="small">Schedule on for the selected account</span></div>';
    return head('Schedule', 'calendar-clock', 'Weekly active hours per account. Click a cell to toggle it. Drag to paint. This demo saves nothing.', '<span class="pill ok" id="sc-pill">Schedule on</span>') +
      '<div class="stat-grid">' + stat('Accounts', A.length, 'profiles') + stat('Running now', runningNow, 'live processes') + stat('Scheduled now', scheduledNow, 'inside a block') + stat('Hours stored', A.reduce(function (s, a) { return s + hoursCount(a.name); }, 0), 'cells on (demo)') + '</div>' +
      '<div class="layout-wide"><div class="card"><div class="card-head"><div><div class="card-label"><i data-lucide="calendar-clock"></i>schedule</div><div class="card-sub">Editing <b id="sc-editing">' + esc(byName(S.schedAcct).discord_name) + '</b> · <a href="#/config">Settings &gt; Schedule</a></div></div>' +
      '<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"><span class="badge accent" id="sc-clock"></span><button class="btn btn-ghost btn-sm" id="sc-undo" type="button" title="Ctrl+Z undoes">Undo</button><button class="btn btn-ghost btn-sm demo-act" data-what="clear week">Clear week</button><span class="small muted" id="sc-save">saved</span></div></div>' +
      '<p class="hint mb">Swipe sideways to see all 24 hours on a phone.</p><div class="sched-wrap" id="sc-wrap"></div></div>' +
      '<aside class="card"><div class="card-label"><i data-lucide="users"></i>accounts</div><div class="card-sub">Click an account to edit its week.</div>' + rail + '<p class="hint mt">Day switches turn a whole weekday on or off. Per-account switch matches the real page.</p></aside></div>';
  }
  function renderSchedGrid() {
    var wrap = $('#sc-wrap'); if (!wrap) return;
    var sc = SCHED[S.schedAcct];
    var now = new Date(), today = now.getDay() === 0 ? 6 : now.getDay() - 1;
    var names = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
    var html = '<table class="sched-grid"><thead><tr><th class="sched-day">Day</th>';
    for (var h = 0; h < 24; h++) html += '<th class="muted small">' + String(h).padStart(2, '0') + '</th>';
    html += '</tr></thead><tbody>';
    for (var d = 0; d < 7; d++) {
      var onCount = sc.hours[d].filter(Boolean).length;
      var sub = !sc.days[d] ? 'day off' : onCount ? onCount + 'h on' : 'no hours set';
      html += '<tr><td class="sched-day"><label class="switch" style="vertical-align:middle"><input type="checkbox" class="sc-day" data-day="' + d + '"' + (sc.days[d] ? ' checked' : '') + '><span class="tr"></span></label> ' + names[d] + '<br><span class="muted small">' + sub + '</span>' +
        (onCount ? ' <button type="button" class="btn btn-ghost btn-sm sc-clear-day" data-day="' + d + '">Clear</button>' : '') + '</td>';
      for (var hh = 0; hh < 24; hh++) {
        html += '<td><button type="button" class="sched-cell' + (sc.hours[d][hh] ? ' on' : '') + (d === today && hh === now.getHours() ? ' now' : '') + '" data-d="' + d + '" data-h="' + hh + '" aria-label="' + names[d] + ' hour ' + hh + '"></button></td>';
      }
      html += '</tr>';
    }
    html += '</tbody></table>';
    wrap.innerHTML = html;
    var clockEl = $('#sc-clock');
    if (clockEl) clockEl.textContent = names[today] + ' ' + String(now.getHours()).padStart(2, '0') + ':' + String(now.getMinutes()).padStart(2, '0') + ' (demo clock)';
    var en = $('#sc-enabled'); if (en) en.checked = SCHED[S.schedAcct].enabled;
    refreshIcons();
  }
  function schedSetSave(txt) { var el = $('#sc-save'); if (el) el.textContent = txt; }
  function schedPushUndo() { S.schedUndo.push(JSON.stringify(SCHED[S.schedAcct])); if (S.schedUndo.length > 30) S.schedUndo.shift(); }
  function schedChanged() {
    schedSetSave('saving… (demo)');
    setTimeout(function () { schedSetSave('saved (demo only)'); }, 500);
    renderSchedGrid();
  }

  /* ---------- Config ---------- */
  var CFG = {
    'General': [['general.cycle_gap_min_ms', 'Cycle gap minimum (ms)', 'int', 3800], ['general.cycle_gap_max_ms', 'Cycle gap maximum (ms)', 'int', 9200], ['general.extra_chance', 'Extra command chance', 'float', 0.18]],
    'Dashboard': [['dashboard.port', 'Port', 'int', 8080], ['dashboard.session_hours', 'Session length (h)', 'int', 24], ['dashboard.auth_local_bypass', 'Local login bypass', 'bool', true]],
    'Themes': [],
    'Hunting': [['hunting.enabled', 'Hunting enabled', 'bool', true], ['autohunt.enabled', 'Autohunt enabled', 'bool', true], ['autohunt.amount', 'Autohunt amount', 'int', 1000]],
    'Captcha': [['captcha.hcaptcha_enabled', 'hCaptcha solver', 'bool', true], ['captcha.kill_after_secs', 'Exit after unresolved hold (s)', 'int', 590], ['safety.exit_on_captcha', 'Exit on captcha', 'bool', true]],
    'Gems': [['gems.auto_activate', 'Activate missing gems', 'bool', true], ['gems.numbers', 'Required gem numbers', 'text', '1,3,4']],
    'Inventory': [['inventory.crate_interval_secs', 'Crate interval (s)', 'int', 50], ['inventory.open_lootboxes', 'Open lootboxes', 'bool', true]],
    'Checklist': [['checklist.vote_enabled', 'top.gg vote', 'bool', true], ['checklist.vote_browser_fallback', 'Vote browser fallback', 'bool', false]],
    'Quests': [['quests.enabled', 'Auto-quest enabled', 'bool', true], ['quests.reroll_unknown', 'Reroll unknown quests', 'bool', true]],
    'Boss': [['boss.enabled', 'Boss auto-join', 'bool', true], ['boss.channel_id', 'Boss channel ID', 'text', '1412234015578132511']],
    'Giveaway': [['giveaway.enabled', 'Giveaway auto-join', 'bool', true]],
    'Prayer': [['prayer.enabled', 'Prayer streak bot', 'bool', false], ['prayer.channel_id', 'Prayer channel ID', 'text', '']],
    'Events': [['events.enabled', 'Event channel watch', 'bool', true]],
    'Schedule': [['schedule.enabled', 'Weekly schedule', 'bool', true], ['schedule.timezone', 'Timezone', 'text', 'Europe/London']],
    'Humanizer': [['humanizer.enabled', 'Human pacing', 'bool', true], ['humanizer.break_minutes', 'Break length (min)', 'int', 15]],
    'Auto-enhance': [['autoenhance.enabled', 'Auto-enhance', 'bool', false], ['autoenhance.reserve_essence', 'Essence reserve', 'int', 500]],
    'OCR': [['ocr.quest_enabled', 'Quest OCR (local)', 'bool', true]],
    'Economy': [['economy.zoo_sell_enabled', 'Zoo selling', 'bool', true], ['economy.cash_check_cycles', 'Cash check every (cycles)', 'int', 45]],
    'Gambling': [['gambling.enabled', 'Gambling enabled', 'bool', false], ['gambling.dry_run', 'Dry run (default)', 'bool', true], ['gambling.base_bet', 'Base bet', 'int', 100], ['gambling.max_bet', 'Max bet', 'int', 1000], ['gambling.stop_loss', 'Stop loss', 'int', 5000], ['gambling.daily_loss_limit', 'Daily loss limit', 'int', 20000]],
    'Level': [['level.enabled', 'Level tracking', 'bool', true]],
    'Watchdog': [['watchdog.enabled', 'Watchdog', 'bool', true], ['watchdog.stall_minutes', 'Stall limit (min)', 'int', 12]],
    'Safety': [['safety.exit_on_captcha', 'Exit on captcha (read-only)', 'bool', true]],
    'Custom commands': [['commands.enabled', 'Custom commands', 'bool', false]],
    'Analytics': [['analytics.enabled', 'Analytics history', 'bool', true], ['analytics.retention_days', 'Retention (days)', 'int', 90]]
  };
  var CFG_GROUPS = [['Basics', ['General', 'Dashboard', 'Themes']], ['Automation', ['Hunting', 'Captcha', 'Gems', 'Inventory', 'Checklist', 'Quests', 'Boss', 'Giveaway', 'Prayer', 'Events', 'Schedule', 'Humanizer', 'Auto-enhance', 'OCR']], ['Economy', ['Economy', 'Gambling', 'Level']], ['System', ['Watchdog', 'Safety', 'Custom commands', 'Analytics']]];
  function pageConfig() {
    var nav = '<div class="field"><input id="cfg-search" placeholder="Search settings (press /)" aria-label="Search settings"></div>' +
      CFG_GROUPS.map(function (g) {
        return '<div class="card-label mt">' + esc(g[0]) + '</div>' + g[1].map(function (s) {
          return '<button type="button" class="acct-row cfg-sec' + (S.cfgSection === s ? ' active' : '') + '" data-sec="' + esc(s) + '"><span class="acct-name">' + esc(s) + '</span></button>';
        }).join('');
      }).join('');
    return head('Settings', 'settings', 'All bot behaviour settings in one place. Most changes apply on the next cycle. Tokens and account keys live in <a href="#/p/accounts">Secrets</a>, never here.', '') +
      '<div class="layout"><aside class="card"><div class="card-label"><i data-lucide="search"></i>sections</div>' + nav + '</aside><div id="cfg-main"></div></div>';
  }
  function renderConfigMain() {
    var main = $('#cfg-main'); if (!main) return;
    if (S.cfgSection === 'Themes') {
      var themes = [['T3 Stock Blue', 'Default', 'linear-gradient(140deg,#5B84FC,#366FFB 55%,#38BDF8)'], ['Electric Indigo', 'Recommended', 'linear-gradient(140deg,#8F97FF,#6B4EFF 55%,#FF7AB6)'], ['Current Indigo Gray', '', 'linear-gradient(140deg,#8F97FF,#6B4EFF 55%,#44475A)'], ['T3 Flagship Plum', '', 'linear-gradient(140deg,#8F97FF,#6B4EFF 55%,#FF7AB6)'], ['Ocean Cyan', '', 'linear-gradient(140deg,#7DD3FC,#0EA5E9 55%,#2DD4BF)'], ['Ember Sunset', '', 'linear-gradient(140deg,#FB923C,#F97316 55%,#EC4899)']];
      main.innerHTML = '<div class="card"><div class="card-label"><i data-lucide="palette"></i>Themes</div><div class="card-sub">Color only. Layout stays the same, and icons take the theme color. Click a row to apply it. Your choice saves in this browser.</div>' +
        '<div class="grid">' + themes.map(function (t) {
          return '<button type="button" class="theme-row theme-pick" data-theme="' + esc(t[0]) + '"><span class="theme-sw" style="background:' + t[2] + '"></span><span><b>' + esc(t[0]) + '</b>' + (t[1] ? ' <span class="badge accent">' + esc(t[1]) + '</span>' : '') + '<br><span class="muted small">Demo theme. The real page saves it in localStorage.</span></span></button>';
        }).join('') + '</div></div>';
      $$('.theme-pick', main).forEach(function (b) { b.addEventListener('click', function () { toast('Demo theme applied: ' + b.dataset.theme + ' (this browser only).', 'ok'); }); });
      refreshIcons(); return;
    }
    var fields = CFG[S.cfgSection] || [];
    var body = fields.map(function (f) {
      var ctl;
      if (f[2] === 'bool') ctl = '<label class="switch"><input type="checkbox" class="cfg-in" ' + (f[3] ? 'checked' : '') + '><span class="tr"></span></label> <span class="small">' + (f[3] ? 'On' : 'Off') + '</span>';
      else if (f[2] === 'int' || f[2] === 'float') ctl = '<input class="cfg-in" type="number" step="any" value="' + f[3] + '">';
      else ctl = '<input class="cfg-in" type="text" value="' + esc(f[3]) + '">';
      var badge = S.cfgSection === 'Safety' ? ' <span class="badge">read-only</span>' : '';
      return '<div class="field"><label>' + esc(f[1]) + badge + '</label>' + ctl + '<div class="hint"><code>' + esc(f[0]) + '</code> (demo value)</div></div>';
    }).join('');
    if (S.cfgSection === 'Schedule') body += '<div class="card-sub">Daily window and weekly grid live on the <a href="#/p/schedule">Schedule</a> page.</div>';
    var linkRows = { 'Giveaway': '#/p/giveaway', 'Gambling': '#/p/gambling', 'Watchdog': '#/p/watchdog', 'Analytics': '#/p/analytics', 'Schedule': '#/p/schedule' };
    if (linkRows[S.cfgSection]) body += '<p class="small"><a href="' + linkRows[S.cfgSection] + '">Open ' + esc(S.cfgSection === 'Schedule' ? 'the schedule grid' : S.cfgSection) + '</a></p>';
    main.innerHTML = '<div class="card"><div class="card-label"><i data-lucide="settings-2"></i>' + esc(S.cfgSection) + '</div><div class="card-sub">Demo values. Editing marks the form dirty. Save resets the flag. Nothing is written.</div>' +
      body +
      '<div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;border-top:1px solid var(--hairline);padding-top:14px">' +
      '<button class="btn btn-primary" id="cfg-save" disabled>Save changes</button><span class="small muted" id="cfg-state">No unsaved changes</span>' +
      '<button class="btn btn-danger" id="cfg-reset">Reset all defaults</button><span class="hint">Ctrl+S saves (demo).</span></div></div>';
    $$('.cfg-in', main).forEach(function (i) {
      i.addEventListener('input', function () {
        S.cfgDirty = true;
        var b = $('#cfg-save'); if (b) b.disabled = false;
        var st = $('#cfg-state'); if (st) st.textContent = '• unsaved changes';
      });
    });
    var save = $('#cfg-save');
    if (save) save.addEventListener('click', function () {
      S.cfgDirty = false; save.disabled = true;
      var st = $('#cfg-state'); if (st) st.textContent = 'No unsaved changes';
      toast('Demo settings saved (in this page only).', 'ok');
    });
    var reset = $('#cfg-reset');
    if (reset) reset.addEventListener('click', function () { demoToast('Reset all defaults'); renderConfigMain(); });
    refreshIcons();
  }

  /* ---------- Welcome ---------- */
  function pageWelcome() {
    var dots = '<div class="wizard-dots">' + [1, 2, 3].map(function (i) { return '<span class="' + (S.welcomeStep >= i ? 'on' : '') + '"></span>'; }).join('') + '</div>';
    var body;
    if (S.welcomeStep === 1) {
      body = '<div class="card center-card" style="max-width:560px"><div class="card-label">Step 1 of 2</div><h1 class="page-title" style="margin-top:8px">Discord token</h1>' +
        '<p class="page-sub">One sign-in checks the token. The token is not saved until you finish. This demo accepts any non-empty token and sends nothing.</p>' +
        '<div class="field"><label for="wc-token">Token</label><input id="wc-token" type="password" placeholder="Paste the Discord token" autocomplete="off"></div>' +
        '<p class="small" id="wc-err" style="color:var(--red)"></p>' +
        '<button class="btn btn-primary" id="wc-check">Check token</button></div>';
    } else if (S.welcomeStep === 2) {
      body = '<div class="card center-card" style="max-width:560px"><div class="card-label">Step 2 of 2</div><h1 class="page-title" style="margin-top:8px">Server and channel</h1>' +
        '<p class="page-sub">Pick a channel where OwO answers. Demo servers and channels only.</p>' +
        '<div class="field"><label for="wc-search">Search</label><input id="wc-search" placeholder="Filter servers and channels"></div>' +
        '<div class="field"><label for="wc-server">Server</label><select id="wc-server"><option value="">Kitty Kingdom (12)</option><option value="">OwO Lounge (48)</option></select></div>' +
        '<div class="field"><label for="wc-channel">Channel</label><select id="wc-channel"><option value="">grind-general</option><option value="">grind-2</option><option value="">grind-3</option></select></div>' +
        '<details class="mb"><summary class="small" style="cursor:pointer">Enter a channel ID instead</summary><div class="field mt"><label for="wc-chanid">Channel ID</label><input id="wc-chanid" placeholder="17 to 20 digits"></div></details>' +
        '<div style="display:flex;gap:8px"><button class="btn btn-ghost" id="wc-back">Back</button><button class="btn btn-primary" id="wc-finish">Finish and start</button></div></div>';
    } else if (S.welcomeStep === 3) {
      body = '<div class="card center-card" style="max-width:560px"><div class="card-label">Starting</div><h1 class="page-title" style="margin-top:8px">Connecting to Discord</h1>' +
        '<p class="page-sub" id="wc-starting">The login passed. Waiting for the bot to come online... <span id="wc-elapsed">0</span>s elapsed (demo)</p>' +
        '<button class="btn" id="wc-retry" style="display:none">Retry</button></div>';
    } else {
      body = '<div class="card center-card" style="max-width:560px"><div class="card-label">Setup</div><h1 class="page-title" style="margin-top:8px">The bot is configured</h1>' +
        '<p class="page-sub">zelamus · channel #grind-general (demo)</p>' +
        '<div style="display:flex;gap:8px;flex-wrap:wrap"><a class="btn btn-ghost" href="#/p/accounts">Accounts</a><a class="btn btn-ghost" href="#/p/accounts">Secrets</a><a class="btn btn-ghost" href="#/config">Settings</a></div>' +
        '<div class="card mt"><div class="card-label"><i data-lucide="activity"></i>Status</div><p class="small mt">Bot online (demo). The account and channel are saved in this demo page only.</p>' +
        '<p class="hint">To change the account, stop the bot on Maintenance, then clear the token on Secrets and reload this page.</p>' +
        '<div style="display:flex;gap:8px;margin-top:10px"><a class="btn btn-primary" href="#/">Open the dashboard</a><a class="btn" href="#/p/maintenance">Maintenance</a></div></div></div>';
    }
    return '<div class="center-card" style="max-width:560px;margin-top:2vh"><div class="card-label">First run</div><h1 class="page-title" style="margin-top:8px;font-size:1.9rem">Connect your account</h1>' +
      '<p class="page-sub">The site is already running. The bot starts as soon as the token and the channel are ready.</p>' + dots + '</div>' + body;
  }

  /* ---------- Login ---------- */
  function pageLogin() {
    return '<div class="card center-card"><div class="card-label"><i data-lucide="lock"></i>sign in</div>' +
      '<h1 class="page-title" style="margin:10px 0 4px;font-size:1.3rem">NoctOwo · sign in</h1>' +
      '<p class="page-sub" style="margin-bottom:14px">Demo login. Any password works. Nothing is checked.</p>' +
      '<form id="login-form"><div class="field"><label for="lg-pass">Password</label><input id="lg-pass" type="password" autocomplete="current-password" required autofocus placeholder="demo password"></div>' +
      '<p class="small" id="login-error" style="color:var(--red);min-height:1.2em"></p>' +
      '<button class="btn btn-primary" style="width:100%;justify-content:center" type="submit">Sign in</button></form>' +
      '<p class="hint mt">The real page sets an HttpOnly session cookie. Failed logins lock the IP after 5 tries.</p>' +
      '<p class="small mt"><a href="#/">Back to the demo overview</a></p></div>';
  }

  /* ---------- bind helpers ---------- */
  function bindDemoActs(root) {
    $$('.demo-act', root).forEach(function (b) {
      b.addEventListener('click', function () { demoToast(b.dataset.what || 'that action'); });
    });
  }
  function bindOverview(app, a) {
    $$('.acct-row[data-sel]', app.parentNode).forEach(function (b) {
      b.addEventListener('click', function () { S.sel = b.dataset.sel; render(currentRoute()); });
    });
    bindDemoActs(document);
    $$('.ev-chip').forEach(function (c) {
      c.addEventListener('click', function () { S.evFilter = c.dataset.kind; render(currentRoute()); });
    });
    var send = $('#ov-cap-send');
    if (send) send.addEventListener('click', function () {
      var v = ($('#ov-cap-input') || {}).value || '';
      $('#ov-cap-input') && $('#ov-cap-input').value;
      if (v.trim().toLowerCase() === 'meow') {
        S.captchaPending = false;
        var z5 = byName('zelamus5'); z5.captcha.detected = false; z5.state = 'running'; z5.hunting = true;
        toast('Demo: answer accepted. zelamus5 resumed. The real bot waits for OwO proof.', 'ok');
        render(currentRoute());
      } else { S.captchaTried++; toast('Demo: wrong answer. Hint: meow', 'error'); }
    });
    var resume = $('#ov-cap-resume');
    if (resume) resume.addEventListener('click', function () {
      S.captchaPending = false; var z5 = byName('zelamus5'); z5.captcha.detected = false; z5.state = 'running';
      toast('Demo: resumed by admin force. The real bot needs proof or a force.', 'warn'); render(currentRoute());
    });
    var cmd = $('#ov-cmd-send');
    if (cmd) cmd.addEventListener('click', function () {
      var v = (($('#ov-cmd') || {}).value || '').trim();
      if (!v) { toast('Demo: type a command first.', 'warn'); return; }
      demoToast('command “' + v.slice(0, 60) + '”');
    });
  }

  function bindPage(route) {
    if (route === '/' || route === '') {
      if (S.sel === 'all') bindOverview($('#app'), null);
      else bindOverview($('#app'), byName(S.sel));
      return;
    }
    bindDemoActs(document);
    if (route === '/p/accounts') {
      var f = $('#acct-form');
      if (f) f.addEventListener('submit', function (e) { e.preventDefault(); toast('Demo only: account was not saved. The real page writes accounts.json after the token check passes.', 'warn'); });
    }
    if (route === '/p/analytics') {
      $$('.an-row').forEach(function (b) { b.addEventListener('click', function () { S.analytics = b.dataset.acct; render(route); }); });
      var win = $('#an-window');
      if (win) win.addEventListener('change', function () { S.analyticsHours = win.value; toast('Demo window: last ' + win.options[win.selectedIndex].text.toLowerCase() + '.', 'ok'); render(route); });
      var fl = $('#an-flush');
      if (fl) fl.addEventListener('click', function () { toast('Demo: buffer flushed (nothing was buffered).', 'ok'); });
    }
    if (route === '/p/captcha') {
      $$('.cap-period').forEach(function (b) { b.addEventListener('click', function () { S.captchaPeriod = b.dataset.p; render(route); }); });
      var send = $('#cap-send');
      if (send) send.addEventListener('click', function () {
        var v = (($('#cap-answer') || {}).value || '').trim().toLowerCase();
        if (v === 'meow') {
          S.captchaPending = false; var z5 = byName('zelamus5'); z5.captcha.detected = false; z5.state = 'running';
          toast('Demo: captcha solved. zelamus5 resumed.', 'ok'); render(route);
        } else { S.captchaTried++; toast('Demo: wrong answer. Hint: meow', 'error'); var st = $('#cap-status'); if (st) st.textContent = 'Answers tried: ' + (1 + S.captchaTried); }
      });
      var res = $('#cap-resume');
      if (res) res.addEventListener('click', function () { S.captchaPending = false; var z5 = byName('zelamus5'); z5.captcha.detected = false; toast('Demo: resumed by admin force.', 'warn'); render(route); });
    }
    if (route === '/p/gambling') {
      var run = $('#gam-run');
      if (run) run.addEventListener('click', function () {
        var g = S.gambling;
        g.bets++;
        var win = (g.bets * 37) % 10 < 4;
        if (win) { g.wins++; g.net += g.nextBet; g.sessionNet += g.nextBet; g.streak = g.streak > 0 ? g.streak + 1 : 1; g.best = Math.max(g.best, g.streak); }
        else { g.losses++; g.net -= g.nextBet; g.sessionNet -= g.nextBet; g.streak = g.streak < 0 ? g.streak - 1 : -1; g.worst = Math.min(g.worst, g.streak); }
        if (g.sessionNet < -20000) g.stop = 'armed (demo)';
        var resEl = $('#gam-result');
        if (resEl) resEl.textContent = 'dry run: ws ' + num(g.nextBet) + ' → ' + (win ? 'win' : 'loss') + ' (not sent)';
        toast('Demo dry run: ws ' + num(g.nextBet) + ' → ' + (win ? 'win' : 'loss') + '. Nothing was sent.', win ? 'ok' : 'warn');
        render(route);
        var r2 = $('#gam-result'); if (r2) r2.textContent = 'dry run: ws ' + num(g.nextBet) + ' → ' + (win ? 'win' : 'loss') + ' (not sent)';
      });
      var rst = $('#gam-reset');
      if (rst) rst.addEventListener('click', function () {
        S.gambling.sessionNet = 0; S.gambling.streak = 0;
        toast('Demo: session counter reset.', 'ok'); render(route);
      });
    }
    if (route === '/p/giveaway') {
      var chk = $('#gw-check');
      if (chk) chk.addEventListener('click', function () {
        chk.textContent = 'Checking…';
        setTimeout(function () { S.giveawayChecked = true; toast('Demo: 2 of 2 channel(s) resolved.', 'ok'); render(route); }, 450);
      });
    }
    if (route === '/p/logs') {
      renderLogs();
      ['lg-level', 'lg-search', 'lg-count'].forEach(function (id) {
        var el = document.getElementById(id);
        if (el) el.addEventListener('input', renderLogs);
      });
      var auto = $('#lg-auto');
      if (auto) auto.addEventListener('change', function () {
        S.logsAuto = auto.checked;
        var b = $('#logs-badge'); if (b) { b.textContent = auto.checked ? 'auto' : 'paused'; b.className = 'badge ' + (auto.checked ? 'ok' : 'warn'); }
        toast('Demo: auto refresh ' + (auto.checked ? 'on' : 'paused') + '.', 'ok');
      });
      var rf = $('#lg-refresh');
      if (rf) rf.addEventListener('click', function () { renderLogs(); toast('Demo: log buffer re-read (48 lines).', 'ok'); });
      var cp = $('#lg-copy');
      if (cp) cp.addEventListener('click', function () {
        var text = logLines().map(function (l) { return l.level + ' ' + l.name + ': ' + l.text; }).join('\n');
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(function () { toast('Demo: log lines copied.', 'ok'); }, function () { toast('Demo: copy was blocked by the browser.', 'error'); });
        else toast('Demo: clipboard is not available here.', 'warn');
      });
    }
    if (route === '/p/watchdog') {
      var wc = $('#wd-check');
      if (wc) wc.addEventListener('click', function () {
        var r = $('#wd-result'); if (r) r.textContent = 'check done: ok (demo, 0.1s)';
        ['wd-last', 'wd-last2'].forEach(function (id) { var el = document.getElementById(id); if (el) el.textContent = 'just now'; });
        toast('Demo watchdog check: ok. No restart was sent.', 'ok');
      });
    }
    if (route === '/p/maintenance') {
      var mc = $('#mt-check');
      if (mc) mc.addEventListener('click', function () {
        var n = $('#mt-note'); if (n) n.textContent = 'Local read: demo-1.0.0 · Remote read: demo-1.0.0 · Last error: none.';
        toast('Demo: already up to date. Nothing was fetched.', 'ok');
      });
    }
    if (route === '/p/schedule') {
      renderSchedGrid();
      var en = $('#sc-enabled');
      if (en) en.addEventListener('change', function () { schedPushUndo(); SCHED[S.schedAcct].enabled = en.checked; schedChanged(); var p = $('#sc-pill'); if (p) p.textContent = en.checked ? 'Schedule on' : 'Schedule off'; });
      $$('.sc-row').forEach(function (b) { b.addEventListener('click', function () { S.schedAcct = b.dataset.acct; S.schedUndo = []; render(route); }); });
      var wrap = $('#sc-wrap');
      if (wrap) {
        var painting = null;
        wrap.addEventListener('mousedown', function (e) {
          var c = e.target.closest('.sched-cell'); if (!c) return;
          schedPushUndo();
          var sc = SCHED[S.schedAcct]; var d = +c.dataset.d, h = +c.dataset.h;
          painting = !sc.hours[d][h];
          sc.hours[d][h] = painting; schedChanged();
        });
        wrap.addEventListener('mouseover', function (e) {
          if (painting === null) return;
          var c = e.target.closest('.sched-cell'); if (!c) return;
          var sc = SCHED[S.schedAcct]; sc.hours[+c.dataset.d][+c.dataset.h] = painting;
          c.classList.toggle('on', painting);
        });
        document.addEventListener('mouseup', function () {
          if (painting !== null) { painting = null; schedChanged(); }
        }, { once: false });
        wrap.addEventListener('change', function (e) {
          var t = e.target;
          if (t.classList.contains('sc-day')) { schedPushUndo(); var sc = SCHED[S.schedAcct]; sc.days[+t.dataset.day] = t.checked; schedChanged(); }
        });
        wrap.addEventListener('click', function (e) {
          var cd = e.target.closest('.sc-clear-day');
          if (cd) { schedPushUndo(); SCHED[S.schedAcct].hours[+cd.dataset.day] = new Array(24).fill(false); schedChanged(); }
        });
      }
      var undo = $('#sc-undo');
      if (undo) undo.addEventListener('click', doUndo);
      document.addEventListener('keydown', function (e) {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && currentRoute() === '/p/schedule') { e.preventDefault(); doUndo(); }
      });
    }
    if (route === '/config') {
      renderConfigMain();
      $$('.cfg-sec').forEach(function (b) { b.addEventListener('click', function () { S.cfgSection = b.dataset.sec; S.cfgDirty = false; render(route); }); });
      var srch = $('#cfg-search');
      if (srch) srch.addEventListener('input', function () {
        var q = srch.value.toLowerCase();
        $$('.cfg-sec').forEach(function (b) { b.style.display = !q || b.dataset.sec.toLowerCase().indexOf(q) >= 0 ? '' : 'none'; });
      });
      document.addEventListener('keydown', function (e) {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's' && currentRoute() === '/config') {
          e.preventDefault(); var sv = $('#cfg-save'); if (sv && !sv.disabled) sv.click();
        }
      });
    }
    if (route === '/welcome') bindWelcome();
    if (route === '/login') {
      var lf = $('#login-form');
      if (lf) lf.addEventListener('submit', function (e) {
        e.preventDefault();
        var p = ($('#lg-pass') || {}).value || '';
        var err = $('#login-error');
        if (!p) { if (err) err.textContent = 'wrong password, 4 attempt(s) left (demo)'; return; }
        toast('Demo sign-in accepted. No cookie was set.', 'ok');
        location.hash = '#/';
      });
    }
  }
  function doUndo() {
    if (!S.schedUndo.length) { toast('Demo: nothing to undo.', 'warn'); return; }
    SCHED[S.schedAcct] = JSON.parse(S.schedUndo.pop());
    schedChanged(); toast('Demo: undone.', 'ok');
  }
  function bindWelcome() {
    var chk = $('#wc-check');
    if (chk) chk.addEventListener('click', function () {
      var v = (($('#wc-token') || {}).value || '').trim();
      var err = $('#wc-err');
      if (!v) { if (err) err.textContent = 'Paste a token first. This demo checks nothing.';
        toast('Demo: token field is empty.', 'error'); return; }
      chk.textContent = 'Checking...';
      setTimeout(function () { S.welcomeStep = 2; render('/welcome'); }, 450);
    });
    var back = $('#wc-back');
    if (back) back.addEventListener('click', function () { S.welcomeStep = 1; render('/welcome'); });
    var fin = $('#wc-finish');
    if (fin) fin.addEventListener('click', function () {
      S.welcomeStep = 3; render('/welcome');
      var n = 0;
      S.welcomeTimer = setInterval(function () {
        n++; var el = $('#wc-elapsed'); if (el) el.textContent = n;
        if (n >= 2) {
          clearInterval(S.welcomeTimer); S.welcomeTimer = null;
          S.welcomeStep = 4; render('/welcome');
          toast('Demo setup finished. No account was connected.', 'ok');
        }
      }, 900);
    });
    var srch = $('#wc-search');
    if (srch) srch.addEventListener('input', function () {
      var q = srch.value.toLowerCase();
      $$('#wc-server option, #wc-channel option').forEach(function (o) {
        o.hidden = q && o.textContent.toLowerCase().indexOf(q) < 0;
      });
    });
  }

  /* ---------- router ---------- */
  var ROUTES = {
    '/': function () { return S.sel === 'all' ? overviewAll() : overviewOne(byName(S.sel)); },
    '/p/accounts': pageAccounts,
    '/p/analytics': pageAnalytics,
    '/p/captcha': pageCaptcha,
    '/p/gambling': pageGambling,
    '/p/giveaway': pageGiveaway,
    '/p/logs': pageLogs,
    '/p/watchdog': pageWatchdog,
    '/p/maintenance': pageMaintenance,
    '/p/schedule': pageSchedule,
    '/config': pageConfig,
    '/welcome': pageWelcome,
    '/login': pageLogin
  };
  function currentRoute() {
    var h = (location.hash || '#/').slice(1);
    if (!h || h === '/') return '/';
    return h;
  }
  function render(route) {
    if (S.welcomeTimer && route !== '/welcome') { clearInterval(S.welcomeTimer); S.welcomeTimer = null; }
    var fn = ROUTES[route] || ROUTES['/'];
    buildNav(route);
    document.getElementById('app').innerHTML = fn();
    refreshIcons();
    bindPage(route);
    refreshIcons();
  }
  function tickFooter() {
    var a = A[0];
    var fc = $('#foot-cycle'); if (fc) fc.textContent = num(a.cycles);
    var fu = $('#foot-uptime'); if (fu) fu.textContent = Math.floor(a.startedMinsAgo / 60) + 'h ' + (a.startedMinsAgo % 60) + 'm';
    var fa = $('#foot-age'); if (fa) fa.textContent = ago(S.lastTick).replace(' ago', '');
  }
  function tick() {
    S.lastTick = Date.now();
    A.forEach(function (a) {
      if (a.online && !a.captcha.detected) {
        a.cycles += 1;
        a.cash += Math.round(a.cashPerHour / 720);
        if (a.history.length) a.history[a.history.length - 1].balance = a.cash;
      }
    });
    tickFooter();
    if (!document.hidden && (currentRoute() === '/' )) render('/');
  }
  window.addEventListener('hashchange', function () { render(currentRoute()); });
  render(currentRoute());
  tickFooter();
  setInterval(tick, 5000);
})();
