/* ═══════════════════════════════════════════
   云存档 — 同步任务队列 + toast 通知

   参考 SDH-GameSync 架构：
     - Observable (EventTarget) 事件总线
     - fastq.promise 串行任务队列
     - toaster.toast() 在 Promise 回调中调用, 不依赖 React 挂载

   关键：
     - toast 不经过 React 组件树, 由 Decky API bridge 直发
     - SteamClient 事件注册在 definePlugin() 顶层, 插件 UI 关闭后仍触发
   ═══════════════════════════════════════════ */

import { toaster } from "@decky/api";
import fastq from "fastq";
import type { queueAsPromised } from "fastq";

/* ── Observable 事件总线 ────────────────── */

class Observable {
  private eventTarget = new EventTarget();

  on(eventType: string, handler: (data: any) => void) {
    const listener = (event: Event) => handler((event as CustomEvent).detail);
    this.eventTarget.addEventListener(eventType, listener);
    return { unregister: () => this.eventTarget.removeEventListener(eventType, listener) };
  }

  emit(eventType: string, data?: any) {
    this.eventTarget.dispatchEvent(new CustomEvent(eventType, { detail: data }));
  }
}

/* ── Toast 通知（独立于 React）─────────── */

const PLUGIN_NAME = "DeckHarbor";

const toastIcon = window.SP_REACT.createElement("img", {
  width: "30",
  style: { marginTop: "5px", marginLeft: "10px" },
  src: "",
});

export function toast(msg: string, ms = 3000, clickAction?: () => void) {
  try {
    toaster.toast({
      title: PLUGIN_NAME,
      body: msg,
      duration: ms,
      onClick: clickAction || (() => {}),
    });
  } catch {
    // toaster 可能未就绪（初始化早期）
  }
}

/* ── retry 容错包装 ────────────────────── */

export function retry<T>(handler: () => T, delayMs = 5000): T | undefined {
  try {
    return handler();
  } catch (err) {
    console.warn("[NewFreedeck] retry in", delayMs, "ms:", err);
    setTimeout(() => {
      try {
        handler();
      } catch (err2) {
        console.error("[NewFreedeck] retry failed:", err2);
      }
    }, delayMs);
    return undefined;
  }
}

/* ── SyncTaskQueue ─────────────────────── */

type SyncTask = {
  fn: (appId: number) => Promise<number>;  // 返回 exitCode (0=成功)
  appId: number;
  label: string;
};

async function worker(task: SyncTask): Promise<number> {
  console.log("[NewFreedeck] sync task start:", task.label, "appId=", task.appId);
  try {
    const exitCode = await task.fn(task.appId);
    console.log("[NewFreedeck] sync task done:", task.label, "exit=", exitCode);
    return exitCode;
  } catch (err) {
    console.error("[NewFreedeck] sync task error:", task.label, err);
    return -1;
  }
}

class SyncTaskQueue extends Observable {
  static events = {
    BUSY: "busy",
    FAIL_TOAST_CLICK: "failToastClick",
  };

  private queue: queueAsPromised<SyncTask>;
  private _autoSyncEnabled = true;
  private _launchSyncEnabled = true;
  private _installRestoreEnabled = false;
  private _initialized = false;

  constructor() {
    super();
    this.queue = fastq.promise(worker, 1);
    (this.queue as any).drain = () => {
      this.emit(SyncTaskQueue.events.BUSY, false);
    };
  }

  get busy(): boolean {
    return !this.queue.idle();
  }

  get autoSyncEnabled(): boolean {
    return this._autoSyncEnabled;
  }

  get launchSyncEnabled(): boolean {
    return this._launchSyncEnabled;
  }

  get installRestoreEnabled(): boolean {
    return this._installRestoreEnabled;
  }

  get initialized(): boolean {
    return this._initialized;
  }

  /** 使用服务端权威设置同步内存态，避免 UI/队列与后端配置脱节 (S08/S09)。 */
  syncFromSettings(settings: {
    cloud_save_auto_upload?: boolean;
    cloud_save_sync_on_launch?: boolean;
    cloud_save_auto_restore_on_install?: boolean;
  }) {
    if (typeof settings.cloud_save_auto_upload === "boolean") {
      this._autoSyncEnabled = settings.cloud_save_auto_upload;
    }
    if (typeof settings.cloud_save_sync_on_launch === "boolean") {
      this._launchSyncEnabled = settings.cloud_save_sync_on_launch;
    }
    if (typeof settings.cloud_save_auto_restore_on_install === "boolean") {
      this._installRestoreEnabled = settings.cloud_save_auto_restore_on_install;
    }
    this._initialized = true;
  }

  async refreshFromServer(): Promise<void> {
    try {
      const { getSettings } = await import("./api");
      const r = await getSettings();
      if (r?.status === "success" && r.data) {
        this.syncFromSettings(r.data);
      }
    } catch {
      // keep previous cached values when server unreachable
    }
  }

  async setAutoSyncEnabled(enabled: boolean): Promise<boolean> {
    const prev = this._autoSyncEnabled;
    this._autoSyncEnabled = enabled;
    try {
      const { setSettings } = await import("./api");
      const r = await setSettings({ cloud_save_auto_upload: enabled });
      if (r?.status !== "success") {
        this._autoSyncEnabled = prev;
        return false;
      }
      if (r.data) this.syncFromSettings(r.data);
      return true;
    } catch {
      this._autoSyncEnabled = prev;
      return false;
    }
  }

  /**
   * 添加云存档同步任务，区分成功、离线挂起队列与真实失败 (S11/S12/S13)。
   */
  async addTask(
    fn: (appId: number) => Promise<any>,
    appId: number,
    label: string,
    successToast = "",
    failToast = "",
  ) {
    if (!this._autoSyncEnabled && label.includes("exit")) {
      return;
    }
    if (!this._launchSyncEnabled && label.includes("launch")) {
      return;
    }

    let lastStatus = "";
    let lastMsg = "";
    this.queue
      .push({
        fn: async (id) => {
          try {
            const r = await fn(id);
            if (r?.status !== "success") {
              lastMsg = r?.message || "";
              return 1;
            }
            const innerStatus = String(r?.data?.status || "");
            lastStatus = innerStatus;
            lastMsg = String(r?.data?.message || "");
            if (innerStatus === "offline" || innerStatus === "timeout") {
              return 2; // 离线已进待传/待重连队列
            }
            if (innerStatus === "error" || innerStatus === "auth_error" || innerStatus === "corrupt_manifest") {
              return 1;
            }
            return 0;
          } catch (e: any) {
            lastMsg = e?.message || "";
            return -1;
          }
        },
        appId,
        label,
      })
      .then((exitCode: number) => {
        if (exitCode === 0) {
          if (successToast) toast(successToast, 3000);
        } else if (exitCode === 2) {
          toast(lastMsg || "网络离线，云存档已加入重连待同步队列", 4000, () => {
            this.emit(SyncTaskQueue.events.FAIL_TOAST_CLICK, { appId, label, status: lastStatus });
          });
        } else {
          if (failToast || lastMsg) {
            toast(lastMsg || failToast, 5000, () => {
              this.emit(SyncTaskQueue.events.FAIL_TOAST_CLICK, { appId, label, status: lastStatus });
            });
          }
        }
      })
      .catch(() => {
        if (failToast) toast(failToast, 5000);
      });
  }
}

/* ── 全局单例 ──────────────────────────── */

export const syncTaskQueue = new SyncTaskQueue();
