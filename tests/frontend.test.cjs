const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadApiHelpers() {
  const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/api.ts'), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(code, {
    exports,
    require: () => ({ callable: () => () => {} }),
  }, { filename: 'api.ts' });
  return exports;
}

const apiHelpers = loadApiHelpers();

function harness() {
  const cache = new Map();
  const intervals = new Map();
  const timeouts = [];
  const calls = [];
  let nextId = 0;
  const api = {
    downloadPoll: async () => ({ status: 'success', data: {} }),
    downloadPause: async () => ({ status: 'error', message: 'RPC unavailable' }),
    downloadResume: async () => ({ status: 'success', data: { task_id: 't', status: 'downloading' } }),
    downloadCancel: async () => ({ status: 'error', message: 'RPC unavailable' }),
    downloadList: async () => ({ status: 'success', data: { tasks: [] } }),
    formatDownloadErrorMessage: apiHelpers.formatDownloadErrorMessage,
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
  assert.equal(model.APP_VERSION, '0.5.4');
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

function failToasts(calls) {
  return calls.filter(entry => entry[0] === 'toast' && String(entry[1]?.title || '').startsWith('下载失败'));
}

test('download failure notifies once, keeps the task, and does not delete the archive', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  const store = h.load('downloadStore');
  h.api.downloadPoll = async () => ({
    status: 'success',
    data: {
      task_id: 't',
      status: 'failed',
      game_id: 'game',
      game_title: '塞尔达',
      error: 'ShareExpiredError: share has expired',
      file_path: '/tmp/game.zip',
    },
  });
  poller.addTask('t');
  const tick = [...h.intervals.values()][0];
  await tick();
  await tick();
  const toasts = failToasts(h.calls);
  assert.equal(toasts.length, 1);
  assert.equal(toasts[0][1].title, '下载失败：塞尔达');
  assert.equal(toasts[0][1].duration, 5000);
  assert.match(toasts[0][1].body, /分享链接已过期/);
  assert.equal(store.getDownloadQueue().length, 1);
  assert.equal(store.getDownloadQueue()[0].status, 'failed');
  assert.equal(h.calls.filter(entry => entry[0] === 'delete').length, 0);
});

test('resume and cancel clear failure notification so the same task can toast again', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  const store = h.load('downloadStore');
  h.api.downloadPoll = async () => ({
    status: 'success',
    data: { task_id: 't', status: 'failed', game_id: 'game', error: 'LoginExpiredError' },
  });
  poller.addTask('t');
  await [...h.intervals.values()][0]();
  assert.equal(failToasts(h.calls).length, 1);

  h.api.downloadResume = async () => ({ status: 'success', data: { task_id: 't', status: 'downloading', game_id: 'game' } });
  await poller.resumeTask('t');
  await [...h.intervals.values()][0]();
  assert.equal(failToasts(h.calls).length, 2);
  assert.equal(store.getDownloadQueue().length, 1);
  assert.equal(h.calls.filter(entry => entry[0] === 'delete').length, 0);

  h.api.downloadCancel = async () => ({ status: 'success', data: { cancelled: true } });
  await poller.cancelTask('t');
  assert.equal(store.getDownloadQueue().length, 0);
  poller.addTask('t');
  await [...h.intervals.values()][0]();
  assert.equal(failToasts(h.calls).length, 3);
  assert.equal(h.calls.filter(entry => entry[0] === 'delete').length, 0);
});

test('resumeAll reloads paused tasks without polling them', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  const store = h.load('downloadStore');
  h.api.downloadList = async () => ({
    status: 'success',
    data: {
      tasks: [
        { task_id: 'paused', status: 'paused', game_id: 'game' },
        { task_id: 'live', status: 'downloading', game_id: 'game' },
      ],
    },
  });
  await poller.resumeAll();
  assert.equal(store.getDownloadQueue().length, 2);
  assert.equal(h.intervals.size, 1);
  assert.equal(store.getDownloadQueue().find(task => task.task_id === 'paused').status, 'paused');
  assert.equal(failToasts(h.calls).length, 0);
});

test('formatDownloadErrorMessage turns raw cloud errors into actionable Chinese', () => {
  const { formatDownloadErrorMessage } = apiHelpers;
  assert.match(formatDownloadErrorMessage('ShareExpiredError'), /更换有效分享/);
  assert.match(formatDownloadErrorMessage('share has expired'), /分享链接已过期/);
  assert.match(formatDownloadErrorMessage('LoginExpiredError'), /重新登录/);
  assert.match(formatDownloadErrorMessage('登录已过期'), /设置中重新登录/);
  assert.match(formatDownloadErrorMessage('SSL/TLS handshake failure'), /TLS\/403/);
  assert.match(formatDownloadErrorMessage('status=403'), /证书校验失败/);
  assert.match(formatDownloadErrorMessage('HTTP 403 Forbidden'), /TLS\/403/);
  assert.match(formatDownloadErrorMessage('百度网盘'), /重新授权/);
  assert.equal(formatDownloadErrorMessage('百度网盘未授权或登录已过期，请在设置中重新授权百度网盘'), '百度网盘未授权或登录已过期，请在设置中重新授权百度网盘');
  assert.match(formatDownloadErrorMessage('exe not found in archive'), /未找到可启动的游戏程序/);
  assert.match(formatDownloadErrorMessage('未找到匹配文件（目标: game.zip）'), /未找到匹配的文件/);
  assert.match(formatDownloadErrorMessage('quark cookie expired'), /夸克网盘 Cookie/);
  assert.equal(
    formatDownloadErrorMessage('夸克网盘临时转存目录空间不足，请清理后重试'),
    '夸克网盘临时转存目录空间不足，请清理后重试',
  );
  assert.match(formatDownloadErrorMessage('123pan rate limit'), /123 云盘分享访问受限/);
  assert.match(formatDownloadErrorMessage('ctfile direct error'), /城通网盘直链获取失败/);
  assert.match(formatDownloadErrorMessage('AList token invalid'), /OpenList \/ AList/);
  assert.match(formatDownloadErrorMessage('captcha verify required'), /人机验证/);
  assert.match(formatDownloadErrorMessage('status=400 (code=22)'), /HTTP 400/);
  assert.match(formatDownloadErrorMessage('UserStatusFreezed'), /HTTP 400|冻结/);
  assert.equal(
    formatDownloadErrorMessage('123云盘需要人机验证，请先用浏览器打开分享后再试'),
    '123云盘需要人机验证，请先用浏览器打开分享后再试',
  );
  assert.equal(formatDownloadErrorMessage('分享内没有可下载文件'), '分享内没有可下载文件');
  assert.equal(
    formatDownloadErrorMessage('百度网盘需要安全验证，请先用浏览器打开该分享链接通过验证后再重试'),
    '百度网盘需要安全验证，请先用浏览器打开该分享链接通过验证后再重试',
  );
});

test('InstallOverlay passes openpath and platform into downloadStart', () => {
  const file = path.join(__dirname, '../src/library/InstallOverlay.tsx');
  const source = fs.readFileSync(file, 'utf8');
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let start = null;
  let formatted = 0;
  function visit(node) {
    if (ts.isCallExpression(node)) {
      const name = ts.isIdentifier(node.expression) ? node.expression.text : '';
      if (name === 'downloadStart') start = node.arguments[0];
      if (name === 'formatDownloadErrorMessage') formatted += 1;
    }
    ts.forEachChild(node, visit);
  }
  visit(sf);
  assert.ok(start && ts.isObjectLiteralExpression(start));
  const props = new Map();
  for (const prop of start.properties) {
    const propName = prop.name && ts.isIdentifier(prop.name) ? prop.name.text : '';
    props.set(propName, prop);
  }
  const openpath = props.get('openpath');
  assert.ok(openpath && ts.isPropertyAssignment(openpath));
  assert.equal(openpath.initializer.getText(sf), 'String(activeGame.openpath || game.openpath || "").trim()');
  assert.ok(props.has('platform'));
  assert.ok(formatted >= 2);
  assert.doesNotMatch(source, /\|\|\s*"unknown"/);
});

test('failed resume does not drop failure notification state and direct ROM skips auto-delete', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  let polls = 0;
  h.api.downloadPoll = async () => {
    polls += 1;
    return { status: 'success', data: { task_id: 't1', game_title: 'Game', status: 'failed', error: 'HTTP 403' } };
  };
  poller.addTask('t1');
  const tick = [...h.intervals.values()][0];
  await tick();
  assert.equal(failToasts(h.calls).length, 1);

  h.api.downloadResume = async () => ({ status: 'error', message: '百度网盘未授权' });
  await poller.resumeTask('t1');
  // Failed resume must show formatted error toast and NOT clear fail notification
  assert.match(h.calls.at(-1)[1].body, /百度网盘未授权/);
  poller.addTask('t1');
  await [...h.intervals.values()][0]();
  assert.equal(failToasts(h.calls).length, 1);

  // Direct ROM / has_extracted_archives=false must never call deleteArchive
  let deleted = 0;
  h.api.getSettings = async () => ({ status: 'success', data: { auto_delete_after_install: true } });
  h.api.deleteArchive = async () => { deleted += 1; return { status: 'success', data: { deleted: 'x' } }; };
  await poller._handleTaskDone('rom1', {
    task_id: 'rom1',
    status: 'complete',
    extract_status: 'complete',
    import_status: 'complete',
    file_path: '/dl/GoW.iso',
    rom_path: '/dl/GoW.iso',
    has_extracted_archives: false,
  });
  assert.equal(deleted, 0);
});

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

test('SettingsPage wires Quark cookie and OpenList/AList provider credentials cleanly', () => {
  const file = path.join(__dirname, '../src/SettingsPage.tsx');
  const source = fs.readFileSync(file, 'utf8');
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const calls = new Set();
  function visit(node) {
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression)) {
      calls.add(node.expression.text);
    }
    ts.forEachChild(node, visit);
  }
  visit(sf);
  for (const name of ['cloudProviderStatus', 'cloudSaveCredential', 'cloudClearCredential']) {
    assert.ok(calls.has(name), `SettingsPage should call ${name}`);
  }
  assert.match(source, /providerStatuses\.quark\?\.has_cookie/);
  // Clear handlers must gate UI clear state on status === "success"
  const clearQuarkFn = source.slice(source.indexOf('onClearQuark'), source.indexOf('onSaveDirect'));
  const clearDirectFn = source.slice(source.indexOf('onClearDirect'), source.indexOf('onBaiduAuth'));
  assert.match(clearQuarkFn, /status\s*!==\s*"success"/);
  assert.match(clearDirectFn, /status\s*!==\s*"success"/);
  const { cloudProviderStatus, cloudSaveCredential, cloudClearCredential } = apiHelpers;
  assert.equal(typeof cloudProviderStatus, 'function');
  assert.equal(typeof cloudSaveCredential, 'function');
  assert.equal(typeof cloudClearCredential, 'function');
  const dlStackSrc = fs.readFileSync(path.join(__dirname, '../src/library/DownloadStack.tsx'), 'utf8');
  assert.match(dlStackSrc, /重试安装/);
  assert.match(dlStackSrc, /formatDownloadErrorMessage/);
});
