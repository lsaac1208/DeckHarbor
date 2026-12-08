const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function harness() {
  const cache = new Map();
  const intervals = new Map();
  const timeouts = [];
  const calls = [];
  let nextId = 0;
  const api = {
    downloadPoll: async () => ({ status: 'success', data: {} }),
    downloadPause: async () => ({ status: 'error', message: 'RPC unavailable' }),
    downloadCancel: async () => ({ status: 'error', message: 'RPC unavailable' }),
    getSettings: async () => ({ data: { auto_delete_after_install: true } }),
    deleteArchive: async payload => calls.push(['delete', payload]),
    importApplied: async payload => { calls.push(['import', payload]); return { status: 'success' }; },
  };
  const window = { dispatchEvent: event => calls.push(['event', event.type]) };
  function load(file) {
    if (cache.has(file)) return cache.get(file);
    const exports = {};
    cache.set(file, exports);
    const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file + '.ts'), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText;
    vm.runInNewContext(code, {
      exports, window, console, CustomEvent: class { constructor(type) { this.type = type; } },
      require: name => name === 'react' ? { useState: value => [value, () => {}], useEffect() {} }
        : name === '@decky/api' ? { toaster: { toast: payload => calls.push(['toast', payload]) } }
        : name === './api' ? api : name === './romImport' ? {} : load(name.replace('./', '')),
      setInterval: fn => { const id = ++nextId; intervals.set(id, fn); return id; },
      clearInterval: id => intervals.delete(id),
      setTimeout: fn => { timeouts.push(fn); return timeouts.length; },
      clearTimeout: () => {},
    }, { filename: file });
    return exports;
  }
  return { load, api, intervals, timeouts, calls, window };
}

test('download completion waits for extraction and import; failures remain failures', () => {
  const { load } = harness();
  const { downloadFailed, downloadSucceeded } = load('downloadState');
  for (const extract_status of [undefined, 'queued', 'running', 'complete']) {
    assert.equal(downloadSucceeded({ status: 'complete', game_id: 'game', extract_status }), false);
  }
  assert.equal(downloadSucceeded({ status: 'complete', game_id: 'game', extract_status: 'complete', import_status: 'complete' }), true);
  for (const failed of [{ status: 'failed' }, { status: 'complete', extract_status: 'failed' }, { status: 'complete', import_status: 'failed' }]) {
    assert.equal(downloadFailed(failed), true);
    assert.equal(downloadSucceeded(failed), false);
  }
});

test('queue keeps more than five tasks and preserves artwork on partial updates', () => {
  const store = harness().load('downloadStore');
  for (let i = 0; i < 8; i++) store.upsertDownload({ task_id: String(i), status: 'downloading' }, 'cover');
  store.upsertDownload({ task_id: '0', status: 'paused' });
  assert.equal(store.getDownloadQueue().length, 8);
  assert.equal(store.getDownloadQueue().find(t => t.task_id === '0').cover_url, 'cover');
});

test('failed pause or cancellation preserves the queue and polling', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  const store = h.load('downloadStore');
  store.upsertDownload({ task_id: 't', status: 'downloading' });
  poller.addTask('t');
  await poller.pauseTask('t');
  await poller.cancelTask('t');
  assert.equal(h.intervals.size, 1);
  assert.equal(store.getDownloadQueue().length, 1);
  assert.equal(h.calls.filter(c => c[0] === 'toast').length, 2);
});

test('failed installation stops polling but preserves the archive and error', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  h.api.downloadPoll = async () => ({ status: 'success', data: { task_id: 't', status: 'complete', game_id: 'game', extract_status: 'failed', file_path: '/tmp/game.zip' } });
  poller.addTask('t');
  await [...h.intervals.values()][0]();
  assert.equal(h.intervals.size, 0);
  assert.equal(h.load('downloadStore').getDownloadQueue().length, 1);
  assert.equal(h.calls.filter(c => c[0] === 'delete').length, 0);
});

test('concurrent polling ticks share one request and stopped results are ignored', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  let resolve, count = 0;
  h.api.downloadPoll = () => { count++; return new Promise(r => resolve = r); };
  poller.addTask('t');
  const tick = [...h.intervals.values()][0];
  const pending = tick();
  await tick();
  assert.equal(count, 1);
  poller.destroy();
  resolve({ status: 'success', data: { task_id: 't', status: 'downloading' } });
  await pending;
  assert.equal(h.load('downloadStore').getDownloadQueue().length, 0);
});

test('missing Steam API reports failed import instead of acknowledging success', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  await poller._createShortcutAndFinish({ task_id: 't', steam_exe: '/game.exe' });
  assert.equal(h.calls.filter(c => c[0] === 'import').length, 1);
  assert.ok(h.calls.find(c => c[0] === 'import')[1].error);
});

test('library combines search, platform, favorites and recent filters without mutating records', () => {
  const { selectLibraryGames, formatPlaytime } = harness().load('libraryModel');
  const games = [
    { game_id: 'one', title: 'Alpha', platform: 'ps1', favorite: true, running: false, last_played: 20, playtime_seconds: 90 },
    { game_id: 'two', title: 'Beta', platform: 'pc', favorite: false, running: true, last_played: 10, playtime_seconds: 200 },
    { game_id: 'three', title: 'Gamma', platform: 'ps1', favorite: false, running: false, last_played: 0, playtime_seconds: 0 },
    { game_id: 'ps1_emulator', title: 'Emulator', last_played: 99 },
  ];
  const ids = (...args) => Array.from(selectLibraryGames(games, ...args), g => g.game_id);
  assert.deepEqual(ids(' ALP ', 'favorites', 'ps1', 'recent'), ['one']);
  assert.deepEqual(ids('', 'recent', 'all', 'recent'), ['two', 'one']);
  assert.deepEqual(ids('', 'running', 'ps1', 'title'), []);
  assert.deepEqual(ids('', 'all', 'all', 'playtime'), ['two', 'one', 'three']);
  assert.equal(games[0].game_id, 'one');
  assert.equal(formatPlaytime(0), '尚未记录');
  assert.equal(formatPlaytime(59), '不足 1 分钟');
  assert.equal(formatPlaytime(3661), '1 小时 1 分钟');
});

const shortcut = { game_id: 'local_ps1_game', title: 'Game', executable: '/emu/app', start_dir: '/emu', launch_options: '/game.rom', appid: 0, token: 'pending' };

test('ROM imports reuse valid Steam shortcuts and commit before returning', async () => {
  const h = harness(); let added = 0; const commits = [];
  h.window.SteamClient = { Apps: { AddShortcut: async () => { added++; return 88; } } };
  h.window.appStore = { GetAppOverviewByAppID: () => ({ m_gameid: 'existing' }) };
  h.api.libraryCommitImport = async payload => { commits.push(payload); return { status: 'success', data: { ok: true } }; };
  assert.equal(await h.load('steamLaunch').ensureShortcut({ ...shortcut, appid: -1 }), 0xffffffff);
  assert.equal(added, 0); assert.equal(commits[0].appid, 0xffffffff);
});

test('concurrent import clicks create and commit only one shortcut', async () => {
  const h = harness(); let adds = 0, commits = 0, resolve;
  h.window.SteamClient = { Apps: { AddShortcut: () => { adds++; return new Promise(r => resolve = r); } } };
  h.api.libraryCommitImport = async () => { commits++; return { status: 'success', data: { ok: true } }; };
  const api = h.load('steamLaunch');
  const first = api.ensureShortcut(shortcut); const second = api.ensureShortcut(shortcut);
  resolve(-2);
  assert.deepEqual(await Promise.all([first, second]), [0xfffffffe, 0xfffffffe]);
  assert.equal(adds, 1); assert.equal(commits, 1);
});

test('failed backend commit rolls back Steam shortcut and allows retry', async () => {
  const h = harness(); let removed = 0, adds = 0;
  h.window.SteamClient = { Apps: { AddShortcut: async () => { adds++; return 123; }, RemoveShortcut: async id => removed = id } };
  h.api.libraryCommitImport = async () => ({ status: 'error', message: 'disk full' });
  const api = h.load('steamLaunch');
  await assert.rejects(api.ensureShortcut(shortcut), /disk full/);
  assert.equal(removed, 123);
  h.api.libraryCommitImport = async () => ({ status: 'success', data: { ok: true } });
  assert.equal(await api.ensureShortcut(shortcut), 123); assert.equal(adds, 2);
});

test('missing shortcut is recreated and saved through library link', async () => {
  const h = harness(); let linked;
  h.window.appStore = { GetAppOverviewByAppID: () => undefined };
  h.window.SteamClient = { Apps: { AddShortcut: async () => -3 } };
  h.api.libraryLinkShortcut = async payload => { linked = payload; return { status: 'success', data: { ok: true } }; };
  assert.equal(await h.load('steamLaunch').ensureShortcut({ ...shortcut, token: undefined, appid: 44 }), 0xfffffffd);
  assert.equal(linked.game_id, shortcut.game_id); assert.equal(linked.appid, 0xfffffffd);
});

test('launch uses non-Steam GameID before the Steam overview is available', async () => {
  const h = harness(); let launched;
  h.window.SteamClient = { Apps: { RunGame: async id => launched = id } };
  await h.load('steamLaunch').runShortcut(0x80000001);
  assert.equal(launched, ((0x80000001n << 32n) | 0x02000000n).toString());
  delete h.window.SteamClient;
  await assert.rejects(h.load('steamLaunch').runShortcut(1), /Steam/);
});

test('external catalog actions accept HTTPS source pages and never executable URLs', () => {
  const exports = {};
  const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/externalCatalog.ts'), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  vm.runInNewContext(code, { exports, URL });
  const url = action_url => exports.externalGameUrl({ acquisition: 'external', action_url });
  assert.equal(url('https://flathub.org/apps/game'), 'https://flathub.org/apps/game');
  for (const invalid of ['javascript:alert(1)', 'file:///etc/passwd', 'https://user:pass@example.com/', 'not a URL', 'http://example.com/']) assert.equal(url(invalid), '');
  assert.equal(exports.externalGameUrl({ action_url: 'https://flathub.org/' }), '');
});

test('polling stops after repeated failures instead of retrying forever', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  h.api.downloadPoll = async () => { throw new Error('offline'); };
  poller.addTask('t');
  const tick = [...h.intervals.values()][0];
  for (let i = 0; i < 8; i++) await tick();
  assert.equal(h.intervals.size, 0);
  assert.equal(h.calls.filter(c => c[0] === 'toast').length, 1);
});

test('queued unchanged download backs off polling cadence instead of failing early', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  const store = h.load('downloadStore');
  let polls = 0;
  h.api.downloadPoll = async () => {
    polls += 1;
    if (polls >= 15) {
      return { status: 'success', data: { task_id: 't', status: 'complete', extract_status: 'complete', import_status: 'complete', game_id: 'g' } };
    }
    return { status: 'success', data: { task_id: 't', status: 'downloading', completed: 0, progress: 0, speed: 0, game_id: 'g' } };
  };
  poller.addTask('t');
  const tick = [...h.intervals.values()][0];
  for (let i = 0; i < 35 && h.intervals.size; i++) await tick();
  assert.equal(h.intervals.size, 0);
  assert.equal(polls, 15);
  assert.equal(store.getDownloadQueue()[0].status, 'complete');
});

test('stopIfIdle clears idle polling and keeps an active download', () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  const store = h.load('downloadStore');
  store.upsertDownload({ task_id: 'done', status: 'complete', game_id: 'g', extract_status: 'complete', import_status: 'complete' });
  store.upsertDownload({ task_id: 'live', status: 'downloading' });
  poller.addTask('done');
  poller.addTask('live');
  assert.equal(h.intervals.size, 2);
  poller.stopIfIdle();
  assert.equal(h.intervals.size, 1);
});

function libraryHarness(options = {}) {
  const counts = { after: 0, replace: 0, installed: 0, settings: 0 };
  const settings = options.settings || { show_freedeck_library_entry: true, library_tab_merge: true };
  const stored = options.storage || new Map();
  const localStorage = {
    getItem: key => stored.has(key) ? stored.get(key) : null,
    setItem: (key, value) => stored.set(key, String(value)),
    removeItem: key => stored.delete(key),
  };
  const intervals = new Map();
  const timeouts = new Map();
  let nextId = 0;
  const removed = [];
  const patches = [];
  function target() {
    const listeners = new Map();
    return {
      listeners,
      addEventListener(type, fn) {
        const list = listeners.get(type) || [];
        list.push(fn);
        listeners.set(type, list);
      },
      removeEventListener(type, fn) {
        listeners.set(type, (listeners.get(type) || []).filter(entry => entry !== fn));
      },
      dispatchEvent(event) {
        for (const fn of [...(listeners.get(event.type) || [])]) fn(event);
      },
    };
  }
  const window = target();
  const document = target();
  document.hidden = false;
  document.visibilityState = 'visible';
  window.SP_REACT = {
    __SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED: {
      ReactCurrentDispatcher: { current: { useMemo: fn => fn(), useEffect() {} } },
    },
  };
  const react = { createElement: () => ({ type: 'node' }) };
  react.default = react;
  const api = {
    getSettings: async () => { counts.settings++; return { status: 'success', data: { ...settings } }; },
    setSettings: async patch => { Object.assign(settings, patch); return { status: 'success', data: { ...settings } }; },
    installedShortcutAppIds: async () => { counts.installed++; return { status: 'success', data: { appids: [1] } }; },
    logFrontendDiag: async () => ({ status: 'success' }),
  };
  const ui = {
    afterPatch(object, property, handler) {
      if (options.failPatch) throw new Error(String(options.failPatch));
      counts.after++;
      const original = object[property];
      const wrapped = function (...args) {
        const ret = typeof original === 'function' ? original.apply(this, args) : original;
        return handler.call(this, args, ret);
      };
      wrapped.unpatch = () => { object[property] = original; };
      object[property] = wrapped;
      return { unpatch() { object[property] = original; this.hasUnpatched = true; }, hasUnpatched: false, object, property };
    },
    replacePatch(object, property, handler) {
      counts.replace++;
      const original = object[property];
      object[property] = function (...args) { return handler.call(this, args); };
      return { unpatch() { object[property] = original; this.hasUnpatched = true; }, hasUnpatched: false, object, property };
    },
    wrapReactType() {},
    findInReactTree: () => ({ type: function TabAppGrid() { return null; } }),
    gamepadTabbedPageClasses: { TabCount: 'tab-count' },
  };
  const deckyApi = {
    routerHook: {
      addPatch(path, fn) { patches.push({ path, fn }); },
      removePatch(path, fn) { removed.push([path, fn]); },
    },
  };
  const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/libraryTabs.ts'), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(code, {
    exports, window, document, console, localStorage,
    require: name => name === 'react' ? react
      : name === '@decky/api' ? deckyApi
      : name === '@decky/ui' ? ui
      : name === './api' ? api
      : name === './QuickAccessEntry' ? { default: function QuickAccessEntry() {} }
      : (() => { throw new Error('unexpected require ' + name); })(),
    setInterval: (fn, delay) => { const id = ++nextId; intervals.set(id, { fn, delay }); return id; },
    clearInterval: id => intervals.delete(id),
    setTimeout: (fn, delay) => { const id = ++nextId; timeouts.set(id, { fn, delay }); return id; },
    clearTimeout: id => timeouts.delete(id),
  }, { filename: 'libraryTabs.ts' });
  return { tabs: exports, counts, intervals, timeouts, patches, removed, window, document, settings, storage: stored };
}

test('library tabs refresh on startup, visibility and install events without a 10s poll', () => {
  const h = libraryHarness();
  h.tabs.startLibraryTabManager();
  assert.equal(h.counts.installed, 1);
  assert.equal(h.intervals.size, 1);
  assert.ok([...h.intervals.values()].every(timer => timer.delay >= 60000));
  h.document.hidden = true;
  h.document.visibilityState = 'hidden';
  h.document.dispatchEvent({ type: 'visibilitychange' });
  assert.equal(h.intervals.size, 0);
  const beforeVisible = h.counts.installed;
  h.document.hidden = false;
  h.document.visibilityState = 'visible';
  h.document.dispatchEvent({ type: 'visibilitychange' });
  assert.ok(h.counts.installed > beforeVisible);
  assert.equal(h.intervals.size, 1);
  const beforeInstall = h.counts.installed;
  h.window.dispatchEvent({ type: 'newfreedeck-installed-changed' });
  assert.ok(h.counts.installed > beforeInstall);
  h.tabs.stopLibraryTabManager();
  assert.equal(h.intervals.size, 0);
  assert.equal(h.timeouts.size, 0);
  const frozen = h.counts.installed;
  h.window.dispatchEvent({ type: 'newfreedeck-installed-changed' });
  h.document.dispatchEvent({ type: 'visibilitychange' });
  assert.equal(h.counts.installed, frozen);
  assert.equal(h.window.listeners.get('newfreedeck-installed-changed').length, 0);
  assert.equal(h.document.listeners.get('visibilitychange').length, 0);
});

test('library route patch does not stack and stop unpatches it', () => {
  const h = libraryHarness();
  const memoComponent = { type() {
    const current = h.window.SP_REACT.__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED.ReactCurrentDispatcher.current;
    return current.useMemo(() => [[
      { id: 'AllGames', title: 'All', content: { type() {} }, footer: {} },
      { id: 'Installed', title: 'Installed', content: {}, footer: {} },
      { id: 'DesktopApps', title: 'Desktop', content: {}, footer: {} },
    ], null], []);
  } };
  function level2() { return { type: memoComponent }; }
  function level1() { return { type: level2 }; }
  const children = { type: level1 };
  h.tabs.startLibraryTabManager();
  const route = h.patches[0].fn;
  route({ path: '/library', children });
  route({ path: '/library', children });
  assert.equal(h.counts.after, 1);
  const ret1 = children.type();
  const ret2 = ret1.type();
  ret2.type.type();
  ret2.type.type();
  assert.equal(h.counts.replace, 1);
  assert.equal(h.timeouts.size, 1);
  h.tabs.stopLibraryTabManager();
  assert.equal(h.timeouts.size, 0);
  assert.equal(h.removed.length, 1);
  assert.equal(h.counts.replace, 1);
});

async function flush() {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
}

test('i18n resolves explicit settings, Steam, and navigator locales', async () => {
  const settings = { ui_language: 'auto' };
  const listeners = new Map();
  const window = {
    addEventListener(type, fn) {
      const list = listeners.get(type) || [];
      list.push(fn);
      listeners.set(type, list);
    },
    removeEventListener(type, fn) {
      listeners.set(type, (listeners.get(type) || []).filter(entry => entry !== fn));
    },
    dispatchEvent(event) {
      for (const fn of [...(listeners.get(event.type) || [])]) fn(event);
    },
  };
  const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/i18n.ts'), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(code, {
    exports, window, console,
    require: name => name === 'react' ? { useState: value => [value, () => {}], useEffect() {} }
      : name === './api' ? { getSettings: async () => ({ status: 'success', data: { ...settings } }) }
      : (() => { throw new Error('unexpected require ' + name); })(),
  }, { filename: 'i18n.ts' });
  const { resolveLocale, refreshLocale, bindI18nToSettings, getLocale, t } = exports;
  assert.equal(resolveLocale('en'), 'en');
  assert.equal(resolveLocale('zh-CN'), 'zh-CN');
  assert.equal(resolveLocale('EN'), 'en');
  assert.equal(resolveLocale('zh-TW'), 'zh-CN');
  assert.equal(resolveLocale('schinese'), 'zh-CN');
  assert.equal(resolveLocale('fr-FR'), 'en');
  assert.equal(resolveLocale('auto', { steam: 'schinese', language: 'en-US' }), 'zh-CN');
  assert.equal(resolveLocale('auto', { steam: 'tchinese' }), 'zh-CN');
  assert.equal(resolveLocale('auto', { language: 'zh-HK' }), 'zh-CN');
  assert.equal(resolveLocale('auto', { language: 'en-US' }), 'en');
  assert.equal(resolveLocale('auto', { language: 'ja-JP' }), 'en');
  assert.equal(resolveLocale('auto', {}), 'zh-CN');
  assert.equal(resolveLocale('en', { language: 'zh-CN' }), 'en');
  settings.ui_language = 'en';
  await refreshLocale();
  assert.equal(getLocale(), 'en');
  assert.equal(t('common.cancel'), 'Cancel');
  assert.equal(t('playtime.hours', { hours: 1, minutes: 1 }), '1 h 1 min');
  let updates = 0;
  const off = bindI18nToSettings(() => { updates += 1; });
  settings.ui_language = 'zh-CN';
  window.dispatchEvent({ type: 'newfreedeck-settings-changed', detail: { ui_language: 'zh-CN' } });
  await flush();
  assert.equal(getLocale(), 'zh-CN');
  assert.equal(t('playtime.none'), '尚未记录');
  assert.equal(updates, 1);
  off();
  window.dispatchEvent({ type: 'newfreedeck-settings-changed', detail: { ui_language: 'en' } });
  await flush();
  assert.equal(updates, 1);
  assert.equal(getLocale(), 'zh-CN');
});

test('toolbox helpers format storage, filter roms, and gate verified updates', () => {
  const model = harness().load('toolboxModel');
  assert.equal(model.formatBytes(0), '0 B');
  assert.equal(model.formatBytes(-4), '0 B');
  assert.equal(model.formatBytes(1536), '1.5 KB');
  assert.equal(model.diskUsedRatio(100, 40), 0.6);
  assert.equal(model.diskUsedRatio(0, 10), 0);
  assert.equal(model.diskUsedRatio(100, 250), 0);
  assert.equal(model.orphanHasSaves({ has_saves: true }), true);
  assert.equal(model.orphanHasSaves({ has_saves: false }), false);
  assert.deepEqual(model.unimportedRoms([
    { path: 'a', already_imported: true },
    { path: 'b', already_imported: false },
    { path: 'c' },
  ]).map(rom => rom.path), ['b', 'c']);
  assert.equal([...model.toggleSelected(['a'], 'b')].join(','), 'a,b');
  assert.equal([...model.toggleSelected(['a', 'b'], 'a')].join(','), 'b');
  assert.deepEqual(JSON.parse(JSON.stringify(model.summarizeImports([{ ok: true }, { ok: false }, { ok: true }]))), { ok: 2, fail: 1 });
  assert.equal(model.updateReady({ has_update: true, asset_url: 'https://example/a', sha256_url: 'https://example/a.sha256', latest_version: '0.5.1' }), true);
  assert.equal(model.updateReady({ has_update: true, asset_url: 'https://example/a', sha256_url: '', latest_version: '0.5.1' }), false);
  assert.equal(model.updateReady({ has_update: false, asset_url: 'https://example/a', sha256_url: 'https://example/a.sha256', latest_version: '0.5.1' }), false);
  assert.equal(model.STORAGE_CLEAN_TARGETS.coverCache, 'cover_cache');
  assert.equal(model.STORAGE_CLEAN_TARGETS.logs, 'logs');
  assert.equal(model.STORAGE_CLEAN_TARGETS.orphanedShadercache, 'orphaned_shadercache');
  assert.equal(model.STORAGE_CLEAN_TARGETS.orphanedCompatdata, 'orphaned_compatdata');
  assert.equal(model.APP_VERSION, '0.5.2');
  const api = fs.readFileSync(path.join(__dirname, '../src/api.ts'), 'utf8');
  assert.match(api, /export const toolboxRepairCovers = callable/);
  assert.match(api, /toolbox_repair_covers/);
  const i18n = fs.readFileSync(path.join(__dirname, '../src/i18n.ts'), 'utf8');
  for (const key of ['library.repairCovers', 'library.repairingCovers', 'library.repairCoversDone', 'toolbox.repairCovers']) {
    assert.equal((i18n.match(new RegExp(`"${key}":`, 'g')) || []).length, 2, key);
  }
});

test('library tab merge trips on patch errors, persists, and resets only when turned back on', async () => {
  const h = libraryHarness({ failPatch: 'steam changed' });
  h.tabs.startLibraryTabManager();
  await flush();
  assert.equal(h.tabs.getLibraryTabMergeHealth().tripped, false);
  h.patches[0].fn({ path: '/library', children: { type() { return null; } } });
  const health = h.tabs.getLibraryTabMergeHealth();
  assert.equal(health.tripped, true);
  assert.equal(health.reason, 'patch-error');
  assert.equal(health.enabled, false);
  assert.equal(h.settings.library_tab_merge, false);
  const attempts = h.counts.after;
  h.patches[0].fn({ path: '/library', children: { type() { return null; } } });
  assert.equal(h.counts.after, attempts);
  const stored = JSON.parse(h.storage.get('deckharbor.libraryTabMerge.v1'));
  assert.equal(stored.tripped, true);
  assert.equal(stored.reason, 'patch-error');
  const reloaded = libraryHarness({ storage: h.storage });
  reloaded.tabs.startLibraryTabManager();
  await flush();
  assert.equal(reloaded.tabs.getLibraryTabMergeHealth().tripped, true);
  assert.equal(reloaded.patches.length, 0);
  assert.equal(reloaded.settings.library_tab_merge, false);
  reloaded.settings.library_tab_merge = true;
  reloaded.window.dispatchEvent({ type: 'newfreedeck-settings-changed' });
  await flush();
  assert.equal(reloaded.tabs.getLibraryTabMergeHealth().tripped, false);
  assert.equal(reloaded.tabs.getLibraryTabMergeHealth().enabled, true);
  assert.equal(reloaded.patches.length, 1);
});

function mountLibraryTabs(h, tabs) {
  const memoComponent = { type() {
    const current = h.window.SP_REACT.__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED.ReactCurrentDispatcher.current;
    return current.useMemo(() => [tabs, null], []);
  } };
  function level2() { return { type: memoComponent }; }
  function level1() { return { type: level2 }; }
  const children = { type: level1 };
  h.patches[0].fn({ path: '/library', children });
  const ret2 = children.type().type();
  ret2.type.type();
}

test('missing AllGames trips the library tab breaker and other splice bails do not', () => {
  const benign = libraryHarness();
  benign.tabs.startLibraryTabManager();
  mountLibraryTabs(benign, 'nope');
  assert.equal(benign.tabs.getLibraryTabMergeHealth().tripped, false);
  const broken = libraryHarness();
  broken.tabs.startLibraryTabManager();
  mountLibraryTabs(broken, [{ id: 'Installed', title: 'Installed', content: {}, footer: {} }]);
  const health = broken.tabs.getLibraryTabMergeHealth();
  assert.equal(health.tripped, true);
  assert.equal(health.reason, 'splice-bail');
  assert.match(health.detail, /AllGames/);
  const attempts = broken.counts.after;
  broken.patches[0].fn({ path: '/library', children: { type() { return null; } } });
  assert.equal(broken.counts.after, attempts);
});
