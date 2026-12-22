import type { DownloadTask, EngineHealth, TaskStage } from "./api";
import { formatDownloadErrorMessage } from "./api";

export type ConnectionHealthState = {
  status: "connected" | "connection_lost";
  consecutiveFailures: number;
  lastSuccessAt: number;
  message: string;
};

let _connectionHealth: ConnectionHealthState = {
  status: "connected",
  consecutiveFailures: 0,
  lastSuccessAt: 0,
  message: "",
};

let _engineHealth: EngineHealth = {
  status: "healthy",
  consecutive_failures: 0,
  last_success_at: 0,
  last_error: "",
  ready: true,
};

export function getConnectionHealth(): ConnectionHealthState {
  return _connectionHealth;
}

export function setConnectionHealth(next: Partial<ConnectionHealthState>) {
  _connectionHealth = { ..._connectionHealth, ...next };
}

export function getEngineHealthState(): EngineHealth {
  return _engineHealth;
}

export function setEngineHealthState(next?: EngineHealth | null) {
  if (!next) return;
  _engineHealth = { ..._engineHealth, ...next };
}

export function resetRuntimeHealthState() {
  _connectionHealth = { status: "connected", consecutiveFailures: 0, lastSuccessAt: 0, message: "" };
  _engineHealth = { status: "healthy", consecutive_failures: 0, last_success_at: 0, last_error: "", ready: true };
}

export function deriveTaskPhase(task: DownloadTask): TaskStage {
  const explicit = String(task.phase || task.stage || "").trim().toLowerCase();
  if (
    explicit === "downloading" ||
    explicit === "paused" ||
    explicit === "verifying" ||
    explicit === "extracting" ||
    explicit === "importing" ||
    explicit === "awaiting_steam_sync" ||
    explicit === "awaiting_verification" ||
    explicit === "complete" ||
    explicit === "failed" ||
    explicit === "cancelled"
  ) {
    return explicit;
  }
  if (task.status === "cancelled" || task.status === "canceled") return "cancelled";
  if (task.status === "failed" || task.extract_status === "failed" || task.import_status === "failed" || task.verify_status === "failed") {
    return "failed";
  }
  if (task.import_status === "awaiting_steam_sync") return "awaiting_steam_sync";
  if (task.import_status === "awaiting_verification" || task.import_status === "config_failed") return "awaiting_verification";
  if (task.import_status === "need_shortcut" || task.import_status === "discovering" || task.import_status === "importing" || task.import_status === "applying") {
    return "importing";
  }
  if (task.verify_status === "running") return "verifying";
  if (task.extract_status === "queued" || task.extract_status === "running") return "extracting";
  if (task.status === "complete") {
    if (!task.game_id || task.import_status === "complete") return "complete";
    return "importing";
  }
  if (task.status === "paused") return "paused";
  return "downloading";
}

export function downloadFailed(task: DownloadTask): boolean {
  return deriveTaskPhase(task) === "failed";
}

export function downloadSucceeded(task: DownloadTask): boolean {
  if (downloadFailed(task) || task.status !== "complete") return false;
  if (task.game_id) return task.verified_playable !== false && task.extract_status === "complete" && task.import_status === "complete";
  return !task.extract_status || task.extract_status === "complete";
}

export function shouldAcceptTaskUpdate(prev: DownloadTask | undefined, next: DownloadTask): boolean {
  if (!prev) return true;
  if (typeof prev.revision === "number" && typeof next.revision === "number") {
    if (next.revision < prev.revision) return false;
  }
  return true;
}

export type TaskProgressInfo = {
  percent: number;
  stageLabel: string;
  indeterminate: boolean;
};

export function deriveTaskProgress(task: DownloadTask): TaskProgressInfo {
  const phase = deriveTaskPhase(task);
  const dlPct = Math.min(100, Math.max(0, Number(task.progress || 0)));
  const extPct = Math.min(100, Math.max(0, Number(task.extract_progress || 0)));
  if (phase === "complete") {
    return { percent: 100, stageLabel: "已完成", indeterminate: false };
  }
  if (phase === "failed") {
    const pct = task.extract_status === "failed" && extPct > 0 ? extPct : dlPct;
    return { percent: pct, stageLabel: "异常待处理", indeterminate: false };
  }
  if (phase === "paused") {
    return { percent: dlPct, stageLabel: "已暂停", indeterminate: false };
  }
  if (phase === "verifying") {
    return { percent: Math.max(dlPct, 90), stageLabel: "正在校验安装包", indeterminate: true };
  }
  if (phase === "extracting") {
    const pct = extPct > 0 ? extPct : (task.extract_status === "queued" ? 0 : dlPct);
    return {
      percent: pct,
      stageLabel: task.extract_status === "queued" ? "等待解压" : `解压 ${pct.toFixed(0)}%`,
      indeterminate: task.extract_status === "queued" || extPct <= 0,
    };
  }
  if (phase === "awaiting_steam_sync") {
    return { percent: 98, stageLabel: "等待 Steam 同步", indeterminate: true };
  }
  if (phase === "awaiting_verification") {
    return { percent: 99, stageLabel: "Steam 入库待核对", indeterminate: false };
  }
  if (phase === "importing") {
    return { percent: 95, stageLabel: "正在导入 Steam", indeterminate: true };
  }
  return { percent: dlPct, stageLabel: `下载 ${dlPct.toFixed(1)}%`, indeterminate: false };
}

export function taskNeedsAttention(task: DownloadTask): boolean {
  const phase = deriveTaskPhase(task);
  return (
    phase === "failed"
    || phase === "awaiting_verification"
    || task.import_status === "config_failed"
    || (Array.isArray(task.shortcut_candidates) && task.shortcut_candidates.length > 0)
  );
}

export function taskPriorityRank(task: DownloadTask): number {
  if (taskNeedsAttention(task)) return 0;
  const phase = deriveTaskPhase(task);
  if (phase === "awaiting_steam_sync" || phase === "paused") return 1;
  if (
    phase === "downloading"
    || phase === "verifying"
    || phase === "extracting"
    || phase === "importing"
  ) {
    return 2;
  }
  return 3;
}

export function sortTasksByPriority(tasks: DownloadTask[]): DownloadTask[] {
  return [...tasks]
    .map((task, idx) => ({ task, idx, rank: taskPriorityRank(task) }))
    .sort((a, b) => a.rank - b.rank || a.idx - b.idx)
    .map((entry) => entry.task);
}

export type QueueSummary = {
  total: number;
  failedCount: number;
  needsActionCount: number;
  pausedCount: number;
  activeCount: number;
  completedCount: number;
  totalSpeedBps: number;
  topTask: DownloadTask | null;
};

export function summarizeDownloadQueue(tasks: DownloadTask[]): QueueSummary {
  const sorted = sortTasksByPriority(tasks);
  let failedCount = 0;
  let needsActionCount = 0;
  let pausedCount = 0;
  let activeCount = 0;
  let completedCount = 0;
  let totalSpeedBps = 0;

  for (const task of sorted) {
    const phase = deriveTaskPhase(task);
    if (downloadFailed(task)) failedCount += 1;
    if (taskNeedsAttention(task)) needsActionCount += 1;
    if (phase === "paused") {
      pausedCount += 1;
    } else if (phase === "complete") {
      completedCount += 1;
    } else if (phase !== "failed" && phase !== "cancelled") {
      activeCount += 1;
      if (phase === "downloading") {
        totalSpeedBps += Math.max(0, Number(task.speed || 0));
      }
    }
  }

  return {
    total: sorted.length,
    failedCount,
    needsActionCount,
    pausedCount,
    activeCount,
    completedCount,
    totalSpeedBps,
    topTask: sorted[0] || null,
  };
}

export type InstalledGameRef = {
  game_id?: string;
  appid?: number;
  title?: string;
};

export type GameTaskActionState = {
  state: "failed" | "needs_action" | "paused" | "active" | "installed" | "available";
  inQueue: boolean;
  disabledInstall: boolean;
  badgeText: string;
  buttonLabel: string;
  actionKind: "view_task" | "resume_task" | "launch_or_open" | "install";
  task: DownloadTask | null;
  progressPercent: number;
};

export function resolveGameTaskAction(
  item: { game_id?: string; variants?: { game_id?: string }[] } | null | undefined,
  queue: DownloadTask[],
  installedGames: InstalledGameRef[] = [],
): GameTaskActionState {
  const ids = new Set<string>();
  const primaryId = String(item?.game_id || "").trim();
  if (primaryId) ids.add(primaryId);
  if (Array.isArray(item?.variants)) {
    for (const v of item.variants) {
      const vid = String(v?.game_id || "").trim();
      if (vid) ids.add(vid);
    }
  }

  const matchedTasks = ids.size > 0
    ? sortTasksByPriority(queue.filter((t) => ids.has(String(t?.game_id || "").trim()) && deriveTaskPhase(t) !== "cancelled"))
    : [];
  const task = matchedTasks[0] || null;
  const installed = ids.size > 0 && installedGames.some((g) => ids.has(String(g?.game_id || "").trim()));

  if (task) {
    const phase = deriveTaskPhase(task);
    const progress = deriveTaskProgress(task);
    if (taskNeedsAttention(task)) {
      return {
        state: phase === "failed" ? "failed" : "needs_action",
        inQueue: true,
        disabledInstall: false,
        badgeText: "任务异常",
        buttonLabel: "查看 / 重试任务",
        actionKind: "view_task",
        task,
        progressPercent: progress.percent,
      };
    }
    if (phase === "paused") {
      return {
        state: "paused",
        inQueue: true,
        disabledInstall: false,
        badgeText: "已暂停",
        buttonLabel: "继续安装任务",
        actionKind: "resume_task",
        task,
        progressPercent: progress.percent,
      };
    }
    if (phase !== "complete") {
      return {
        state: "active",
        inQueue: true,
        disabledInstall: true,
        badgeText: "已加入任务",
        buttonLabel: `已加入任务 (${progress.stageLabel})`,
        actionKind: "view_task",
        task,
        progressPercent: progress.percent,
      };
    }
  }

  if (installed || (task && deriveTaskPhase(task) === "complete")) {
    return {
      state: "installed",
      inQueue: false,
      disabledInstall: true,
      badgeText: "已安装",
      buttonLabel: "已安装 · 打开游戏库",
      actionKind: "launch_or_open",
      task,
      progressPercent: 100,
    };
  }

  return {
    state: "available",
    inQueue: false,
    disabledInstall: false,
    badgeText: "",
    buttonLabel: "安装",
    actionKind: "install",
    task: null,
    progressPercent: 0,
  };
}

export type HomePanelPriority = {
  showQueueFirst: boolean;
  mode: "attention" | "active" | "idle";
  hasUrgent: boolean;
};

export function deriveHomePanelPriority(
  queue: DownloadTask[],
  recentCount = 0,
  connHealth: ConnectionHealthState = getConnectionHealth(),
  engineHealth: EngineHealth = getEngineHealthState(),
): HomePanelPriority {
  const summary = summarizeDownloadQueue(queue);
  const hasHealthIssue = connHealth.status === "connection_lost" || engineHealth.status === "disconnected";
  const hasUrgent = summary.needsActionCount > 0 || hasHealthIssue;
  const hasTasks = queue.length > 0 || hasHealthIssue;
  if (hasUrgent) return { showQueueFirst: true, mode: "attention", hasUrgent: true };
  if (hasTasks || recentCount > 0 && queue.length > 0) return { showQueueFirst: true, mode: "active", hasUrgent: false };
  return { showQueueFirst: false, mode: "idle", hasUrgent: false };
}

export function taskStatusSummary(task: DownloadTask, formatSpeedFn?: (bps: number) => string): string {
  const phase = deriveTaskPhase(task);
  const conn = getConnectionHealth();
  if (conn.status === "connection_lost" && phase !== "complete" && phase !== "failed") {
    return conn.message || "连接中断，后台状态待确认";
  }
  if (phase === "failed") {
    return formatDownloadErrorMessage(task.import_error || task.extract_error || task.error || "失败，请查看操作选项");
  }
  if (phase === "complete") {
    return task.game_id?.endsWith("_emulator") ? "模拟器已部署" : "已导入 Steam";
  }
  if (phase === "paused") return "已暂停";
  if (phase === "verifying") return "正在校验安装包";
  if (phase === "extracting") {
    const pct = Math.min(100, Math.max(0, Number(task.extract_progress || 0)));
    if ((task.archive_total || 0) > 1 && (task.archive_index || 0) > 0) {
      return `正在解压第 ${task.archive_index}/${task.archive_total} 包 (${pct.toFixed(0)}%)`;
    }
    if (task.extract_status === "queued") return "等待解压";
    return `解压 ${pct.toFixed(0)}%`;
  }
  if (phase === "awaiting_steam_sync") return "等待 Steam 同步入口";
  if (phase === "awaiting_verification") return "Steam 入库待核对";
  if (phase === "importing") return "正在导入 Steam";
  const pct = Math.min(100, Math.max(0, Number(task.progress || 0)));
  const speed = formatSpeedFn ? formatSpeedFn(task.speed || 0) : "";
  return `${pct.toFixed(1)}%${speed ? `  ${speed}` : ""}`;
}
