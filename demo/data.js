/* demo/data.js — artificial data for the NoctOwo GitHub Pages demo.
   Shapes, names, and formats mirror the real bot (reverse-engineered from
   main.py, cogs/autoquest.py, cogs/bossbattle.py, cogs/quest_ocr.py, and a
   live 10-minute run snapshot). No real account, token, balance, or
   Discord user id appears in this file.
   Usernames are zelamus, zelamus2, ... zelamus5. Profile pictures are
   cute kitten photos in assets/kittens/. */
(function () {
  'use strict';

  function hist(base, seed, n) {
    var out = [], v = base, x = seed;
    for (var i = 0; i < n; i++) {
      x = (x * 1103515245 + 12345) % 2147483648;
      v = Math.round(v + ((x % 4200) - 2100));
      if (v < 1000) v = 1000;
      out.push({ ts: Date.now() - (n - i) * 3600000, balance: v });
    }
    return out;
  }

  /* Real checklist labels, in order (cogs/quest_ocr.py). */
  var CHECKLIST_LABELS = [
    'Claim your daily', 'Claim a vote', 'Send a cookie', 'Claim a quest',
    'Use 3 Boss Tickets', 'Find 3 Lootboxes', 'Find 3 Weapon Crates'
  ];
  function checklist(pairs) {
    return CHECKLIST_LABELS.map(function (label, i) {
      var p = pairs[i] || [0, 1];
      return { label: label, current: p[0], total: p[1], done: p[0] >= p[1] };
    });
  }

  /* Real quest texts from the code and its test fixtures. Rewards are
     {amount, icon} pills. Icon hues: orange/red/green/purple/blue/gray. */
  function quests(a) {
    var sets = [
      [
        { kind: 'action_received', text: 'Receive an action from a friend', progress: '0 / 3', current: 0, target: 3, done: false, rewards: [{ amount: 101, icon: 'purple' }, { amount: 11, icon: 'orange' }] },
        { kind: 'hunt_passive', text: 'Manually hunt', progress: 'COMPLETED', current: 0, target: 0, done: true, rewards: [{ amount: 303, icon: 'purple' }, { amount: 33, icon: 'orange' }] }
      ],
      [
        { kind: 'hunt_passive', text: 'Manually hunt', progress: '25 / 25', current: 25, target: 25, done: true, rewards: [{ amount: 180, icon: 'purple' }] },
        { kind: 'xp', text: 'Gain 100 XP', progress: '64 / 100', current: 64, target: 100, done: false, rewards: [{ amount: 120, icon: 'blue' }, { amount: 9, icon: 'orange' }] },
        { kind: 'cookie', text: 'Send a cookie', progress: '0 / 1', current: 0, target: 1, done: false, rewards: [{ amount: 60, icon: 'gray' }] }
      ],
      [
        { kind: 'action_received', text: 'Receive an action', progress: '1 / 3', current: 1, target: 3, done: false, rewards: [{ amount: 100, icon: 'purple' }, { amount: 11, icon: 'orange' }] },
        { kind: 'unknown', text: 'Battle with a friend', progress: '0 / 10', current: 0, target: 10, done: false, rewards: [{ amount: 90, icon: 'orange' }] },
        { kind: 'xp', text: 'Gain experience from hunting', progress: '1,204 / 5,000', current: 1204, target: 5000, done: false, rewards: [{ amount: 300, icon: 'purple' }, { amount: 33, icon: 'orange' }] }
      ],
      [
        { kind: 'hunt_passive', text: 'Hunt manually', progress: '12 / 20', current: 12, target: 20, done: false, rewards: [{ amount: 110, icon: 'purple' }] },
        { kind: 'action_give', text: 'Send an action', progress: '0 / 2', current: 0, target: 2, done: false, rewards: [{ amount: 70, icon: 'green' }] },
        { kind: 'prayer', text: 'Receive prayers', progress: '1 / 3', current: 1, target: 3, done: false, rewards: [{ amount: 100, icon: 'purple' }, { amount: 11, icon: 'orange' }] }
      ],
      [
        { kind: 'battle_passive', text: 'Battle manually', progress: '7 / 30', current: 7, target: 30, done: false, rewards: [{ amount: 140, icon: 'purple' }, { amount: 13, icon: 'orange' }] },
        { kind: 'curse', text: 'Curse 3 people', progress: '1 / 3', current: 1, target: 3, done: false, rewards: [{ amount: 85, icon: 'red' }] }
      ]
    ];
    return sets[a] || sets[0];
  }

  /* Event texts use the real templates from main.py. */
  function events(a) {
    var who = a ? 'zelamus' + (a + 1) : 'zelamus';
    var cashes = [221469, 178920, 96410, 58730, 31280];
    var rows = [
      ['cash', 'ok', '💰 Cash balance: ' + cashes[a] + ' cowoncy'],
      ['autohunt', 'info', '🤖 Autohunt already running — waiting 3h 12m'],
      ['gem', 'ok', 'gem 1, 3, 4 · 3/3 on'],
      ['flootbox', 'info', 'lootbox opened'],
      ['quest', 'ok', 'quest done: Say owo'],
      ['boss', 'info', 'boss battle joined (ticket used)'],
      ['zoo', 'ok', '🦁 Zoo sell: +96,300 cowoncy'],
      ['system', 'info', '🟢 Bot online — ' + who],
      ['quest', 'ok', 'top.gg vote recorded.'],
      ['system', 'info', 'Channel event ended']
    ];
    return rows.map(function (r, i) {
      return { kind: r[0], priority: r[1], text: r[2], ts: Date.now() - (i + 1) * 640000, meta: { account: who } };
    });
  }

/* Real inventory kinds from a live winv capture. Pictures are the OwO
     Discord emoji images for each item, saved under assets/items/.
     box (lootbox) and essence had quantity 0 in the capture, so the real
     bot excludes them. crate = weapon crates, bcrate = basic crates (id 99). */
  var REAL_ITEMS = [
    { name: 'aedge', id: 126, qty: 1, img: 'assets/items/aedge.png' },
    { name: 'ascept', id: 113, qty: 1, img: 'assets/items/ascept.png' },
    { name: 'awand', id: 109, qty: 3, img: 'assets/items/awand.png' },
    { name: 'bcrate', id: 99, qty: 86, img: 'assets/items/bcrate.png' },
    { name: 'bgaz', id: 128, qty: 1, img: 'assets/items/bgaz.png' },
    { name: 'bhstaff', id: 125, qty: 5, img: 'assets/items/bhstaff.png' },
    { name: 'bow', id: 103, qty: 1, img: 'assets/items/bow.png' },
    { name: 'cclaw', id: 129, qty: 3, img: 'assets/items/cclaw.png' },
    { name: 'cgem1', id: 51, qty: 1, img: 'assets/items/cgem1.png' },
    { name: 'cgem3', id: 65, qty: 19, img: 'assets/items/cgem3.png' },
    { name: 'crate', id: 100, qty: 147, img: 'assets/items/crate.png' },
    { name: 'cring', id: 1, qty: 1, img: 'assets/items/cring.png' },
    { name: 'cstaff', id: 123, qty: 8, img: 'assets/items/cstaff.png' },
    { name: 'cstar', id: 79, qty: 3, img: 'assets/items/cstar.png' },
    { name: 'egem1', id: 54, qty: 1, img: 'assets/items/egem1.png' },
    { name: 'estaff', id: 111, qty: 1, img: 'assets/items/estaff.png' },
    { name: 'fstaff', id: 110, qty: 2, img: 'assets/items/fstaff.png' },
    { name: 'gaxe', id: 115, qty: 3, img: 'assets/items/gaxe.png' },
    { name: 'greatsword', id: 101, qty: 4, img: 'assets/items/greatsword.png' },
    { name: 'healstaff', id: 102, qty: 4, img: 'assets/items/healstaff.png' },
    { name: 'lgem1', id: 56, qty: 1, img: 'assets/items/lgem1.gif' },
    { name: 'orb', id: 106, qty: 3, img: 'assets/items/orb.png' },
    { name: 'pdagger', id: 108, qty: 5, img: 'assets/items/pdagger.png' },
    { name: 'pstaff', id: 119, qty: 7, img: 'assets/items/pstaff.png' },
    { name: 'rgem3', id: 67, qty: 1, img: 'assets/items/rgem3.png' },
    { name: 'rstaff', id: 114, qty: 3, img: 'assets/items/rstaff.png' },
    { name: 'shield', id: 105, qty: 1, img: 'assets/items/shield.png' },
    { name: 'sstaff', id: 112, qty: 1, img: 'assets/items/sstaff.png' },
    { name: 'stithe', id: 124, qty: 4, img: 'assets/items/stithe.png' },
    { name: 'sythe', id: 117, qty: 4, img: 'assets/items/sythe.png' },
    { name: 'ugem3', id: 66, qty: 6, img: 'assets/items/ugem3.png' },
    { name: 'vampstaff', id: 107, qty: 1, img: 'assets/items/vampstaff.png' },
    { name: 'vban', id: 116, qty: 5, img: 'assets/items/vban.png' },
    { name: 'woundb', id: 127, qty: 3, img: 'assets/items/woundb.png' }
  ];
  function invVariant(dropEvery, qtyDiv) {
    return REAL_ITEMS.filter(function (it, i) { return i % dropEvery !== 0; }).map(function (it) {
      return { name: it.name, label: it.name, qty: Math.max(1, Math.round(it.qty / qtyDiv)), icon: 'package', img: it.img };
    });
  }
  var INVENTORY = REAL_ITEMS.map(function (it) { return { name: it.name, label: it.name, qty: it.qty, icon: 'package', img: it.img }; });
  var INVENTORY_2 = invVariant(3, 2);
  var INVENTORY_3 = invVariant(4, 3);
  var INVENTORY_5 = invVariant(5, 4);

  function huntbot(level, essence, traits) {
    return { level: level, essence: essence, traits: traits };
  }

  window.DEMO = {
    version: 'demo-1.0.0',
    commit: 'a1b2c3d',
    branch: 'main',
    behind: 0,
    checklistLabels: CHECKLIST_LABELS,
    accounts: [
      {
        name: 'zelamus', kitty: 'assets/kittens/zelamus.jpg', color: '#366FFB',
        discord_name: 'zelamus', discord_id: '100000000000000001',
        channel_id: '120000000000000001', channel: 'owo', port: 8080,
        state: 'running', online: true, hunting: true, is_self: true,
        enabled: true, note: 'main account', pid: 12041, exit_code: null,
        cash: 221469, cycles: 18442, topggVote: 'voted', startedMinsAgo: 60 * 26 + 14,
        cashPerHour: 12480, lootboxes: 0, crates: 147, zooTotal: 842300,
        lastZoo: 96300, lastZooCycle: 18310, questsDone: 3,
        activeGems: [1, 3], requiredGems: [1, 3, 4],
        starActive: false, starMode: false, bossTickets: 3,
        autohuntRunning: true, autohuntRemaining: '3h 12m',
        cycleShare: 31, huntbot: huntbot(0, 0, {}),
        scheduleActive: true, weekEnabled: true, runningNow: true,
        wclResetSecs: 48550, lootWcl: 1, cratesWcl: 0,
        payoutPerHour: 12480, estHunts: 25,
        captcha: { detected: false }, inventory: INVENTORY, quests: quests(0),
        checklist: checklist([[0, 1], [1, 1], [0, 1], [0, 1], [0, 3], [2, 3], [0, 3]]),
        events: events(0), history: hist(218500, 42, 48)
      },
      {
        name: 'zelamus2', kitty: 'assets/kittens/zelamus2.jpg', color: '#4ADE80',
        discord_name: 'zelamus2', discord_id: '100000000000000002',
        channel_id: '120000000000000002', channel: 'owo-2', port: 8081,
        state: 'running', online: true, hunting: true, is_self: false,
        enabled: true, note: 'second account', pid: 12087, exit_code: null,
        cash: 178920, cycles: 15903, startedMinsAgo: 60 * 21 + 3,
        cashPerHour: 9130, lootboxes: 3, crates: 5, zooTotal: 517800,
        lastZoo: 41200, lastZooCycle: 15780, questsDone: 2,
        activeGems: [1, 3], requiredGems: [1, 3, 4],
        starActive: false, starMode: false, bossTickets: 3,
        autohuntRunning: true, autohuntRemaining: '5h 48m',
        cycleShare: 27, huntbot: huntbot(5, 640, { efficiency: 2, duration: 1, cost: 3, gain: 4, exp: 1, radar: 0 }),
        scheduleActive: true, weekEnabled: true, runningNow: true,
        wclResetSecs: 5 * 3600 + 42 * 60, lootWcl: 2, cratesWcl: 3,
        payoutPerHour: 9130, estHunts: 25,
        captcha: { detected: false }, inventory: INVENTORY_2, quests: quests(1),
        checklist: checklist([[1, 1], [0, 1], [1, 1], [0, 1], [0, 3], [2, 3], [3, 3]]),
        events: events(1), history: hist(172000, 7, 48)
      },
      {
        name: 'zelamus3', kitty: 'assets/kittens/zelamus3.jpg', color: '#FFB900',
        discord_name: 'zelamus3', discord_id: '100000000000000003',
        channel_id: '120000000000000003', channel: 'owo-3', port: 8082,
        state: 'running', online: true, hunting: false, is_self: false,
        enabled: true, note: 'weekend account', pid: 12130, exit_code: null,
        cash: 96410, cycles: 9775, startedMinsAgo: 60 * 9 + 51,
        cashPerHour: 5210, lootboxes: 11, crates: 1, zooTotal: 203150,
        lastZoo: 0, lastZooCycle: null, questsDone: 1,
        activeGems: [1, 3, 4], requiredGems: [1, 3, 4],
        starActive: false, starMode: true, bossTickets: 1,
        autohuntRunning: false, autohuntRemaining: 'idle',
        cycleShare: 17, huntbot: huntbot(4, 210, { efficiency: 1, duration: 1, cost: 2, gain: 3, exp: 0, radar: 0 }),
        scheduleActive: false, weekEnabled: true, runningNow: false,
        wclResetSecs: 5 * 3600 + 42 * 60, lootWcl: 3, cratesWcl: 1,
        payoutPerHour: 5210, estHunts: 0,
        captcha: { detected: false }, inventory: INVENTORY_3, quests: quests(2),
        checklist: checklist([[0, 1], [1, 1], [0, 1], [1, 1], [2, 3], [3, 3], [1, 3]]),
        events: events(2), history: hist(93000, 99, 48)
      },
      {
        name: 'zelamus4', kitty: 'assets/kittens/zelamus4.jpg', color: '#FF7AB6',
        discord_name: 'zelamus4', discord_id: '100000000000000004',
        channel_id: '120000000000000004', channel: 'owo-4', port: 8083,
        state: 'stopped', online: false, hunting: false, is_self: false,
        enabled: true, note: 'schedule off at night', pid: null, exit_code: 0,
        cash: 58730, cycles: 6208, startedMinsAgo: 0,
        cashPerHour: 0, lootboxes: 0, crates: 0, zooTotal: 88900,
        lastZoo: 18800, lastZooCycle: 6102, questsDone: 2,
        activeGems: [], requiredGems: [1, 3, 4],
        starActive: false, starMode: false, bossTickets: 0,
        autohuntRunning: false, autohuntRemaining: 'idle',
        cycleShare: 11, huntbot: huntbot(2, 45, { efficiency: 0, duration: 0, cost: 1, gain: 1, exp: 0, radar: 0 }),
        scheduleActive: false, weekEnabled: false, runningNow: false,
        wclResetSecs: 5 * 3600 + 42 * 60, lootWcl: 0, cratesWcl: 0,
        payoutPerHour: 0, estHunts: 0,
        captcha: { detected: false }, inventory: [], quests: quests(3),
        checklist: checklist([[0, 1], [0, 1], [0, 1], [0, 1], [0, 3], [0, 3], [0, 3]]),
        events: events(3), history: hist(57500, 1234, 48)
      },
      {
        name: 'zelamus5', kitty: 'assets/kittens/zelamus5.jpg', color: '#A78BFA',
        discord_name: 'zelamus5', discord_id: '100000000000000005',
        channel_id: '120000000000000005', channel: 'owo-5', port: 8084,
        state: 'captcha', online: true, hunting: false, is_self: false,
        enabled: true, note: 'needs a human check', pid: 12202, exit_code: null,
        cash: 31280, cycles: 3315, startedMinsAgo: 60 * 4 + 22,
        cashPerHour: 0, lootboxes: 4, crates: 2, zooTotal: 34200,
        lastZoo: 0, lastZooCycle: null, questsDone: 0,
        activeGems: [3], requiredGems: [1, 3, 4],
        starActive: false, starMode: false, bossTickets: 3,
        autohuntRunning: true, autohuntRemaining: 'paused (captcha)',
        cycleShare: 6, huntbot: huntbot(1, 12, { efficiency: 0, duration: 0, cost: 0, gain: 1, exp: 0, radar: 0 }),
        scheduleActive: true, weekEnabled: true, runningNow: true,
        wclResetSecs: 5 * 3600 + 42 * 60, lootWcl: 1, cratesWcl: 2,
        payoutPerHour: 0, estHunts: 50,
        captcha: { detected: true, kind: 'letterword', letters: 5, tried: 1, wrong: 0 },
        inventory: INVENTORY_5, quests: quests(4),
        checklist: checklist([[0, 1], [0, 1], [0, 1], [0, 1], [0, 3], [1, 3], [2, 3]]),
        events: events(4), history: hist(30400, 555, 48)
      }
    ]
  };
})();
