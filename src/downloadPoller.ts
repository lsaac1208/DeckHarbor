import { toaster } from "@decky/api";
import {
  deriveTaskPhase,
  downloadFailed,
  downloadSucceeded,
  setConnectionHealth,
  setEngineHealthState,
} from "./downloadState";
/* ═══════════════════════════════════════════
   NewFreedeck — 全局下载轮询器（含 Steam 导入）
   ═══════════════════════════════════════════ */

import {
  downloadPoll,
  downloadCancel,
  downloadStart,
  downloadList,
  downloadPause,
  downloadResume,
  downloadRetry,
  downloadSwitchSource,
  downloadVerifyArchives,
  downloadExtractCancel,
  downloadCleanupStaging,
  downloadCleanupFiles,
  downloadReplacePackage,
  downloadReconcileImport,
  getPendingArtwork,
  importApplied,
  steamCheckImportAccount,
  getSettings,
  deleteArchive,
  steamFinishImport,
  formatDownloadErrorMessage,
} from "./api";
import {
  upsertDownload,
  removeDownload,
  getDownloadQueue,
  setDownloadQueue,
  reconcileDownloadList,
  markTaskLocallyCancelled,
  clearTaskLocallyCancelled,
} from "./downloadStore";
import { applyRomLaunchOptions } from "./romImport";

let _poller: DownloadPoller | null = null;
export function getDownloadPoller(): DownloadPoller {
  if (!_poller) _poller = new DownloadPoller();
  return _poller;
}

const POLL_FAILURE_LIMIT = 8;
const POLL_BACKOFF_AFTER = 10;
const POLL_SLOW_EVERY_TICKS = 5;
const POLL_RECONNECT_BASE_MS = 5000;
const POLL_RECONNECT_MAX_MS = 30000;
const POLL_RPC_TIMEOUT_MS = 15000;
const WAKE_GAP_MS = 15000;
const WAKE_DEBOUNCE_MS = 3000;

class DownloadPoller {
  private _intervals = new Map<string, ReturnType<typeof setInterval>>();
  private _reconnectTimers = new Map<string, ReturnType<typeof setTimeout>>();
  private _reconnectAttempts = new Map<string, number>();
  private _polling = new Set<string>();
  private _pollingStartedAt = new Map<string, number>();
  private _importing = new Map<string, boolean>(); // 防重复导入
  private _artworkInFlight = new Set<number>();
  private _doneNotified = new Set<string>();       // 已完成已弹 toast
  private _failNotified = new Set<string>();       // 失败已弹 toast，避免同一任务重复打扰
  private _failStreak = new Map<string, number>();
  private _stall = new Map<string, { cursor: string; count: number; skipped: number }>();
  private _destroyed = false;
  private _lastTickAt = 0;
  private _lastWakeResumeAt = 0;
  private _onFocusWake: (() => void) | null = null;
  private _onVisibilityWake: (() => void) | null = null;

  /** 开始轮询一个下载任务 */
  addTask(taskId: string, coverUrl?: string) {
    if (this._destroyed || this._intervals.has(taskId)) return;
    this._ensureWakeListeners();
    const pendingReconnect = this._reconnectTimers.get(taskId);
    if (pendingReconnect) {
      clearTimeout(pendingReconnect);
      this._reconnectTimers.delete(taskId);
    }
    const id = setInterval(async () => {
      if (this._destroyed || this._intervals.get(taskId) !== id) return;
      const now = Date.now();
      const tickGap = this._lastTickAt > 0 ? now - this._lastTickAt : 0;
      this._lastTickAt = now;
      if (tickGap > WAKE_GAP_MS) {
        // 休眠唤醒后时钟跳变：重置瞬时失败计数，防止直接熔断或卡死
        this._failStreak.delete(taskId);
        this._reconnectAttempts.delete(taskId);
        this._stall.delete(taskId);
        const startedAt = this._pollingStartedAt.get(taskId) || 0;
        if (this._polling.has(taskId) && startedAt > 0 && now - startedAt > POLL_RPC_TIMEOUT_MS) {
          this._polling.delete(taskId);
          this._pollingStartedAt.delete(taskId);
        }
      }
      if (this._polling.has(taskId)) {
        const startedAt = this._pollingStartedAt.get(taskId) || 0;
        if (startedAt > 0 && now - startedAt > POLL_RPC_TIMEOUT_MS + 2000) {
          this._polling.delete(taskId);
          this._pollingStartedAt.delete(taskId);
        } else {
          return;
        }
      }
      const idle = this._stall.get(taskId);
      if (idle && idle.count >= POLL_BACKOFF_AFTER) {
        idle.skipped += 1;
        if (idle.skipped < POLL_SLOW_EVERY_TICKS) return;
        idle.skipped = 0;
      }
      this._polling.add(taskId);
      this._pollingStartedAt.set(taskId, now);
      try {
        const poll = await this._withTimeout(
          downloadPoll({ task_id: taskId }),
          POLL_RPC_TIMEOUT_MS,
          "downloadPoll timeout",
        );
        if (this._intervals.get(taskId) !== id) return;
        if (poll?.status === "success" && poll.data) {
          this._failStreak.delete(taskId);
          this._reconnectAttempts.delete(taskId);
          setConnectionHealth({
            status: "connected",
            consecutiveFailures: 0,
            lastSuccessAt: Date.now(),
            message: "",
          });
          const data = poll.data as any;
          if (data.engine_health) {
            setEngineHealthState(data.engine_health);
          }
          upsertDownload(data, coverUrl);

          // 前端创建快捷方式（代替 steamos-add-to-steam）
          if (data.import_status === "need_shortcut" && data.steam_exe && !this._importing.get(taskId)) {
            this._importing.set(taskId, true);
            this._createShortcutAndFinish(data);
          }

          // Steam 客户端同步延迟恢复（L05）：发现 appStore 就绪后再自动收尾
          if (data.import_status === "awaiting_steam_sync" && data.steam_appid && !this._importing.get(taskId)) {
            const overview = (window as any).appStore?.GetAppOverviewByAppID?.(data.steam_appid);
            if (overview != null) {
              this._importing.set(taskId, true);
              void this._finishPendingSyncImport(taskId, data.steam_appid);
            }
          }

          // 触发 Steam 导入
          if (data.import_status === "applying" && data.steam_appid && !this._importing.get(taskId)) {
            this._importing.set(taskId, true);
            this._runSteamImport(data);
          }

          // 完成后处理
          if (this._isAllDone(data)) {
            this._stopPolling(taskId);
            this._stall.delete(taskId);
            this._handleTaskDone(taskId, data);
          } else {
            this._noteIdleProgress(taskId, data);
          }
        } else if (this._intervals.get(taskId) === id) {
          this._notePollFailure(taskId);
        }
      } catch {
        if (this._intervals.get(taskId) === id) this._notePollFailure(taskId);
      } finally {
        this._polling.delete(taskId);
        this._pollingStartedAt.delete(taskId);
      }
    }, 1000);
    this._intervals.set(taskId, id);
  }

  private async _controlTask(taskId: string, action: "pause" | "resume" | "cancel", requestId = "") {
    try {
      const r = action === "pause"
        ? await downloadPause({ task_id: taskId })
        : action === "resume"
          ? await downloadResume({ task_id: taskId })
          : await downloadCancel({ task_id: taskId, ...(requestId ? { request_id: requestId } : {}) });
      if (r?.status !== "success") throw new Error(r?.message || "下载任务操作失败");
      if (action === "cancel") {
        markTaskLocallyCancelled(taskId);
        this._stopPolling(taskId);
        removeDownload(taskId);
        this._doneNotified.delete(taskId);
        this._failNotified.delete(taskId);
        this._importing.delete(taskId);
      } else {
        clearTaskLocallyCancelled(taskId);
        if (r.data) upsertDownload(r.data as any);
        if (action === "pause") this._stopPolling(taskId);
        else {
          this._failNotified.delete(taskId);
          this.addTask(taskId);
        }
      }
    } catch (e: any) {
      toaster.toast({ title: "下载任务", body: formatDownloadErrorMessage(e?.message || "操作失败，请重试") });
    }
  }

  async cancelTask(taskId: string, requestId = "") { await this._controlTask(taskId, "cancel", requestId); }
  async pauseTask(taskId: string) { await this._controlTask(taskId, "pause"); }
  async resumeTask(taskId: string) { await this._controlTask(taskId, "resume"); }

  async retryTask(taskId: string) {
    try {
      const r = await downloadRetry({ task_id: taskId });
      if (r?.status !== "success") throw new Error(r?.message || "重试下载失败");
      clearTaskLocallyCancelled(taskId);
      this._failNotified.delete(taskId);
      if (r.data) upsertDownload(r.data as any);
      this.addTask(taskId);
      return r;
    } catch (e: any) {
      toaster.toast({ title: "重试失败", body: formatDownloadErrorMessage(e?.message || "操作失败，请重试") });
      return null;
    }
  }

  async switchSource(taskId: string, shareUrl: string, accessCode = "") {
    try {
      const r = await downloadSwitchSource({ task_id: taskId, share_url: shareUrl, access_code: accessCode });
      if (r?.status !== "success") throw new Error(r?.message || "切换下载源失败");
      clearTaskLocallyCancelled(taskId);
      this._failNotified.delete(taskId);
      if (r.data) {
        upsertDownload(r.data as any);
        if (!this._isAllDone(r.data) && r.data.status !== "paused") this.addTask(taskId);
      }
      return r;
    } catch (e: any) {
      toaster.toast({ title: "换源失败", body: formatDownloadErrorMessage(e?.message || "无法使用该分享链接") });
      return null;
    }
  }

  async verifyArchives(taskId: string) {
    try {
      const r = await downloadVerifyArchives({ task_id: taskId });
      if (r?.status !== "success") throw new Error(r?.message || "校验失败");
      const poll = await downloadPoll({ task_id: taskId });
      if (poll?.status === "success" && poll.data) upsertDownload(poll.data as any);
      toaster.toast({
        title: r.data?.verified ? "校验通过" : "校验发现异常",
        body: r.data?.message || "",
      });
      return r;
    } catch (e: any) {
      toaster.toast({ title: "校验安装包", body: formatDownloadErrorMessage(e?.message || "校验失败") });
      return null;
    }
  }

  async cancelExtract(taskId: string) {
    try {
      const r = await downloadExtractCancel({ task_id: taskId });
      if (r?.status !== "success") throw new Error(r?.message || "中止解压失败");
      if (r.data) upsertDownload(r.data as any);
      return r;
    } catch (e: any) {
      toaster.toast({ title: "解压控制", body: formatDownloadErrorMessage(e?.message || "中止解压失败") });
      return null;
    }
  }

  async cleanupStaging(taskId: string) {
    try {
      const r = await downloadCleanupStaging({ task_id: taskId });
      if (r?.status !== "success") throw new Error(r?.message || "清理暂存失败");
      if (r.data?.task) upsertDownload(r.data.task as any);
      const freedMb = ((r.data?.freed_bytes || 0) / (1024 * 1024)).toFixed(1);
      toaster.toast({ title: "暂存区已清理", body: `已释放 ${freedMb} MB 临时解压空间` });
      return r;
    } catch (e: any) {
      toaster.toast({ title: "清理暂存", body: formatDownloadErrorMessage(e?.message || "清理暂存失败") });
      return null;
    }
  }

  async previewCleanupFiles(taskId: string) {
    try {
      const r = await downloadCleanupFiles({ task_id: taskId, preview: true });
      if (r?.status !== "success") throw new Error(r?.message || "无法扫描未完成文件");
      return r.data || { preview: true, files: [], total_bytes: 0, skipped_details: [] };
    } catch (e: any) {
      toaster.toast({ title: "扫描未完成文件失败", body: formatDownloadErrorMessage(e?.message || "操作失败") });
      return null;
    }
  }

  async cleanupTaskFiles(taskId: string, removeRecord = true) {
    try {
      const r = await downloadCleanupFiles({ task_id: taskId, preview: false, remove_record: removeRecord });
      if (r?.status !== "success") throw new Error(r?.message || "清理未完成文件失败");
      if (removeRecord) {
        this._stopPolling(taskId);
        markTaskLocallyCancelled(taskId);
        removeDownload(taskId);
        this._doneNotified.delete(taskId);
        this._failNotified.delete(taskId);
        this._importing.delete(taskId);
      }
      const freed = Number(r.data?.freed_bytes || 0);
      const freedMb = (freed / (1024 * 1024)).toFixed(1);
      const skipped = r.data?.skipped_details?.length || 0;
      const failed = r.data?.failed_details?.length || 0;
      const extra = skipped || failed
        ? `（已跳过共享/受保护文件 ${skipped} 项${failed ? `，失败 ${failed} 项` : ""}）`
        : "";
      toaster.toast({
        title: "已清理未完成文件",
        body: `释放 ${freedMb} MB${extra}`,
      });
      return r;
    } catch (e: any) {
      toaster.toast({ title: "清理未完成文件失败", body: formatDownloadErrorMessage(e?.message || "清理失败") });
      return null;
    }
  }

  async replacePackage(taskId: string, fileName?: string) {
    try {
      const r = await downloadReplacePackage({ task_id: taskId, ...(fileName ? { file_name: fileName } : {}) });
      if (r?.status !== "success") throw new Error(r?.message || "重下损坏包失败");
      clearTaskLocallyCancelled(taskId);
      this._failNotified.delete(taskId);
      if (r.data) upsertDownload(r.data as any);
      this.addTask(taskId);
      return r;
    } catch (e: any) {
      toaster.toast({ title: "重下分包", body: formatDownloadErrorMessage(e?.message || "重下损坏包失败") });
      return null;
    }
  }

  async reconcileImport(taskId: string, appid?: number) {
    try {
      const r = await downloadReconcileImport({ task_id: taskId, ...(appid ? { appid } : {}) });
      if (r?.status !== "success") throw new Error(r?.message || "核对入库失败");
      if (r.data) {
        upsertDownload(r.data as any);
        if (r.data.import_status === "applying" && r.data.steam_appid && !this._importing.get(taskId)) {
          this._importing.set(taskId, true);
          void this._runSteamImport(r.data as any);
        } else if (!this._isAllDone(r.data) && r.data.status !== "paused") {
          this.addTask(taskId);
        }
      }
      return r;
    } catch (e: any) {
      toaster.toast({ title: "Steam 入库对账", body: formatDownloadErrorMessage(e?.message || "入库核对失败") });
      return null;
    }
  }

  /** 页面挂载时恢复轮询 + 从后端同步 (D17) */
  async resumeAll() {
    if (this._destroyed) return;
    this._ensureWakeListeners();
    const reqStart = Date.now();
    try {
      const list = await this._withTimeout(downloadList(), POLL_RPC_TIMEOUT_MS, "downloadList timeout");
      if (list?.status === "success" && list.data) {
        setConnectionHealth({
          status: "connected",
          consecutiveFailures: 0,
          lastSuccessAt: Date.now(),
          message: "",
        });
        if (list.data.engine_health) {
          setEngineHealthState(list.data.engine_health);
        }
        const tasks = list.data.tasks || [];
        reconcileDownloadList(tasks, reqStart);
        for (const t of tasks) {
          if (downloadSucceeded(t)) removeDownload(t.task_id);
        }
      }
    } catch {}

    const queue = getDownloadQueue();
    for (const task of queue) {
      const phase = deriveTaskPhase(task);
      if (
        task.status !== "paused"
        && phase !== "paused"
        && phase !== "awaiting_verification"
        && !this._isAllDone(task)
        && !this._intervals.has(task.task_id)
      ) {
        this.addTask(task.task_id, (task as any).cover_url);
      }
    }
  }

  /** 休眠恢复/窗口重获焦点时重置退避并重新对账队列，防止断联重连达上限后永久停摆 */
  resumeOnWake() {
    if (this._destroyed) return;
    const now = Date.now();
    if (now - this._lastWakeResumeAt < WAKE_DEBOUNCE_MS) return;
    this._lastWakeResumeAt = now;
    this._failStreak.clear();
    this._reconnectAttempts.clear();
    this._stall.clear();
    for (const [taskId, startedAt] of [...this._pollingStartedAt.entries()]) {
      if (now - startedAt > POLL_RPC_TIMEOUT_MS) {
        this._polling.delete(taskId);
        this._pollingStartedAt.delete(taskId);
      }
    }
    for (const timer of this._reconnectTimers.values()) clearTimeout(timer);
    this._reconnectTimers.clear();
    void this.resumeAll();
  }

  /** 没有进行中的任务时停掉残留计时器。页面卸载时调用，进行中的下载继续轮询。 */
  stopIfIdle() {
    const active = new Set(
      getDownloadQueue()
        .filter((task) => {
          const phase = deriveTaskPhase(task);
          return task.status !== "paused" && phase !== "paused" && !this._isAllDone(task);
        })
        .map((task) => task.task_id),
    );
    for (const taskId of [...this._intervals.keys()]) {
      if (!active.has(taskId)) this._stopPolling(taskId);
    }
  }

  destroy() {
    this._destroyed = true;
    this._removeWakeListeners();
    for (const id of this._intervals.keys()) clearInterval(this._intervals.get(id));
    for (const t of this._reconnectTimers.values()) clearTimeout(t);
    this._intervals.clear();
    this._reconnectTimers.clear();
    this._reconnectAttempts.clear();
    this._polling.clear();
    this._pollingStartedAt.clear();
    this._importing.clear();
    this._artworkInFlight.clear();
    this._doneNotified.clear();
    this._failNotified.clear();
    this._failStreak.clear();
    this._stall.clear();
  }

  /* ═══ 内部 ═══ */

  private _ensureWakeListeners() {
    if (this._destroyed) return;
    if (!this._onFocusWake && typeof window !== "undefined" && typeof window.addEventListener === "function") {
      this._onFocusWake = () => this.resumeOnWake();
      try { window.addEventListener("focus", this._onFocusWake); } catch {}
    }
    if (!this._onVisibilityWake && typeof document !== "undefined" && typeof document.addEventListener === "function") {
      this._onVisibilityWake = () => {
        if (!document.hidden) this.resumeOnWake();
      };
      try { document.addEventListener("visibilitychange", this._onVisibilityWake); } catch {}
    }
  }

  private _removeWakeListeners() {
    if (this._onFocusWake && typeof window !== "undefined" && typeof window.removeEventListener === "function") {
      try { window.removeEventListener("focus", this._onFocusWake); } catch {}
      this._onFocusWake = null;
    }
    if (this._onVisibilityWake && typeof document !== "undefined" && typeof document.removeEventListener === "function") {
      try { document.removeEventListener("visibilitychange", this._onVisibilityWake); } catch {}
      this._onVisibilityWake = null;
    }
  }

  private async _withTimeout<T>(promise: Promise<T>, timeoutMs: number, label: string): Promise<T> {
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      return await Promise.race([
        promise,
        new Promise<T>((_, reject) => {
          timer = setTimeout(() => reject(new Error(label)), timeoutMs);
        }),
      ]);
    } finally {
      if (timer !== undefined) clearTimeout(timer);
    }
  }

  private _stopPolling(taskId: string) {
    const id = this._intervals.get(taskId);
    if (id) { clearInterval(id); this._intervals.delete(taskId); }
    const reconnect = this._reconnectTimers.get(taskId);
    if (reconnect) { clearTimeout(reconnect); this._reconnectTimers.delete(taskId); }
    this._failStreak.delete(taskId);
  }

  private _notePollFailure(taskId: string) {
    const next = (this._failStreak.get(taskId) || 0) + 1;
    this._failStreak.set(taskId, next);
    if (next < POLL_FAILURE_LIMIT) return;
    this._stopPolling(taskId);
    this._stall.delete(taskId);
    // D11: 前端轮询中断只标记连接状态与后台对账，绝不把任务本身改成 failed
    setConnectionHealth({
      status: "connection_lost",
      consecutiveFailures: next,
      message: "连接中断，后台状态待确认",
    });
    setDownloadQueue([...getDownloadQueue()]);
    if (!this._failNotified.has(taskId)) {
      this._failNotified.add(taskId);
      toaster.toast({ title: "下载任务", body: "连接中断，后台状态待确认，将在后台限速重连" });
    }
    this._scheduleReconnect(taskId);
  }

  private _scheduleReconnect(taskId: string) {
    if (this._destroyed || this._reconnectTimers.has(taskId)) return;
    const prevAttempts = this._reconnectAttempts.get(taskId) || 0;
    const attempt = prevAttempts + 1;
    this._reconnectAttempts.set(taskId, attempt);
    const delayMs = Math.min(POLL_RECONNECT_MAX_MS, POLL_RECONNECT_BASE_MS * Math.pow(2, Math.min(prevAttempts, 3)));
    const timer = setTimeout(async () => {
      this._reconnectTimers.delete(taskId);
      if (this._destroyed) return;
      const reqStart = Date.now();
      try {
        const list = await this._withTimeout(downloadList(), POLL_RPC_TIMEOUT_MS, "downloadList timeout");
        if (this._destroyed) return;
        if (list?.status === "success" && list.data) {
          this._reconnectAttempts.delete(taskId);
          setConnectionHealth({
            status: "connected",
            consecutiveFailures: 0,
            lastSuccessAt: Date.now(),
            message: "",
          });
          if (list.data.engine_health) setEngineHealthState(list.data.engine_health);
          const tasks = list.data.tasks || [];
          reconcileDownloadList(tasks, reqStart);
          const matched = tasks.find((t) => t.task_id === taskId);
          if (matched && !this._isAllDone(matched) && deriveTaskPhase(matched) !== "paused") {
            this.addTask(taskId, (matched as any).cover_url);
          }
          return;
        }
      } catch {}
      if (this._destroyed) return;
      const stillInQueue = getDownloadQueue().some((t) => t.task_id === taskId && !this._isAllDone(t));
      if (stillInQueue && attempt < 6) {
        this._scheduleReconnect(taskId);
      }
    }, delayMs);
    this._reconnectTimers.set(taskId, timer);
  }

  private _noteIdleProgress(taskId: string, data: any) {
    if (data?.status === "paused") {
      this._stall.delete(taskId);
      return;
    }
    const cursor = [data?.status, data?.completed, data?.progress, data?.extract_status, data?.extract_progress, data?.import_status].join("|");
    const prev = this._stall.get(taskId);
    if (!prev || prev.cursor !== cursor || data?.speed) {
      this._stall.set(taskId, { cursor, count: 0, skipped: 0 });
      return;
    }
    prev.count += 1;
  }

  private _isAllDone(t: any): boolean {
    return downloadFailed(t) || downloadSucceeded(t);
  }

  private async _handleTaskDone(taskId: string, data: any) {
    if (downloadFailed(data)) {
      if (!this._failNotified.has(taskId)) {
        this._failNotified.add(taskId);
        const isInstallFailure = data.status !== "failed" && (data.extract_status === "failed" || data.import_status === "failed");
        const rawErr = isInstallFailure
          ? (data.extract_status === "failed" ? (data.extract_error || data.error) : (data.import_error || data.error))
          : (data.error || data.extract_error || data.import_error);
        const prefix = isInstallFailure ? "安装失败" : "下载失败";
        toaster.toast({
          title: data.game_title ? `${prefix}：${data.game_title}` : prefix,
          body: formatDownloadErrorMessage(String(rawErr || "请检查网络或网盘登录状态")),
          duration: 5000,
        });
      }
      return; // 保留失败任务和下载文件供排查
    }
    if (this._doneNotified.has(taskId)) return; // 已通知过
    this._doneNotified.add(taskId);

    // 检查是否开启安装后自动删除压缩包（直装 ROM 与未解压任务受保护，不删；失败或跳过必须显式提示，禁止静默吞错 D15）
    try {
      const s = await getSettings();
      const canDeleteArchive = (
        s?.data?.auto_delete_after_install
        && data?.verified_playable === true
        && data?.file_path
        && data?.has_extracted_archives !== false
        && (!data?.rom_path || data.rom_path !== data.file_path)
      );
      if (canDeleteArchive) {
        const delRes = await deleteArchive({ file_path: data.file_path, task_id: taskId });
        if (delRes?.status !== "success") {
          toaster.toast({
            title: "安装包自动删除失败",
            body: formatDownloadErrorMessage(String(delRes?.message || "删除归档失败，请稍后手动清理")),
            duration: 5000,
          });
        } else if (delRes?.data?.skipped && !(delRes?.data?.deleted_paths?.length)) {
          toaster.toast({
            title: "安装包已保留（跳过自动删除）",
            body: `原因：${delRes.data.skipped}`,
            duration: 4500,
          });
        }
      }
    } catch (err: any) {
      toaster.toast({
        title: "安装包自动删除异常",
        body: formatDownloadErrorMessage(String(err?.message || "请求 deleteArchive 失败")),
        duration: 5000,
      });
    }

    // 1 秒后从队列移除
    setTimeout(() => {
      removeDownload(taskId);
      this._doneNotified.delete(taskId);
      this._importing.delete(taskId);
    }, 1000);
  }

  /* ─── Steam 导入（在 poller 中运行，不依赖任何页面） ─── */

  /** 前端创建 Steam 快捷方式，拿到 appid 后回传后端继续配置 */
  private async checkAccount(taskId: string) {
    const current = await steamCheckImportAccount({ task_id: taskId });
    if (current?.status !== "success" || !current.data?.account_id) {
      throw new Error(current?.message || "Steam account unavailable");
    }
  }

  private async _createShortcutAndFinish(task: any) {
    const taskId = task.task_id;
    const exe = String(task.steam_exe || "");
    const gameTitle = String(task.game_title || "");
    const startDir = String(task.start_dir || "");
    const launchOpts = String(task.launch_options || "");

    try {
      const SC = (window as any).SteamClient;
      if (!SC?.Apps) {
        throw new Error("Steam 客户端暂不可用，请稍后重新安装游戏");
      }

      // 创建快捷方式（照搬"打开"按钮的做法）
      await this.checkAccount(taskId);
      const steamAppId = await SC.Apps.AddShortcut(gameTitle, exe, startDir, launchOpts);
      console.log(`[NewFreedeck] _createShortcutAndFinish: AddShortcut appId=${steamAppId} exe=${exe}`);
      if (!steamAppId || Number(steamAppId) <= 0) {
        throw new Error("Steam 未能返回有效的快捷方式编号");
      }

      // 等待 Steam 识别
      const appStore = (window as any).appStore;
      let gameInfo: any = null;
      for (let i = 0; i < 30; i++) {
        await new Promise(r => setTimeout(r, 100));
        gameInfo = appStore?.GetAppOverviewByAppID(steamAppId);
        if (gameInfo != null) break;
      }

      await this.checkAccount(taskId);
      // 设置名称（确保中文标题生效）
      if (gameTitle && SC.Apps.SetShortcutName) {
        try { await SC.Apps.SetShortcutName(steamAppId, gameTitle); } catch {}
      }

      // ROM 游戏：设置启动选项
      if (launchOpts && SC.Apps.SetShortcutLaunchOptions) {
        try { await SC.Apps.SetShortcutLaunchOptions(steamAppId, launchOpts); } catch {}
      }

      if (!gameInfo) {
        // L05: 绝不因 appStore 刷新延迟而删除刚创建的快捷方式，先持久化 appid 并保留待同步态
        console.log(`[NewFreedeck] _createShortcutAndFinish: appStore sync pending for appId=${steamAppId}, preserving shortcut`);
        const pendingRes = await steamFinishImport({
          task_id: taskId,
          appid: steamAppId,
          steam_sync_pending: true,
        });
        if (pendingRes?.status !== "success") {
          throw new Error(pendingRes?.message || "保存待同步快捷方式失败");
        }
        const poll = await downloadPoll({ task_id: taskId });
        if (poll?.status === "success" && poll.data) {
          upsertDownload(poll.data as any);
        }
        return;
      }

      // 回传 appid 给后端继续配置（兼容层 + VDF 修改 + 封面）
      const r = await steamFinishImport({ task_id: taskId, appid: steamAppId, steam_sync_pending: false });
      console.log(`[NewFreedeck] _createShortcutAndFinish: steamFinishImport status=${r?.status}`);

      // 后端已将 import_status 设为 "applying"，立即触发后续导入流程
      if (r?.status !== "success") throw new Error(r?.message || "Steam 导入配置失败");
      if (r?.status === "success") {
        const poll = await downloadPoll({ task_id: taskId });
        if (poll?.status === "success" && poll.data) {
          const data = poll.data as any;
          upsertDownload(data);
          if (data.import_status === "applying" && data.steam_appid) {
            await this._runSteamImport(data);
          }
        }
      }
    } catch (e: any) {
      console.log(`[NewFreedeck] _createShortcutAndFinish error: ${e?.message}`);
      await importApplied({ task_id: taskId, error: e?.message || "Steam 导入失败" });
    } finally {
      this._importing.delete(taskId);
    }
  }

  private async _finishPendingSyncImport(taskId: string, appid: number) {
    try {
      const r = await downloadReconcileImport({ task_id: taskId, appid });
      if (r?.status === "success" && r.data) {
        upsertDownload(r.data as any);
        if (r.data.import_status === "applying" && r.data.steam_appid) {
          await this._runSteamImport(r.data as any);
        }
      }
    } catch {} finally {
      this._importing.delete(taskId);
    }
  }

  private async _runSteamImport(task: any) {
    const taskId = task.task_id;
    const appid = task.steam_appid;
    const gameTitle = task.game_title || "";
    const compatTool = task.compat_tool || "";
    let compatApplied = !compatTool;

    try {
      const SC = (window as any).SteamClient;
      if (!SC?.Apps) {
        throw new Error("Steam 客户端暂不可用");
      }

      // 兼容层 (L07: 记录真实写入结果，不吞掉失败状态)
      await this.checkAccount(taskId);
      if (compatTool && SC.Apps.SpecifyCompatTool) {
        try {
          await SC.Apps.SpecifyCompatTool(appid, compatTool);
          compatApplied = true;
        } catch {
          compatApplied = false;
        }
      }

      // 注册 app details
      try {
        await new Promise<void>((resolve) => {
          const t = setTimeout(resolve, 3000);
          try {
            const { unregister } = SC.Apps.RegisterForAppDetails(appid, () => {
              clearTimeout(t); unregister(); resolve();
            });
          } catch { clearTimeout(t); resolve(); }
        });
      } catch {}

      await this.checkAccount(taskId);
      // 设置名称
      if (gameTitle && SC.Apps.SetShortcutName) {
        try { await SC.Apps.SetShortcutName(appid, gameTitle); } catch {}
      }

      // ROM 游戏：实时设置启动选项
      const launchOpts = task.launch_options || "";
      if (launchOpts) {
        try {
          await applyRomLaunchOptions(appid, gameTitle, launchOpts);
        } catch {}
      }

      // L12: 先提交可玩状态与本地库记录并立刻刷新库视图，封面完全异步不阻塞入库
      const appliedRes = await importApplied({ task_id: taskId, compat_applied: compatApplied });
      const latest = await downloadPoll({ task_id: taskId });
      if (latest?.status === "success" && latest.data) {
        upsertDownload(latest.data as any);
      }
      if (appliedRes?.status === "success" && appliedRes.data?.ok !== false) {
        window.dispatchEvent(new CustomEvent("newfreedeck-installed-changed"));
      }

      if (appliedRes?.data?.ok && appliedRes.data.verified_playable) void this._applyArtworkInBackground(appid);
    } catch (e: any) {
      await importApplied({ task_id: taskId, error: e?.message || "Steam 导入失败", compat_applied: compatApplied });
    } finally {
      this._importing.delete(taskId);
    }
  }

  private async _applyArtworkInBackground(appid: number) {
    if (!appid || this._artworkInFlight.has(appid)) return;
    this._artworkInFlight.add(appid);
    try {
      const SC = (window as any).SteamClient;
      if (!SC?.Apps?.SetCustomArtworkForApp) return;
      const artwork = await this._waitForArtwork(appid);
      if (!artwork) return;

      // hero 缺失但有 grid 时本地合成 hero 横幅（库主页大图不再空白）
      let hero = (artwork as any)["hero"] as { data: string; format: string } | undefined;
      if (!hero?.data && (artwork as any)["grid"]?.data) {
        hero = await this._makeHeroFromGrid((artwork as any)["grid"]) || undefined;
        if (hero) console.log(`[NewFreedeck] hero synthesized from grid for appid=${appid}`);
      }

      // 上封面（Steam 官方 eAssetType: 0=竖版p, 1=横幅_hero, 2=Logo_logo, 3=首页横向宽图）
      const wide = (artwork as any)["wide"] as { data: string; format: string } | undefined
        || hero
        || ((artwork as any)["grid"] as { data: string; format: string } | undefined);
      for (const [key, assetType] of [["grid", 0], ["hero", 1], ["logo", 2], ["wide", 3]] as [string, number][]) {
        const asset = key === "hero" ? hero : key === "wide" ? wide : (artwork as any)[key];
        if (!asset?.data) continue;
        try {
          const prepared = await this._ensurePng(asset);
          await SC.Apps.ClearCustomArtworkForApp(appid, assetType);
          await new Promise(r => setTimeout(r, 300));
          await SC.Apps.SetCustomArtworkForApp(appid, prepared.data, prepared.format, assetType);
        } catch {}
      }

      if ((artwork as any)["logo"]?.data) {
        try {
          const store = (window as any).appDetailsStore;
          const pos = await store?.GetCustomLogoPosition?.(appid);
          if (!pos) {
            await store?.SaveCustomLogoPosition?.(
              { appid, BIsShortcut: () => true },
              { pinnedPosition: "BottomLeft", nWidthPct: 50, nHeightPct: 50 }
            );
          }
        } catch {}
      }
    } finally {
      this._artworkInFlight.delete(appid);
    }
  }

  private async _waitForArtwork(appid: number): Promise<any> {
    for (let i = 0; i < 30; i++) {
      if (this._destroyed) return null;
      try {
        const r = await getPendingArtwork({ appid });
        if (r?.data && Object.keys(r.data).length > 0) return r.data;
      } catch {}
      await new Promise(r => setTimeout(r, 1000));
    }
    return null;
  }

  private async _ensurePng(asset: { data: string; format: string }) {
    if (asset.format === "png") return asset;
    try {
      const img = await this._loadImage(asset);
      const canvas = document.createElement("canvas");
      canvas.width = img.naturalWidth || img.width;
      canvas.height = img.naturalHeight || img.height;
      const ctx = canvas.getContext("2d");
      if (!ctx) return asset;
      ctx.drawImage(img, 0, 0);
      const data = canvas.toDataURL("image/png").split(",", 2)[1];
      return data ? { data, format: "png" } : asset;
    } catch { return asset; }
  }

  private async _loadImage(asset: { data: string; format: string }): Promise<HTMLImageElement> {
    const mime = asset.format === "jpg" ? "jpeg" : asset.format;
    return await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = reject;
      el.src = `data:image/${mime};base64,${asset.data}`;
    });
  }

  /** 用竖版封面合成 1920x620 hero 横幅：模糊填充铺底 + 居中封面。
   *  SGDB/Steam CDN 都找不到 hero 时兜底，避免库主页大图空白。 */
  private async _makeHeroFromGrid(grid: { data: string; format: string }) {
    try {
      const img = await this._loadImage(grid);
      const W = 1920, H = 620;
      const canvas = document.createElement("canvas");
      canvas.width = W;
      canvas.height = H;
      const ctx = canvas.getContext("2d");
      if (!ctx) return null;

      // 深色底
      ctx.fillStyle = "#0e141b";
      ctx.fillRect(0, 0, W, H);
      // 模糊拉伸封面做背景（cover 裁切）
      const scale = Math.max(W / img.width, H / img.height);
      const dw = img.width * scale, dh = img.height * scale;
      try { ctx.filter = "blur(36px)"; } catch { /* CEF 老内核不支持 filter 也不致命 */ }
      ctx.drawImage(img, (W - dw) / 2, (H - dh) / 2, dw, dh);
      try { ctx.filter = "none"; } catch {}
      // 压暗一层，突出中央封面
      ctx.fillStyle = "rgba(0, 0, 0, 0.35)";
      ctx.fillRect(0, 0, W, H);
      // 居中封面（按比例缩放，高度占 88%）
      const gh = H * 0.88;
      const gw = gh * ((img.naturalWidth || img.width) / (img.naturalHeight || img.height));
      ctx.drawImage(img, (W - gw) / 2, (H - gh) / 2, gw, gh);

      const data = canvas.toDataURL("image/png").split(",", 2)[1];
      return data ? { data, format: "png" as const } : null;
    } catch { return null; }
  }

}
