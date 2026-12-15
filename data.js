/* demo/data.js — artificial data for the NoctOwo GitHub Pages demo.
   No real account, token, balance, or message appears in this file.
   Usernames are zelamus, zelamus2, ... zelamus5. Profile pictures are
   cute kitten photos in assets/kittens/. */
(function () {
  'use strict';

  function hist(base, seed, n) {
    var out = [], v = base, x = seed;
    for (var i = 0; i < n; i++) {
      x = (x * 1103515245 + 12345) % 2147483648;
      v = Math.round(v + ((x % 2400) - 900));
      out.push({ ts: Date.now() - (n - i) * 3600000, balance: v });
    }
    return out;
  }

  var INVENTORY = [
    { name: 'lootbox', label: 'Lootbox', qty: 14, icon: 'package' },
    { name: 'bcrate', label: 'Basic crate', qty: 9, icon: 'box' },
    { name: 'essence', label: 'Essence', qty: 3210, icon: 'sparkles' },
    { name: 'gem', label: 'Gem', qty: 6, icon: 'gem' },
    { name: 'coin', label: 'Cowoncy bag', qty: 3, icon: 'coins' },
    { name: 'potion', label: 'Potion', qty: 11, icon: 'flask-conical' }
  ];

  function quests(a) {
    var sets = [
      [
        { kind: 'gamble', text: 'Gamble 25 times (ws / wcf)', progress: '17 / 25', done: false, reward: '50,000' },
        { kind: 'owo', text: 'Use owo 10 times', progress: '10 / 10', done: true, reward: '25,000' },
        { kind: 'xp', text: 'Gain 5,000 XP from hunting', progress: '3,420 / 5,000', done: false, reward: '40,000' }
      ],
      [
        { kind: 'curse', text: 'Curse 3 people', progress: '2 / 3', done: false, reward: '30,000' },
        { kind: 'battle_passive', text: 'Win 8 battles while hunting', progress: '8 / 8', done: true, reward: '35,000' },
        { kind: 'action_give', text: 'Hug a friend (w hug)', progress: '0 / 1', done: false, reward: '10,000' }
      ],
      [
        { kind: 'hunt_passive', text: 'Hunt 40 times', progress: '40 / 40', done: true, reward: '45,000' },
        { kind: 'prayer', text: 'Pray 5 times', progress: '3 / 5', done: false, reward: '15,000' },
        { kind: 'defeat_bosses', text: 'Defeat 2 guild bosses', progress: '1 / 2', done: false, reward: '60,000' }
      ],
      [
        { kind: 'cookie', text: 'Give a cookie 4 times', progress: '4 / 4', done: true, reward: '20,000' },
        { kind: 'xp', text: 'Gain 8,000 XP from hunting', progress: '1,105 / 8,000', done: false, reward: '55,000' }
      ],
      [
        { kind: 'gamble', text: 'Gamble 10 times (ws / wcf)', progress: '4 / 10', done: false, reward: '25,000' },
        { kind: 'action_received', text: 'Receive 2 pats', progress: '1 / 2', done: false, reward: '12,000' }
      ]
    ];
    return sets[a] || sets[0];
  }

  function events(a) {
    var rows = [
      ['cash', 'ok', 'cash check: 12,483,920 cowoncy (+84,120)'],
      ['autohunt', 'info', 'autohunt running, 3h 12m left'],
      ['gem', 'ok', 'all required gems active'],
      ['flootbox', 'info', 'opened 2 lootboxes: 18,400 cowoncy'],
      ['quest', 'ok', 'quest claimed: Use owo 10 times (+25,000)'],
      ['boss', 'info', 'boss ticket used, 2 left today'],
      ['zoo', 'ok', 'zoo sold for 96,300 cowoncy'],
      ['system', 'warn', 'gem slot 3 will expire in 2h']
    ];
    return rows.map(function (r, i) {
      return { kind: r[0], priority: r[1], text: r[2], ts: Date.now() - (i + 1) * 640000, meta: { account: 'zelamus' + (a ? a + 1 : '') } };
    });
  }

  window.DEMO = {
    version: 'demo-1.0.0',
    commit: 'a1b2c3d',
    branch: 'main',
    behind: 0,
    accounts: [
      {
        name: 'zelamus', kitty: 'assets/kittens/zelamus.jpg', color: '#366FFB',
        discord_name: 'zelamus', discord_id: '100000000000000001',
        channel_id: '120000000000000001', channel: 'owo-grind', port: 8080,
        state: 'running', online: true, hunting: true, is_self: true,
        enabled: true, note: 'main account', pid: 12041, exit_code: null,
        cash: 12483920, cycles: 18442, startedMinsAgo: 60 * 26 + 14,
        cashPerHour: 182400, lootboxes: 14, crates: 9, zooTotal: 842300,
        lastZoo: 96300, lastZooCycle: 18310, questsDone: 3,
        activeGems: [1, 2, 3, 4, 5, 6], requiredGems: [1, 2, 3, 4, 5, 6],
        starActive: true, starMode: false, bossTickets: 2,
        autohuntRunning: true, autohuntRemaining: '3h 12m',
        cycleShare: 31, huntbotLevel: 62, essence: 3210,
        scheduleActive: true, weekEnabled: true, runningNow: true,
        wclResetSecs: 5 * 3600 + 42 * 60, lootWcl: 7, cratesWcl: 4,
        payoutPerHour: 182400, estHunts: 48,
        captcha: { detected: false }, inventory: INVENTORY, quests: quests(0),
        events: events(0), history: hist(12100000, 42, 48)
      },
      {
        name: 'zelamus2', kitty: 'assets/kittens/zelamus2.jpg', color: '#4ADE80',
        discord_name: 'zelamus2', discord_id: '100000000000000002',
        channel_id: '120000000000000002', channel: 'owo-grind-2', port: 8081,
        state: 'running', online: true, hunting: true, is_self: false,
        enabled: true, note: 'second account', pid: 12087, exit_code: null,
        cash: 8934120, cycles: 15903, startedMinsAgo: 60 * 21 + 3,
        cashPerHour: 141200, lootboxes: 3, crates: 21, zooTotal: 517800,
        lastZoo: 41200, lastZooCycle: 15780, questsDone: 2,
        activeGems: [1, 2, 4, 5], requiredGems: [1, 2, 3, 4, 5],
        starActive: false, starMode: false, bossTickets: 3,
        autohuntRunning: true, autohuntRemaining: '5h 48m',
        cycleShare: 27, huntbotLevel: 54, essence: 1980,
        scheduleActive: true, weekEnabled: true, runningNow: true,
        wclResetSecs: 5 * 3600 + 42 * 60, lootWcl: 5, cratesWcl: 9,
        payoutPerHour: 141200, estHunts: 39,
        captcha: { detected: false }, inventory: INVENTORY, quests: quests(1),
        events: events(1), history: hist(8700000, 7, 48)
      },
      {
        name: 'zelamus3', kitty: 'assets/kittens/zelamus3.jpg', color: '#FFB900',
        discord_name: 'zelamus3', discord_id: '100000000000000003',
        channel_id: '120000000000000003', channel: 'owo-grind-3', port: 8082,
        state: 'running', online: true, hunting: false, is_self: false,
        enabled: true, note: 'weekend account', pid: 12130, exit_code: null,
        cash: 5211060, cycles: 9775, startedMinsAgo: 60 * 9 + 51,
        cashPerHour: 88400, lootboxes: 22, crates: 2, zooTotal: 203150,
        lastZoo: 0, lastZooCycle: null, questsDone: 1,
        activeGems: [1, 2, 3, 4, 5], requiredGems: [1, 2, 3, 4, 5],
        starActive: false, starMode: true, bossTickets: 1,
        autohuntRunning: false, autohuntRemaining: 'idle',
        cycleShare: 17, huntbotLevel: 47, essence: 640,
        scheduleActive: false, weekEnabled: true, runningNow: false,
        wclResetSecs: 5 * 3600 + 42 * 60, lootWcl: 11, cratesWcl: 1,
        payoutPerHour: 88400, estHunts: 22,
        captcha: { detected: false }, inventory: INVENTORY, quests: quests(2),
        events: events(2), history: hist(5050000, 99, 48)
      },
      {
        name: 'zelamus4', kitty: 'assets/kittens/zelamus4.jpg', color: '#FF7AB6',
        discord_name: 'zelamus4', discord_id: '100000000000000004',
        channel_id: '120000000000000004', channel: 'owo-grind-4', port: 8083,
        state: 'stopped', online: false, hunting: false, is_self: false,
        enabled: true, note: 'schedule off at night', pid: null, exit_code: 0,
        cash: 3104820, cycles: 6208, startedMinsAgo: 0,
        cashPerHour: 0, lootboxes: 0, crates: 0, zooTotal: 88900,
        lastZoo: 18800, lastZooCycle: 6102, questsDone: 2,
        activeGems: [], requiredGems: [1, 2, 3, 4, 5],
        starActive: false, starMode: false, bossTickets: 0,
        autohuntRunning: false, autohuntRemaining: 'idle',
        cycleShare: 11, huntbotLevel: 39, essence: 210,
        scheduleActive: false, weekEnabled: false, runningNow: false,
        wclResetSecs: 5 * 3600 + 42 * 60, lootWcl: 0, cratesWcl: 0,
        payoutPerHour: 0, estHunts: 0,
        captcha: { detected: false }, inventory: [], quests: quests(3),
        events: events(3), history: hist(3050000, 1234, 48)
      },
      {
        name: 'zelamus5', kitty: 'assets/kittens/zelamus5.jpg', color: '#A78BFA',
        discord_name: 'zelamus5', discord_id: '100000000000000005',
        channel_id: '120000000000000005', channel: 'owo-grind-5', port: 8084,
        state: 'captcha', online: true, hunting: false, is_self: false,
        enabled: true, note: 'needs a human check', pid: 12202, exit_code: null,
        cash: 1876400, cycles: 3315, startedMinsAgo: 60 * 4 + 22,
        cashPerHour: 0, lootboxes: 6, crates: 4, zooTotal: 34200,
        lastZoo: 0, lastZooCycle: null, questsDone: 0,
        activeGems: [1, 2, 3, 4], requiredGems: [1, 2, 3, 4, 5],
        starActive: false, starMode: false, bossTickets: 3,
        autohuntRunning: false, autohuntRemaining: 'paused (captcha)',
        cycleShare: 6, huntbotLevel: 28, essence: 90,
        scheduleActive: true, weekEnabled: true, runningNow: true,
        wclResetSecs: 5 * 3600 + 42 * 60, lootWcl: 2, cratesWcl: 2,
        payoutPerHour: 0, estHunts: 9,
        captcha: { detected: true, kind: 'letterword', letters: 5, tried: 1, wrong: 0 },
        inventory: INVENTORY, quests: quests(4),
        events: events(4), history: hist(1810000, 555, 48)
      }
    ]
  };
})();
