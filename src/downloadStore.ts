/* ═══════════════════════════════════════════
   NewFreedeck — 全局下载队列（模块级单例）
   ═══════════════════════════════════════════ */

import type { DownloadTask } from "./api";
import { downloadSucceeded, shouldAcceptTaskUpdate } from "./downloadState";
import type { InstalledGameRef } from "./downloadState";

export type RecentInstalledItem = {
  task_id: string;
  game_id: string;
  game_title: string;
  cover_url?: string;
  completed_at: number;
  steam_appid?: number;
  verified_playable?: boolean;
};

const MAX_RECENT_INSTALLED = 8;
const RECENT_STORAGE_KEY = "deckharbor.recentInstalled.v1";

type Listener = (queue: DownloadTask[]) => void;
type RecentListener = (items: RecentInstalledItem[]) => void;
type InstalledSnapshotListener = (games: InstalledGameRef[]) => void;

function loadStoredRecent(): RecentInstalledItem[] {
  try {
    if (typeof localStorage === "undefined" || !localStorage) return [];
    const raw = localStorage.getItem(RECENT_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((x) => x && (x.task_id || x.game_id || x.game_title))
      .slice(0, MAX_RECENT_INSTALLED);
  } catch {
    return [];
  }
}

function saveStoredRecent(items: RecentInstalledItem[]) {
  try {
    if (typeof localStorage === "undefined" || !localStorage) return;
    localStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(items));
  } catch {
    // ignore storage errors
  }
}

let _queue: DownloadTask[] = [];
let _listeners: Listener[] = [];
let _recentInstalled: RecentInstalledItem[] = loadStoredRecent();
let _recentListeners: RecentListener[] = [];
let _installedSnapshot: InstalledGameRef[] = [];
let _installedListeners: InstalledSnapshotListener[] = [];
const _addedAt = new Map<string, number>();
const _cancelledAt = new Map<string, number>();

export function recordRecentInstalled(task: DownloadTask, coverUrl?: string) {
  if (!task || !downloadSucceeded(task)) return;
  const key = String(task.game_id || task.task_id || "").trim();
  if (!key) return;
  const entry: RecentInstalledItem = {
    task_id: String(task.task_id || ""),
    game_id: String(task.game_id || ""),
    game_title: String(task.game_title || task.file_name || key),
    cover_url: coverUrl || (task as any).cover_url || undefined,
    completed_at: Date.now(),
    steam_appid: task.steam_appid,
    verified_playable: task.verified_playable,
  };
  _recentInstalled = [
    entry,
    ..._recentInstalled.filter((item) => (item.game_id || item.task_id) !== key),
  ].slice(0, MAX_RECENT_INSTALLED);
  saveStoredRecent(_recentInstalled);
  for (const fn of _recentListeners) fn(_recentInstalled);
}

export function getRecentInstalled(): RecentInstalledItem[] {
  return _recentInstalled;
}

/** 仅从“最近已安装”历史记录移除，不触发卸载、删档或快捷方式清理 (D18) */
export function dismissRecentInstalled(id: string) {
  const target = String(id || "").trim();
  if (!target) return;
  _recentInstalled = _recentInstalled.filter(
    (item) => item.task_id !== target && item.game_id !== target,
  );
  saveStoredRecent(_recentInstalled);
  for (const fn of _recentListeners) fn(_recentInstalled);
}

export function clearRecentInstalled() {
  _recentInstalled = [];
  saveStoredRecent(_recentInstalled);
  for (const fn of _recentListeners) fn(_recentInstalled);
}

export function onRecentInstalledChange(fn: RecentListener) {
  _recentListeners.push(fn);
  return () => { _recentListeners = _recentListeners.filter((l) => l !== fn); };
}

export function getInstalledGamesSnapshot(): InstalledGameRef[] {
  return _installedSnapshot;
}

export function setInstalledGamesSnapshot(games: InstalledGameRef[]) {
  _installedSnapshot = Array.isArray(games) ? games : [];
  for (const fn of _installedListeners) fn(_installedSnapshot);
}

export function onInstalledGamesSnapshotChange(fn: InstalledSnapshotListener) {
  _installedListeners.push(fn);
  return () => { _installedListeners = _installedListeners.filter((l) => l !== fn); };
}

export function getDownloadQueue(): DownloadTask[] {
  return _queue;
}

export function setDownloadQueue(queue: DownloadTask[]) {
  _queue = queue;
  for (const fn of _listeners) fn(_queue);
}

export function markTaskLocallyCancelled(taskId: string) {
  if (!taskId) return;
  _cancelledAt.set(taskId, Date.now());
  _addedAt.delete(taskId);
}

export function clearTaskLocallyCancelled(taskId: string) {
  _cancelledAt.delete(taskId);
}

/** 添加/更新一个下载任务（带 revision 防乱序、防已取消任务回流） */
export function upsertDownload(task: DownloadTask, coverUrl?: string) {
  if (!task?.task_id) return;
  const cancelledAt = _cancelledAt.get(task.task_id);
  if (cancelledAt && Date.now() - cancelledAt < 30_000) {
    return;
  }
  const idx = _queue.findIndex(t => t.task_id === task.task_id);
  const existing = idx >= 0 ? _queue[idx] : undefined;
  if (!shouldAcceptTaskUpdate(existing, task)) {
    return;
  }
  if (!existing && !_addedAt.has(task.task_id)) {
    _addedAt.set(task.task_id, Date.now());
  }
  const enriched = coverUrl ? { ...task, cover_url: coverUrl } as any : task;
  if (idx >= 0) {
    _queue = [..._queue];
    _queue[idx] = { ..._queue[idx], ...enriched };
  } else {
    _queue = [enriched, ..._queue];
  }
  if (downloadSucceeded(enriched)) {
    recordRecentInstalled(enriched, coverUrl || (existing as any)?.cover_url);
  }
  // 活动任务和失败信息必须保留，不能因新任务加入而被截断。
  for (const fn of _listeners) fn(_queue);
}

/** 按服务端完整列表对账：清除已消失的旧任务，同时保留请求发出之后刚加入的新任务 (D17) */
export function reconcileDownloadList(serverTasks: DownloadTask[], listRequestStartedAt: number) {
  const byId = new Map<string, DownloadTask>();
  for (const raw of serverTasks) {
    if (!raw?.task_id) continue;
    const cancelledAt = _cancelledAt.get(raw.task_id);
    if (cancelledAt && Date.now() - cancelledAt < 30_000) continue;
    byId.set(raw.task_id, raw);
  }
  const nextQueue: DownloadTask[] = [];
  const seen = new Set<string>();
  for (const prev of _queue) {
    const serverVersion = byId.get(prev.task_id);
    if (serverVersion) {
      seen.add(prev.task_id);
      const merged = shouldAcceptTaskUpdate(prev, serverVersion) ? { ...prev, ...serverVersion } : prev;
      nextQueue.push(merged);
      if (downloadSucceeded(merged)) {
        recordRecentInstalled(merged, (merged as any).cover_url);
      }
      continue;
    }
    const localAddedAt = _addedAt.get(prev.task_id) || 0;
    if (localAddedAt > listRequestStartedAt) {
      seen.add(prev.task_id);
      nextQueue.push(prev);
    } else {
      _addedAt.delete(prev.task_id);
    }
  }
  for (const serverTask of byId.values()) {
    if (!seen.has(serverTask.task_id)) {
      _addedAt.set(serverTask.task_id, Date.now());
      nextQueue.push(serverTask);
      if (downloadSucceeded(serverTask)) {
        recordRecentInstalled(serverTask, (serverTask as any).cover_url);
      }
    }
  }
  _queue = nextQueue;
  for (const fn of _listeners) fn(_queue);
}

/** 移除一个下载任务 */
export function removeDownload(taskId: string) {
  _addedAt.delete(taskId);
  _queue = _queue.filter(t => t.task_id !== taskId);
  for (const fn of _listeners) fn(_queue);
}

/** 获取当前活动下载（队列中第一个非完成/非失败的） */
export function getActiveDownload(): DownloadTask | null {
  return _queue[0] || null;
}

/** 兼容旧 API */
export function setActiveDownload(task: DownloadTask | null) {
  if (task) {
    upsertDownload(task);
  }
}

export function onDownloadChange(fn: Listener) {
  _listeners.push(fn);
  return () => { _listeners = _listeners.filter(l => l !== fn); };
}
