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
    steamCheckImportAccount: async () => ({status: "success", data:{account_id:"123"}}),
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
  return { tabs: exports, api, counts, intervals, timeouts, patches, removed, window, document, settings, storage: stored };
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
  assert.equal(model.APP_VERSION, '1.0.4');
  assert.ok(model.FRONTEND_BUILD_ID === 'dev-' + model.APP_VERSION || /^[0-9a-f]{12}$/.test(model.FRONTEND_BUILD_ID));
  const api = fs.readFileSync(path.join(__dirname, '../src/api.ts'), 'utf8');
  assert.match(api, /export const getBuildInfo = callable/);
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
  for (const verified_playable of [false, undefined, true]) {
    const id = 'pc-' + verified_playable;
    await poller._handleTaskDone(id, {
      task_id: id, status: 'complete', game_id: 'pc', extract_status: 'complete', import_status: 'complete',
      file_path: '/dl/Demo.zip', has_extracted_archives: true, verified_playable,
    });
    assert.equal(deleted, verified_playable === true ? 1 : 0);
  }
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

test('0.5.5 gate: SettingsPage, ToolboxPage, and LibraryDashboard uphold storage, build, snapshot, and shortcut safety', () => {
  const model = harness().load('toolboxModel');

  // 1. T04/T05: pickRemovableMount never falls back to internal storage or unmounted removable paths
  assert.equal(model.pickRemovableMount([{ path: '/home/deck', label: '内置存储', is_removable: false, mounted: true }]), null);
  assert.equal(model.pickRemovableMount([{ path: '/run/media/sd', label: 'SD', is_removable: true, mounted: false }]), null);
  assert.equal(model.pickRemovableMount([
    { path: '/home/deck', label: '内置存储', is_removable: false, mounted: true },
    { path: '/run/media/sd', label: 'SD', is_removable: true, mounted: true },
  ])?.path, '/run/media/sd');

  // 2. T02 + T01: orphanSaveStatus distinguishes unrecognized saves & buildOrphanCleanPayload binds path + preview_token + quarantine mode
  assert.equal(model.orphanSaveStatus({ has_saves: false, save_status: 'unidentified_saves', unidentified_count: 2 }), 'unidentified_saves');
  assert.equal(model.orphanSaveStatus({ has_saves: true }), 'has_saves');
  assert.equal(model.orphanSaveStatus({ has_saves: false }), 'empty_prefix');
  const cleanPayload = model.buildOrphanCleanPayload(['orphaned_compatdata'], [
    { appid: 999111, path: '/home/deck/a', canonical_path: '/real/a', preview_token: 'tok-1' },
  ]);
  assert.deepEqual(JSON.parse(JSON.stringify(cleanPayload)), {
    targets: ['orphaned_compatdata'],
    orphan_items: [{ appid: '999111', path: '/real/a', preview_token: 'tok-1', mode: 'quarantine' }],
  });

  // 3. S01/S02: snapshot restore payload binds preview_token + platform scope flag
  const snapPayload = model.buildSnapshotRestorePayload('gba_a', 'snap1', { preview_token: 'ptok', scope: 'platform' });
  assert.deepEqual(JSON.parse(JSON.stringify(snapPayload)), {
    game_id: 'gba_a',
    snapshot_id: 'snap1',
    expected_token: 'ptok',
    allow_platform_scope: true,
  });

  // 4. Verify UI wiring across SettingsPage, ToolboxPage, and LibraryDashboard
  const settingsSrc = fs.readFileSync(path.join(__dirname, '../src/SettingsPage.tsx'), 'utf8');
  assert.match(settingsSrc, /pickRemovableMount\(mounts\)/);
  assert.doesNotMatch(settingsSrc, /const\s+m\s*=\s*mounts\[0\]/);

  const toolboxSrc = fs.readFileSync(path.join(__dirname, '../src/ToolboxPage.tsx'), 'utf8');
  for (const sym of ['getBuildInfo', 'toolboxSaveSnapshotPreview', 'toolboxStorageQuarantineRestore', 'buildOrphanCleanPayload', 'buildSnapshotRestorePayload', 'offlineLibraries']) {
    assert.ok(toolboxSrc.includes(sym), `ToolboxPage.tsx should wire ${sym}`);
  }

  const libSrc = fs.readFileSync(path.join(__dirname, '../src/LibraryDashboard.tsx'), 'utf8');
  const forgetStart = libSrc.indexOf('if (withShortcut)');
  const removeIdx = libSrc.indexOf('RemoveShortcut', forgetStart);
  const forgetCallIdx = libSrc.indexOf('libraryForget(', forgetStart);
  assert.ok(forgetStart > 0 && removeIdx > forgetStart && forgetCallIdx > removeIdx, 'forget_with_shortcut must remove Steam shortcut before deleting record');
});

test('0.6.0 B1/D11/D17: connection loss preserves active task, revision & cancel tombstone block stale list reconciliation', async () => {
  const h = harness();
  const state = h.load('downloadState');
  const store = h.load('downloadStore');
  const poller = h.load('downloadPoller').getDownloadPoller();

  // 1. D11: 8 consecutive poll failures mark connectionHealth=connection_lost WITHOUT changing task status to failed
  store.upsertDownload({ task_id: 't-d11', status: 'downloading', progress: 35, revision: 2 });
  h.api.downloadPoll = async () => { throw new Error('offline'); };
  poller.addTask('t-d11');
  const tick = [...h.intervals.values()][0];
  for (let i = 0; i < 8; i++) await tick();
  assert.equal(h.intervals.size, 0);
  assert.equal(h.calls.filter(c => c[0] === 'toast').length, 1);
  assert.equal(state.getConnectionHealth().status, 'connection_lost');
  assert.equal(store.getDownloadQueue()[0].status, 'downloading');

  // 2. D17: Stale revision and local cancel tombstone cannot be rolled back by older download_list response
  store.upsertDownload({ task_id: 't-d11', status: 'extracting', extract_status: 'running', extract_progress: 60, revision: 5 });
  assert.equal(store.getDownloadQueue()[0].extract_progress, 60);
  store.reconcileDownloadList([{ task_id: 't-d11', status: 'downloading', progress: 10, revision: 3 }], Date.now() - 10000);
  assert.equal(store.getDownloadQueue()[0].extract_progress, 60);

  store.markTaskLocallyCancelled('t-d11');
  store.removeDownload('t-d11');
  store.reconcileDownloadList([{ task_id: 't-d11', status: 'downloading', progress: 50, revision: 6 }], Date.now() - 5000);
  assert.equal(store.getDownloadQueue().length, 0);

  poller.destroy();
});

test('0.6.0 B2/D09/T04: installPreflight keeps unknown install size as 未知 and disables unmounted removable drive', () => {
  const h = harness();
  const preflight = h.load('installPreflight');

  const viewUnknown = preflight.deriveInstallPreflightView(
    { game_id: 'g1', size_text: '4.2 GB', size_bytes: 4200000000 },
    {
      download_bytes: 4200000000,
      download_known: true,
      install_bytes: null,
      install_known: false,
      staging_bytes: null,
      same_volume: true,
      same_volume_peak_bytes: null,
      download_volume: { path: '/home/deck', volume_id: 'v1', label: '内置', is_removable: false, mounted: true, total_bytes: 1000, free_bytes: 50000000000, ok: true },
      install_volume: { path: '/home/deck', volume_id: 'v1', label: '内置', is_removable: false, mounted: true, total_bytes: 1000, free_bytes: 50000000000, ok: true },
      sufficient: true,
      warnings: ['install_size_unknown'],
    },
  );
  assert.equal(viewUnknown.installSizeText, '未知');
  assert.notEqual(viewUnknown.installSizeText, '4.2 GB');
  assert.ok(viewUnknown.unknownNotice.includes('未知'));

  const targetsNoSd = preflight.deriveInstallTargets({ download_path: '/home/deck/dl', install_path: '/home/deck/inst' }, {
    download_bytes: 100, download_known: true, install_bytes: 200, install_known: true, staging_bytes: 200,
    same_volume: true, same_volume_peak_bytes: 300,
    download_volume: { path: '/home/deck', volume_id: 'v1', label: '内置', is_removable: false, mounted: true, total_bytes: 1000, free_bytes: 1000, ok: true },
    install_volume: { path: '/home/deck', volume_id: 'v1', label: '内置', is_removable: false, mounted: true, total_bytes: 1000, free_bytes: 1000, ok: true },
    sufficient: true, warnings: [], removable_mounts: [],
  });
  assert.equal(targetsNoSd.hasRemovableCard, false);
  const disabledOpt = targetsNoSd.options.find(o => o.disabled);
  assert.ok(disabledOpt && disabledOpt.notice.includes('外置存储卡'));
});

test('0.6.0 B6/B7/L05/L07/L12: slow Steam sync keeps shortcut and slow artwork never delays importApplied', async () => {
  const h = harness();
  const poller = h.load('downloadPoller').getDownloadPoller();
  const store = h.load('downloadStore');

  let removed = false;
  let finishPayload = null;
  let dispatchedRefresh = 0;
  const appliedOrder = [];
  h.window.SteamClient = {
    Apps: {
      AddShortcut: async () => 900001,
      RemoveShortcut: async () => { removed = true; },
      SetShortcutName: async () => {},
      SpecifyCompatTool: async () => { throw new Error('vdf busy'); },
      RegisterForAppDetails: (_id, cb) => { cb(); return { unregister() {} }; },
      SetCustomArtworkForApp: async () => {},
      ClearCustomArtworkForApp: async () => {},
    },
  };
  h.window.appStore = { GetAppOverviewByAppID: () => null };
  h.window.dispatchEvent = (ev) => { if (ev?.type === 'newfreedeck-installed-changed') dispatchedRefresh += 1; };

  async function runDrainingTimeouts(promise) {
    let settled = false;
    let err = null;
    promise.then(() => { settled = true; }, (e) => { err = e; settled = true; });
    for (let i = 0; i < 120 && !settled; i++) {
      if (h.timeouts.length > 0) {
        const fn = h.timeouts.shift();
        fn();
      }
      await Promise.resolve();
    }
    if (!settled) throw new Error('timed out draining harness timers');
    if (err) throw err;
  }

  try {
    // L05: slow overview wait keeps shortcut and reports steam_sync_pending=true
    h.api.steamFinishImport = async (p) => { finishPayload = p; return { status: 'success', data: { appid: p.appid, task_id: p.task_id, awaiting_steam_sync: true } }; };
    h.api.downloadPoll = async ({ task_id }) => ({
      status: 'success',
      data: { task_id, status: 'complete', extract_status: 'complete', import_status: 'awaiting_steam_sync', steam_appid: 900001 },
    });
    await runDrainingTimeouts(poller._createShortcutAndFinish({
      task_id: 't-l05',
      steam_exe: '/games/PC.exe',
      game_title: '过山车之星',
      start_dir: '/games',
      launch_options: '',
    }));
    assert.equal(removed, false);
    assert.ok(finishPayload);
    assert.equal(finishPayload.steam_sync_pending, true);
    assert.equal(store.getDownloadQueue()[0].import_status, 'awaiting_steam_sync');

    // L07 + L12: slow/hanging cover artwork must NOT delay importApplied or library refresh
    h.api.getPendingArtwork = () => new Promise(() => {});
    h.api.importApplied = async (payload) => { appliedOrder.push(payload); return { status: 'success', data: { ok: true } }; };
    h.api.downloadPoll = async ({ task_id }) => ({
      status: 'success',
      data: { task_id, status: 'complete', extract_status: 'complete', import_status: 'complete', steam_appid: 900001 },
    });
    await runDrainingTimeouts(poller._runSteamImport({
      task_id: 't-l07',
      steam_appid: 900001,
      game_title: '过山车之星',
      compat_tool: 'proton_experimental',
    }));
    assert.equal(appliedOrder.length, 1);
    assert.equal(appliedOrder[0].compat_applied, false);
    assert.equal(dispatchedRefresh, 1);
  } finally {
    poller.destroy();
  }
});

test('0.6.0 gate: InstallOverlay, DownloadBar, and DownloadStack wire preflight, connection health, and recovery controls', () => {
  const overlaySrc = fs.readFileSync(path.join(__dirname, '../src/library/InstallOverlay.tsx'), 'utf8');
  for (const sym of ['downloadPreflight', 'deriveInstallTargets', 'deriveInstallPreflightView', 'request_id:', '后台继续']) {
    assert.ok(overlaySrc.includes(sym), `InstallOverlay.tsx should include ${sym}`);
  }
  assert.doesNotMatch(overlaySrc, /activeGame\.install_size_text\s*\|\|\s*activeGame\.size_text/);

  const barSrc = fs.readFileSync(path.join(__dirname, '../src/library/DownloadBar.tsx'), 'utf8');
  for (const sym of ['deriveTaskPhase', 'taskStatusSummary', 'getConnectionHealth', 'getEngineHealthState']) {
    assert.ok(barSrc.includes(sym), `DownloadBar.tsx should include ${sym}`);
  }

  const stackSrc = fs.readFileSync(path.join(__dirname, '../src/library/DownloadStack.tsx'), 'utf8');
  for (const sym of ['retry_download', 'retry_extract', 'retryTask', 'switchSource', 'verifyArchives', 'replacePackage', 'cancelExtract', 'cleanupStaging', 'reconcileImport', 'shortcut_candidates']) {
    assert.ok(stackSrc.includes(sym), `DownloadStack.tsx should include ${sym}`);
  }
});

function fullUiHarness() {
  const cache = new Map();
  const calls = [];
  const listeners = new Map();
  const eventListeners = new Map();
  const timers = new Map();
  let nextTimer = 0;

  const GamepadButton = {
    INVALID: 0, OK: 1, CANCEL: 2, SECONDARY: 3, OPTIONS: 4,
    BUMPER_LEFT: 5, BUMPER_RIGHT: 6, TRIGGER_LEFT: 7, TRIGGER_RIGHT: 8,
    DIR_UP: 9, DIR_DOWN: 10, DIR_LEFT: 11, DIR_RIGHT: 12,
  };

  const windowObj = {
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    dispatchEvent(ev) {
      calls.push(['event', ev.type]);
      for (const fn of Array.from(listeners.get(ev.type) || [])) fn(ev);
    },
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame: fn => fn(),
  };

  const reactStub = {
    createElement: () => ({}),
    Fragment: 'Fragment',
    memo: c => c,
    useState: init => [typeof init === 'function' ? init() : init, () => {}],
    useEffect() {},
    useCallback: fn => fn,
    useMemo: fn => fn(),
    useRef: v => ({ current: v }),
    useReducer: (_r, init) => [init, () => {}],
  };

  const apiStub = {
    ...apiHelpers,
    downloadPoll: async () => ({ status: 'success', data: {} }),
    downloadList: async () => ({ status: 'success', data: { tasks: [] } }),
    qrStart: async () => ({ status: 'success', data: { session_id: 's1', stage: 'running', qr_data_url: 'data:image/png;base64,x' } }),
    qrStatus: async () => ({ status: 'success', data: { stage: 'running', message: 'waiting' } }),
    qrStop: async () => ({ status: 'success' }),
    getSettings: async () => ({ status: 'success', data: {} }),
  };

  const deckyUiStub = {
    GamepadButton,
    gamepadDialogClasses: {},
    DialogButton: () => ({}),
    DialogButtonPrimary: () => ({}),
    Dropdown: () => ({}),
    DropdownItem: () => ({}),
    Focusable: () => ({}),
    Toggle: () => ({}),
    Navigation: { Navigate: p => calls.push(['navigate', p]), NavigateBack() {}, NavigateToExternalWeb() {} },
    Router: { CloseSideMenus() {} },
    ConfirmModal: () => ({}),
    SteamSpinner: () => ({}),
    TextField: () => ({}),
    showModal: () => ({ Close() {} }),
  };

  const deckyApiStub = {
    callable: () => () => async () => ({}),
    toaster: { toast: payload => calls.push(['toast', payload]) },
    addEventListener(name, fn) {
      if (!eventListeners.has(name)) eventListeners.set(name, new Set());
      eventListeners.get(name).add(fn);
      return fn;
    },
    removeEventListener(name, token) {
      eventListeners.get(name)?.delete(token);
    },
  };

  function resolveFile(relFromSrc) {
    for (const candidate of [`${relFromSrc}.ts`, `${relFromSrc}.tsx`, relFromSrc]) {
      const full = path.join(__dirname, '../src', candidate);
      if (fs.existsSync(full) && fs.statSync(full).isFile()) return full;
    }
    throw new Error(`Cannot resolve src module: ${relFromSrc}`);
  }

  function load(relFromSrc) {
    const clean = relFromSrc.replace(/\.(tsx?|js)$/, '');
    if (cache.has(clean)) return cache.get(clean);
    const full = resolveFile(clean);
    const exports = {};
    cache.set(clean, exports);
    const code = ts.transpileModule(fs.readFileSync(full, 'utf8'), {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2020,
        jsx: ts.JsxEmit.React,
      },
    }).outputText;
    vm.runInNewContext(code, {
      exports,
      window: windowObj,
      console,
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
      Event: class { constructor(type) { this.type = type; } },
      React: reactStub,
      setTimeout: (fn, ms) => { const id = ++nextTimer; timers.set(id, { fn, ms }); return id; },
      clearTimeout: id => timers.delete(id),
      setInterval: () => 0,
      clearInterval: () => {},
      require(name) {
        if (name === 'react') return reactStub;
        if (name === '@decky/ui') return deckyUiStub;
        if (name === '@decky/api') return deckyApiStub;
        if (name === './api' || name === '../api') return apiStub;
        if (name.startsWith('./') || name.startsWith('../')) {
          const baseDir = path.dirname(clean);
          const resolved = path.posix.normalize(path.posix.join(baseDir === '.' ? '' : baseDir, name));
          return load(resolved);
        }
        return {};
      },
    }, { filename: full });
    return exports;
  }

  return { load, calls, windowObj, timers, eventListeners, GamepadButton };
}

test('0.7.0 C1: task priority sorting, queue summary, unified game status, continuous progress, and D18 history', () => {
  const h = fullUiHarness();
  const state = h.load('downloadState');
  const store = h.load('downloadStore');

  const tasks = [
    { task_id: 'dl1', game_id: 'g-dl', game_title: 'Downloading Game', status: 'downloading', progress: 42, speed: 5242880, error: '' },
    { task_id: 'done1', game_id: 'g-done', game_title: 'Done Game', status: 'complete', extract_status: 'complete', import_status: 'complete', progress: 100, speed: 0, error: '' },
    { task_id: 'fail1', game_id: 'g-fail', game_title: 'Failed Game', status: 'failed', progress: 18, speed: 0, error: 'HTTP 403' },
    { task_id: 'pause1', game_id: 'g-pause', game_title: 'Paused Game', status: 'paused', progress: 60, speed: 0, error: '' },
  ];

  const sorted = state.sortTasksByPriority(tasks);
  assert.deepEqual(JSON.parse(JSON.stringify(sorted.map(t => t.task_id))), ['fail1', 'pause1', 'dl1', 'done1']);

  const summary = state.summarizeDownloadQueue(tasks);
  assert.equal(summary.failedCount, 1);
  assert.equal(summary.needsActionCount, 1);
  assert.equal(summary.pausedCount, 1);
  assert.equal(summary.activeCount, 1);
  assert.equal(summary.totalSpeedBps, 5242880);
  assert.equal(summary.topTask.task_id, 'fail1');

  assert.equal(state.deriveTaskProgress({ status: 'downloading', progress: 35 }).percent, 35);
  assert.equal(state.deriveTaskProgress({ status: 'complete', extract_status: 'running', extract_progress: 64 }).percent, 64);
  assert.equal(state.deriveTaskProgress({ status: 'complete', extract_status: 'complete', import_status: 'awaiting_steam_sync' }).percent, 98);
  assert.equal(state.deriveTaskProgress({ status: 'complete', extract_status: 'complete', import_status: 'complete' }).percent, 100);

  assert.equal(state.resolveGameTaskAction({ game_id: 'g-dl' }, tasks).badgeText, '已加入任务');
  assert.equal(state.resolveGameTaskAction({ game_id: 'g-dl' }, tasks).disabledInstall, true);
  assert.equal(state.resolveGameTaskAction({ game_id: 'g-fail' }, tasks).badgeText, '任务异常');
  assert.equal(state.resolveGameTaskAction({ game_id: 'g-none' }, tasks, [{ game_id: 'g-none' }]).badgeText, '已安装');
  assert.equal(state.resolveGameTaskAction({ game_id: 'g-fresh' }, tasks).actionKind, 'install');

  assert.equal(state.deriveHomePanelPriority(tasks, 0).showQueueFirst, true);
  assert.equal(state.deriveHomePanelPriority([], 0).mode, 'idle');

  for (let i = 0; i < 10; i++) {
    store.upsertDownload({
      task_id: `rec-${i}`,
      game_id: `game-${i}`,
      game_title: `Game ${i}`,
      status: 'complete',
      extract_status: 'complete',
      import_status: 'complete',
      progress: 100,
    });
  }
  assert.equal(store.getRecentInstalled().length, 8);
  store.setInstalledGamesSnapshot([{ game_id: 'game-9', title: 'Game 9' }]);
  store.dismissRecentInstalled('game-9');
  assert.equal(store.getRecentInstalled().some(x => x.game_id === 'game-9'), false);
  assert.equal(store.getInstalledGamesSnapshot().length, 1);

  const barSrc = fs.readFileSync(path.join(__dirname, '../src/library/DownloadBar.tsx'), 'utf8');
  assert.ok(barSrc.includes('onSecondaryButton={handleConfirmCancel}'));
  assert.ok(!barSrc.includes('onOKButton={onCancel}'));
  assert.ok(barSrc.includes('const radius = 21;'));
});

test('0.7.0 C2+C3: modal lifecycle, GamepadButton nav enums, variant covers, tab preservation, and card windowing', () => {
  const h = fullUiHarness();
  const focus = h.load('library/focus');
  const libState = h.load('libraryState');
  const overlay = h.load('library/InstallOverlay');

  assert.equal(focus.DIR_UP, 9);
  assert.equal(focus.DIR_DOWN, 10);
  assert.equal(focus.DIR_LEFT, 11);
  assert.equal(focus.DIR_RIGHT, 12);

  assert.equal(focus.shouldAcceptModalCallback(1, 2, false), false);
  assert.equal(focus.shouldAcceptModalCallback(2, 2, true), false);
  assert.equal(focus.shouldAcceptModalCallback(2, 2, false), true);

  // Incomplete final row DOWN clamps cleanly, row 0 UP maps to matching filter column
  const norm = (x) => JSON.parse(JSON.stringify(x));
  assert.deepEqual(norm(focus.resolveGridNavigation({ index: 0, count: 5, columns: 4, button: 9 })), { type: 'header', column: 0 });
  assert.deepEqual(norm(focus.resolveGridNavigation({ index: 2, count: 5, columns: 4, button: 9 })), { type: 'header', column: 2 });
  assert.deepEqual(norm(focus.resolveGridNavigation({ index: 2, count: 5, columns: 4, button: 10 })), { type: 'card', index: 4 });
  assert.deepEqual(norm(focus.resolveGridNavigation({ index: 4, count: 5, columns: 4, button: 10, hasLoadMore: true })), { type: 'load_more' });

  // U05 + U08 + U17
  libState.patchLibraryTabState('search', { query: 'zelda', source: 'Flathub', focusedGameId: 'g-55', anchorIndex: 54 });
  assert.equal(libState.getLibraryTabState('search').source, 'Flathub');
  assert.equal(libState.resolveFocusedCardIndex([{ game_id: 'a' }, { game_id: 'g-55' }, { game_id: 'b' }], 'g-55', 0), 1);
  assert.equal(libState.computeLoadMoreFocusIndex(50, 25, 2, 4), 50);
  assert.equal(libState.computeLoadMoreFocusIndex(50, 25, 0, 4), 52);
  assert.equal(libState.computeLoadMoreFocusIndex(50, 1, 0, 4), 50);
  for (let count = 1; count < 52; count++) {
    for (let col = 0; col < 4; col++) {
      const next = libState.computeLoadMoreFocusIndex(count, 4, col, 4);
      assert.ok(next >= count && next < count + 4);
      assert.equal(next % 4, col);
    }
  }

  const win = libState.computeCardWindow(1000, 500, 5);
  assert.ok(win.renderedCount <= 90 && win.renderedCount > 0);
  assert.ok(win.start <= 500 && win.end > 500);
  assert.ok(win.topSpacerPx > 0 && win.bottomSpacerPx > 0);

  // V09 variant switching updates cover priority & metadata immediately
  const v2 = { game_id: 'g1_v2', title_zh: '测试 V2 [简中]', version: 'v2.0 简中', cover_url: 'https://img/v2.jpg' };
  const v1 = { game_id: 'g1_v1', title_zh: '测试 V1', version: 'v1.0', cover_url: 'https://img/v1.jpg' };
  const pres = overlay.deriveVariantPresentation({ game_id: 'g1_v1', title_zh: '测试 V1', cover_url: 'https://img/v1.jpg' }, v2, v2, [v1, v2], 1);
  assert.equal(pres.coverCandidates[0], 'https://img/v2.jpg');
  assert.equal(pres.language, '中文');
  assert.equal(pres.version, 'v2.0 简中');

  const overlaySrc = fs.readFileSync(path.join(__dirname, '../src/library/InstallOverlay.tsx'), 'utf8');
  assert.ok(!/btn\s*===\s*[12]\b/.test(overlaySrc), 'InstallOverlay must not confuse OK(1)/CANCEL(2) with directional buttons');
  assert.ok(!overlaySrc.includes('<MenuItem disabled'), 'U16: remove permanently disabled menu items');
  assert.ok(overlaySrc.includes('nf-install-scroll') && overlaySrc.includes('nf-install-footer'));
});

test('0.7.0 C4+C5+C6+C7: playLater disambiguation, pending catalog banner, QR serial poll, auth scoping, cover framing, and i18n/settings', async () => {
  const h = fullUiHarness();
  const overlay = h.load('library/InstallOverlay');
  const updates = h.load('catalogUpdates');
  const login = h.load('loginState');
  const qrMod = h.load('QrLoginPage');
  const extMod = h.load('library/ExternalGameDetails');
  const cardMod = h.load('library/GameCard');
  const libState = h.load('libraryState');

  // U01: shared down_url for two distinct games never collides
  assert.equal(
    overlay.playLaterMatchesCatalogItem(
      { game_id: 'gameA', down_url: 'https://cloud.189.cn/t/same', file_name: 'a.zip' },
      { game_id: 'gameB', down_url: 'https://cloud.189.cn/t/same', file_name: 'b.zip' },
    ),
    false,
  );

  // U12: mutually exclusive phases
  assert.equal(libState.deriveCatalogViewPhase({ loading: true, error: 'err', count: 0 }), 'loading');
  assert.equal(libState.deriveCatalogViewPhase({ loading: false, error: 'err', count: 0 }), 'error');
  assert.equal(libState.deriveCatalogViewPhase({ loading: false, error: '', count: 0 }), 'empty');

  // U13: background catalog_updated emits pending state without forcing CATALOG_CHANGED until confirmed
  const stopUpdates = updates.startCatalogUpdates();
  try {
    for (const cb of h.eventListeners.get('catalog_updated') || []) cb('source-flathub');
    const pendingTimer = Array.from(h.timers.values()).find(x => x.ms === 350);
    assert.ok(pendingTimer);
    pendingTimer.fn();
    assert.equal(updates.hasPendingCatalogUpdate(), true);
    assert.equal(h.calls.some(c => c[0] === 'event' && c[1] === updates.CATALOG_CHANGED), false);
    updates.commitCatalogRefresh();
    assert.equal(updates.hasPendingCatalogUpdate(), false);
    assert.equal(h.calls.some(c => c[0] === 'event' && c[1] === updates.CATALOG_CHANGED), true);
  } finally {
    stopUpdates();
  }

  // U14: QR polling caps errors & cancels pending redirect on unmount
  let navigated = 0;
  let stopped = 0;
  const dispatches = [];
  const ctrl = qrMod.createQrLoginController(
    a => dispatches.push(a),
    {
      qrStart: async () => ({ status: 'success', data: { session_id: 'sid1', stage: 'running', qr_data_url: 'x' } }),
      qrStatus: async () => ({ status: 'success', data: { stage: 'completed', user_account: '185****', message: 'ok' } }),
      qrStop: async () => { stopped += 1; return { status: 'success' }; },
      onLoginSuccess: () => {},
      onNavigateHome: () => { navigated += 1; },
    },
  );
  const drainMicrotasks = () => new Promise(r => setImmediate(r));
  await ctrl.start();
  const pollTimer = Array.from(h.timers.values()).find(x => x.ms === 200);
  assert.ok(pollTimer);
  pollTimer.fn();
  await drainMicrotasks();
  assert.ok(dispatches.some(a => a.type === 'COMPLETED'), `got dispatches: ${JSON.stringify(dispatches)}`);
  ctrl.destroy();
  for (const t of Array.from(h.timers.values())) await t.fn();
  await drainMicrotasks();
  assert.equal(navigated, 0, 'Unmounting must cancel pending navigateHome timer');
  assert.equal(stopped, 1);

  const dispatchesErr = [];
  h.timers.clear();
  const ctrlErr = qrMod.createQrLoginController(
    a => dispatchesErr.push(a),
    {
      qrStart: async () => ({ status: 'success', data: { session_id: 'sid2', stage: 'running', qr_data_url: 'x' } }),
      qrStatus: async () => { throw new Error('network down'); },
      qrStop: async () => ({ status: 'success' }),
      onLoginSuccess: () => {},
      onNavigateHome: () => {},
    },
  );
  await ctrlErr.start();
  for (let i = 0; i < qrMod.QR_MAX_CONSECUTIVE_ERRORS; i++) {
    const nextTimer = Array.from(h.timers.values())[0];
    assert.ok(nextTimer, `missing timer at iter ${i}, dispatches=${JSON.stringify(dispatchesErr)}, timers=${h.timers.size}`);
    h.timers.clear();
    nextTimer.fn();
    await drainMicrotasks();
  }
  assert.equal(dispatchesErr[dispatchesErr.length - 1].type, 'FAILED');
  ctrlErr.destroy();

  // V11: provider-scoped auth requirement
  assert.equal(login.resolveAuthRequirement({ acquisition: 'external', sourceId: 'steam' }).requiresAuth, false);
  assert.equal(login.resolveAuthRequirement({ provider: '123pan' }).requiresAuth, false);
  assert.equal(login.resolveAuthRequirement({ provider: 'tianyi', loggedInTianyi: false }).requiresAuth, true);
  assert.equal(login.resolveAuthRequirement({ provider: 'tianyi', loggedInTianyi: true }).requiresAuth, false);

  // V05 + V16: separated price vs size & clear external destination/return/post-install guidance
  const extMeta = extMod.deriveExternalDisplayMeta({ source_id: 'flathub', size_text: 'Linux · 免费', size_bytes: 0 }, false);
  assert.equal(extMeta.priceText, '免费获取');
  assert.equal(extMeta.packageSizeText, null);
  assert.ok(extMeta.destinationText && extMeta.returnFlowText && extMeta.postInstallText);

  // V06: portrait vs square/landscape framing
  assert.equal(cardMod.classifyCoverFraming(400, 600), 'portrait');
  assert.equal(cardMod.classifyCoverFraming(460, 215), 'contain');
  assert.equal(cardMod.classifyCoverFraming(128, 128), 'contain');

  // V12 + V17: Search/Pool merged & no duplicate Settings PanelSection/input labels
  const libSrc = fs.readFileSync(path.join(__dirname, '../src/LibraryPage.tsx'), 'utf8');
  assert.ok(!libSrc.includes('"pool",') && libSrc.includes('PlayLaterTab'));
  assert.ok(libSrc.includes('resultsCountRef.current') && libSrc.includes('columnsRef.current'), 'fetchPage must use refs instead of results.length or columns');
  const settingsSrc = fs.readFileSync(path.join(__dirname, '../src/SettingsPage.tsx'), 'utf8');
  assert.ok(!settingsSrc.includes('<SelectField\n            label={t("settings.language")}'));
  assert.ok(!settingsSrc.includes('<TextField label={t("settings.sgdb")}'));
  assert.ok(!settingsSrc.includes('<PanelSection title={t("settings.cloudAuto")}>'));
  const i18nMod = h.load('i18n');
  assert.notEqual(i18nMod.t('settings.language'), i18nMod.t('settings.languageSelect'));
  assert.notEqual(i18nMod.t('settings.sgdb'), i18nMod.t('settings.sgdbInputLabel'));
  assert.notEqual(i18nMod.t('settings.cloudAutoSection'), i18nMod.t('settings.cloudAuto'));
});

test('0.8.0 M1-M5: fail-closed tabs, primary action states, archive/cleanup feedback, volume/snapshot i18n', async () => {
  // L11: libraryTabs preserves last valid appids on error/invalid payload instead of wiping tabs
  let nextResp = { status: 'success', data: { appids: [1001] } };
  const tabH = libraryHarness({});
  tabH.api.installedShortcutAppIds = async () => nextResp;
  await tabH.tabs.refreshInstalledAppIds();
  assert.ok(tabH.tabs.isInstalledShortcutApp(1001));
  const vBeforeErr = tabH.tabs.getInstalledVersion();
  nextResp = { status: 'error', message: 'backend busy' };
  await tabH.tabs.refreshInstalledAppIds();
  assert.ok(tabH.tabs.isInstalledShortcutApp(1001), 'error response must preserve prior valid appids');
  assert.equal(tabH.tabs.getInstalledVersion(), vBeforeErr);
  nextResp = { status: 'success', data: { appids: null } };
  await tabH.tabs.refreshInstalledAppIds();
  assert.ok(tabH.tabs.isInstalledShortcutApp(1001), 'malformed appids payload must preserve prior valid appids');
  assert.equal(tabH.tabs.getInstalledVersion(), vBeforeErr);

  // L09/L14/V10: resolveLibraryPrimaryAction & hasActiveLibraryFilters
  const libModel = fullUiHarness().load('libraryModel');
  assert.equal(libModel.hasActiveLibraryFilters('', 'all', 'all', 'recent'), false);
  assert.equal(libModel.hasActiveLibraryFilters('zelda', 'all', 'all', 'recent'), true);
  assert.equal(libModel.hasActiveLibraryFilters('', 'favorites', 'all', 'recent'), true);
  assert.equal(libModel.resolveLibraryPrimaryAction({ game_id: 'g1', running: true }), 'running');
  assert.equal(libModel.resolveLibraryPrimaryAction({ game_id: 'g1', running: false, available: false, availability_status: 'offline' }), 'offline');
  assert.equal(libModel.resolveLibraryPrimaryAction({ game_id: 'g1', running: false, available: false, availability_status: 'missing_exe', can_relocate: true }), 'relocate');
  assert.equal(libModel.resolveLibraryPrimaryAction({ game_id: 'g1', running: false, available: true, steam_appid: 0, shortcut_candidates: [{ appid: 1, app_name: 'G' }] }), 'link');
  assert.equal(libModel.resolveLibraryPrimaryAction({ game_id: 'g1', running: false, available: true, steam_appid: 123 }), 'launch');

  // D14/D15/M1/M4/M5 source & i18n parity checks
  const pollerSrc = fs.readFileSync(path.join(__dirname, '../src/downloadPoller.ts'), 'utf8');
  assert.ok(pollerSrc.includes('安装包自动删除失败') && pollerSrc.includes('previewCleanupFiles'), 'deleteArchive errors and cleanup preview must be surfaced');
  const dashSrc = fs.readFileSync(path.join(__dirname, '../src/LibraryDashboard.tsx'), 'utf8');
  assert.ok(dashSrc.includes('game_running_changed') && dashSrc.includes('openMoreModal') && dashSrc.includes('resetFilters'));
  const toolboxSrc = fs.readFileSync(path.join(__dirname, '../src/ToolboxPage.tsx'), 'utf8');
  assert.ok(toolboxSrc.includes('toolboxSaveSnapshotExport') && toolboxSrc.includes('toolboxSaveSnapshotRebind') && toolboxSrc.includes('toolboxSaveSnapshotPin'));
  assert.ok(toolboxSrc.includes('volumes.map') && toolboxSrc.includes('openPaths'));
  const settingsSrc = fs.readFileSync(path.join(__dirname, '../src/SettingsPage.tsx'), 'utf8');
  assert.ok(!settingsSrc.includes('toolboxStorageOverview'), 'T06: SettingsPage must stay non-recursive and use listMediaMounts only');

  const i18nText = fs.readFileSync(path.join(__dirname, '../src/i18n.ts'), 'utf8');
  const expectedKeys = [
    'library.more', 'library.relocate', 'library.linkShortcut', 'library.resetFilters',
    'library.sizeInstall', 'library.sizeDownload', 'library.snapshotCount', 'library.editEntry',
    'toolbox.refreshStorage', 'toolbox.volumes', 'toolbox.repreviewNeeded',
    'toolbox.snapshotSearch', 'toolbox.snapshotSlots', 'toolbox.snapshotExport', 'toolbox.snapshotRebind',
  ];
  for (const key of expectedKeys) {
    assert.equal((i18nText.match(new RegExp(`"${key}":`, 'g')) || []).length, 2, `Missing zh/en translation for ${key}`);
  }
});

test('0.9.0 E1-E7: prelaunch gate, authoritative sync settings rollback, frozen batch ROM queue, conflict/scope UI & i18n', async () => {
  // E1 (T09/T10): batch ROM import freezing & failed retry tracking
  const romImport = fullUiHarness().load('romImport');
  const frozen = romImport.freezeBatchImportItems(
    [{ path: '/roms/a.gba', platform: 'gba', title: 'A' }, { path: '/roms/b.gba', platform: 'gba', title: 'B' }],
    ['/roms/a.gba', '/roms/b.gba'],
  );
  assert.equal(frozen.length, 2);
  let items = romImport.updateBatchItemResult(frozen, '/roms/a.gba', 'ok');
  items = romImport.updateBatchItemResult(items, '/roms/b.gba', 'failed', 'bad rom');
  assert.deepEqual(Array.from(romImport.retriableBatchPaths(items)), ['/roms/b.gba']);

  // E5 (S10): Pre-launch sync gate checks settings & handles offline / conflict / skip
  const h = harness();
  let mockSettings = { status: 'success', data: { cloud_save_sync_on_launch: false } };
  let mockSyncResp = { status: 'success', data: { status: 'no_change' } };
  h.api.getSettings = async () => mockSettings;
  h.api.cloudSaveSyncOnLaunch = async payload => { h.calls.push(['sync_launch', payload]); return mockSyncResp; };
  const launchMod = h.load('steamLaunch');
  assert.equal(await launchMod.runPrelaunchSyncGate('g1'), true);
  assert.equal(h.calls.filter(c => c[0] === 'sync_launch').length, 0, 'disabled prelaunch setting must skip cloud check');

  mockSettings = { status: 'success', data: { cloud_save_sync_on_launch: true } };
  mockSyncResp = { status: 'success', data: { status: 'offline', message: 'net down' } };
  assert.equal(await launchMod.runPrelaunchSyncGate('g1', { askOffline: async () => true }), true);
  assert.equal(await launchMod.runPrelaunchSyncGate('g1', { askOffline: async () => false }), false);
  mockSyncResp = { status: 'success', data: { status: 'need_confirm', cloud_id: 'g1', confirm_type: 'conflict' } };
  assert.equal(await launchMod.runPrelaunchSyncGate('g1', { askConflict: async () => false }), false);
  assert.equal(await launchMod.runPrelaunchSyncGate('g1', { askConflict: async () => true }), true);

  // E5 (S08): SyncTaskQueue reads authoritative settings and rolls back on setSettings failure
  const syncMod = (() => {
    const cache = new Map();
    let failSet = false;
    const settingsPayload = {
      cloud_save_auto_upload: false,
      cloud_save_sync_on_launch: true,
      cloud_save_auto_restore_on_install: true,
    };
    const apiMock = {
      getSettings: async () => ({ status: 'success', data: settingsPayload }),
      setSettings: async () => (failSet ? { status: 'error', message: 'disk full' } : { status: 'success', data: { ...settingsPayload, cloud_save_auto_upload: true } }),
    };
    const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/syncQueue.ts'), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText;
    const exports = {};
    const fastqStub = { promise: fn => ({ idle: () => true, push: t => fn(t) }) };
    vm.runInNewContext(code, {
      exports,
      console,
      EventTarget,
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
      window: { SP_REACT: { createElement: () => ({}) } },
      require: name => {
        if (name === '@decky/api') return { toaster: { toast: () => {} } };
        if (name === 'fastq') return { __esModule: true, default: fastqStub, ...fastqStub };
        if (name === './api') return apiMock;
        return cache.get(name) || {};
      },
      setTimeout,
    }, { filename: 'syncQueue.ts' });
    return {
      q: exports.syncTaskQueue,
      setFail: v => { failSet = v; },
    };
  })();

  await syncMod.q.refreshFromServer();
  assert.equal(syncMod.q.autoSyncEnabled, false);
  assert.equal(syncMod.q.installRestoreEnabled, true);
  syncMod.setFail(true);
  assert.equal(await syncMod.q.setAutoSyncEnabled(true), false, 'failed save must return false');
  assert.equal(syncMod.q.autoSyncEnabled, false, 'failed save must roll back autoSyncEnabled');
  syncMod.setFail(false);
  assert.equal(await syncMod.q.setAutoSyncEnabled(true), true);
  assert.equal(syncMod.q.autoSyncEnabled, true);

  // E1-E6 source wiring & bilateral i18n parity
  const conflictSrc = fs.readFileSync(path.join(__dirname, '../src/CloudSyncWorkspace.tsx'), 'utf8');
  assert.ok(
    conflictSrc.includes('cloudSaveGetPending')
      && conflictSrc.includes('cloudSaveResolveConflict')
      && conflictSrc.includes('cloudSaveBackupRestore')
      && conflictSrc.includes('cloudSavePreview'),
  );
  const settingsSrc = fs.readFileSync(path.join(__dirname, '../src/SettingsPage.tsx'), 'utf8');
  assert.ok(
    settingsSrc.includes('cloud_save_sync_on_launch')
      && settingsSrc.includes('cloud_save_auto_restore_on_install')
      && settingsSrc.includes('CloudSyncWorkspace'),
  );
  const toolboxSrc = fs.readFileSync(path.join(__dirname, '../src/ToolboxPage.tsx'), 'utf8');
  assert.ok(toolboxSrc.includes('CloudSyncWorkspace') && toolboxSrc.includes('toolboxBackupsList'));

  const i18nText = fs.readFileSync(path.join(__dirname, '../src/i18n.ts'), 'utf8');
  const v090Keys = [
    'emu.repairImpactTitle', 'emu.repairGames', 'emu.markVerified', 'toolbox.backups', 'toolbox.importRetryFailed',
    'settings.cloudLaunchCheck', 'settings.cloudInstallRestore',
    'settings.cloudPendingTitle', 'settings.cloudKeepBoth', 'settings.cloudKeepLocal',
    'settings.cloudUseCloud', 'settings.cloudScopeTitle', 'settings.cloudBatchRestore',
    'settings.cloudBackupsTitle', 'settings.cloudBackupRestore',
  ];
  for (const key of v090Keys) {
    assert.equal((i18nText.match(new RegExp(`"${key}":`, 'g')) || []).length, 2, `Missing zh/en translation for ${key}`);
  }
});

test('1.0.0 F2/F3: DownloadPoller suspend-wake recovery, hung-RPC timeout, destroy cancellation & UI review matrix', async () => {
  // F3: hung RPC must not deadlock _polling, suspend clock-jump resets failure streak, resumeOnWake recovers past attempt cap, destroy stops timers
  const origDateNow = Date.now;
  let fakeNow = 1_700_000_000_000;
  Date.now = () => fakeNow;
  try {
    const cache = new Map();
    const intervals = new Map();
    const timeouts = new Map();
    const listeners = { window: {}, document: {} };
    const calls = [];
    let nextId = 0;
    let pollMode = 'fail';

    const apiMock = {
      downloadPoll: async () => {
        calls.push(['poll', pollMode]);
        if (pollMode === 'hang') return await new Promise(() => {});
        if (pollMode === 'fail') return { status: 'error', message: 'net down' };
        return { status: 'success', data: { task_id: 't1', status: 'downloading', completed: 50, total: 100, progress: 50, speed: 1024 } };
      },
      downloadList: async () => ({
        status: 'success',
        data: { tasks: [{ task_id: 't1', status: 'downloading', completed: 50, total: 100, progress: 50 }] },
      }),
      downloadPause: async () => ({ status: 'success', data: {} }),
      downloadResume: async () => ({ status: 'success', data: {} }),
      downloadCancel: async () => ({ status: 'success', data: {} }),
      getPendingArtwork: async () => { calls.push(['artwork']); return { status: 'success', data: {} }; },
      formatDownloadErrorMessage: apiHelpers.formatDownloadErrorMessage,
      getSettings: async () => ({ status: 'success', data: {} }),
      deleteArchive: async () => ({ status: 'success' }),
      importApplied: async () => ({ status: 'success' }),
    };

    const windowObj = {
      addEventListener: (ev, fn) => { listeners.window[ev] = fn; },
      removeEventListener: (ev, fn) => { if (listeners.window[ev] === fn) delete listeners.window[ev]; },
      dispatchEvent: () => {},
    };
    const documentObj = {
      hidden: false,
      addEventListener: (ev, fn) => { listeners.document[ev] = fn; },
      removeEventListener: (ev, fn) => { if (listeners.document[ev] === fn) delete listeners.document[ev]; },
    };

    function loadMod(file) {
      if (cache.has(file)) return cache.get(file);
      const exports = {};
      cache.set(file, exports);
      const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file + '.ts'), 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
      }).outputText;
      vm.runInNewContext(code, {
        exports,
        window: windowObj,
        document: documentObj,
        console,
        Date,
        CustomEvent: class { constructor(type) { this.type = type; } },
        require: name => name === 'react' ? { useState: v => [v, () => {}], useEffect() {} }
          : name === '@decky/api' ? { toaster: { toast: p => calls.push(['toast', p]) } }
          : name === './api' ? apiMock
          : name === './romImport' ? {}
          : loadMod(name.replace('./', '')),
        setInterval: fn => { const id = ++nextId; intervals.set(id, fn); return id; },
        clearInterval: id => intervals.delete(id),
        setTimeout: fn => { const id = ++nextId; timeouts.set(id, fn); return id; },
        clearTimeout: id => timeouts.delete(id),
      }, { filename: file });
      return exports;
    }

    const store = loadMod('downloadStore');
    const poller = loadMod('downloadPoller').getDownloadPoller();
    store.upsertDownload({ task_id: 't1', status: 'downloading' });
    poller.addTask('t1');
    assert.ok(listeners.window.focus && listeners.document.visibilitychange, 'wake listeners must be registered');

    const tickFn = () => [...intervals.values()][0];
    for (let i = 0; i < 6; i++) {
      fakeNow += 1000;
      await tickFn()();
    }
    // Simulate OS suspend (+60s clock jump): fail streak must reset before next failure!
    fakeNow += 60_000;
    await tickFn()();
    fakeNow += 1000;
    await tickFn()();
    assert.equal(intervals.size, 1, 'suspend clock-jump must reset transient fail streak instead of dropping task');

    // Simulate reconnect scheduling -> resumeOnWake resets backoff & restores polling
    for (let i = 0; i < 7; i++) {
      fakeNow += 1000;
      const fn = tickFn();
      if (fn) await fn();
    }
    assert.equal(intervals.size, 0, '8 consecutive post-wake errors must move task to reconnect timer');
    fakeNow += 5000;
    poller.resumeOnWake();
    await new Promise(r => setTimeout(r, 20));
    assert.equal(intervals.size, 1, 'resumeOnWake must restart polling immediately without staying stuck');

    // Simulate wedged RPC clearing via _pollingStartedAt age after sleep
    poller._polling.add('t1');
    poller._pollingStartedAt.set('t1', fakeNow - 25_000);
    pollMode = 'ok';
    fakeNow += 2000;
    await tickFn()();
    assert.equal(store.getDownloadQueue().find(t => t.task_id === 't1')?.progress, 50, 'stale wedged _polling entry must self-clear');

    // destroy() cleans intervals, wake listeners, and blocks _waitForArtwork
    const artBefore = calls.filter(c => c[0] === 'artwork').length;
    poller.destroy();
    assert.equal(intervals.size, 0);
    assert.equal(Object.keys(listeners.window).length, 0);
    assert.equal(Object.keys(listeners.document).length, 0);
    assert.equal(await poller._waitForArtwork(12345), null);
    assert.equal(calls.filter(c => c[0] === 'artwork').length, artBefore);
  } finally {
    Date.now = origDateNow;
  }

  // F2/R03: UI review scripts cover 1280x800, 1280x720, 800x600, QAM 300/360, zh-CN & en, and prefers-reduced-motion
  const layoutScript = fs.readFileSync(path.join(__dirname, '../tools/ui-review/check-layout.js'), 'utf8');
  const inputScript = fs.readFileSync(path.join(__dirname, '../tools/ui-review/check-input.js'), 'utf8');
  const runtimeScript = fs.readFileSync(path.join(__dirname, '../tools/ui-review/preview-runtime.js'), 'utf8');
  for (const token of ['[1280,800]', '[1280,720]', '[800,600]', '[300,800]', '[360,800]', "'zh-CN'", "'en'", '__nfdPreviewSetReducedMotion', "'toolbox'"]) {
    assert.ok(layoutScript.includes(token), `check-layout.js missing ${token}`);
  }
  assert.ok(inputScript.includes('settingsAlertRecovered') && inputScript.includes('modalCancelled'));
  assert.ok(runtimeScript.includes('cloudSaveGetPending') && runtimeScript.includes('__nfdPreviewSetLocale'));
});
