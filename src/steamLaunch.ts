import { toaster } from "@decky/api";
import {
  cloudSaveSyncOnLaunch,
  getSettings,
  libraryCommitImport,
  libraryLinkShortcut,
  libraryLaunchInfo,
  libraryPrepareRom,
} from "./api";
import type { ApiResponse, LaunchInfo, SyncLaunchResult } from "./api";

export function requireData<T>(result: ApiResponse<T>): T {
  if (result?.status !== "success" || !result.data) throw new Error(result?.message || "操作失败，请重试");
  return result.data;
}

export type PrelaunchDecision =
  | { action: "launch"; toastMessage?: string }
  | { action: "cancel" }
  | { action: "offline_prompt"; syncResult: SyncLaunchResult }
  | { action: "conflict_prompt"; syncResult: SyncLaunchResult };

export function evaluatePrelaunchSync(result?: ApiResponse<SyncLaunchResult> | null): PrelaunchDecision {
  if (!result || result.status !== "success" || !result.data) {
    return {
      action: "offline_prompt",
      syncResult: { status: "offline", message: result?.message || "云端检查失败" },
    };
  }
  const data = result.data;
  const st = data.status;
  if (st === "offline" || st === "timeout" || st === "auth_error" || st === "error" || st === "corrupt_manifest") {
    return { action: "offline_prompt", syncResult: data };
  }
  if (st === "need_confirm" || st === "conflict" || st === "cloud_newer") {
    return { action: "conflict_prompt", syncResult: data };
  }
  if (st === "auto_downloaded") {
    return { action: "launch", toastMessage: data.message || "已同步云端存档，正在启动游戏" };
  }
  return { action: "launch" };
}

export async function runPrelaunchSyncGate(
  gameId: string,
  opts?: {
    timeoutMs?: number;
    askOffline?: (res: SyncLaunchResult) => Promise<boolean>;
    askConflict?: (gid: string, res: SyncLaunchResult) => Promise<boolean>;
  },
): Promise<boolean> {
  const timeoutMs = opts?.timeoutMs ?? 8000;
  try {
    const cfg = await getSettings();
    if (cfg?.status === "success" && cfg.data && cfg.data.cloud_save_sync_on_launch === false) {
      return true;
    }
  } catch {
    // if reading settings fails, proceed with default launch gate
  }

  let res: ApiResponse<SyncLaunchResult> | null = null;
  try {
    res = await Promise.race<ApiResponse<SyncLaunchResult>>([
      cloudSaveSyncOnLaunch({ game_id: gameId, source: "plugin_prelaunch", allow_live_overwrite: true }),
      new Promise<ApiResponse<SyncLaunchResult>>(resolve =>
        setTimeout(() => resolve({ status: "success", data: { status: "timeout", message: "启动前云端检查超时" } }), timeoutMs),
      ),
    ]);
  } catch (e: any) {
    res = { status: "success", data: { status: "offline", message: e?.message || "网络不可达" } };
  }

  const decision = evaluatePrelaunchSync(res);
  if (decision.action === "launch") {
    if (decision.toastMessage) toaster.toast({ title: "DeckHarbor", body: decision.toastMessage });
    return true;
  }
  if (decision.action === "offline_prompt") {
    const ask = opts?.askOffline || (await import("./PrelaunchSyncModal")).askPrelaunchOfflineContinue;
    return await ask(decision.syncResult);
  }
  if (decision.action === "conflict_prompt") {
    const ask = opts?.askConflict || (await import("./PrelaunchSyncModal")).askPrelaunchConflictResolution;
    return await ask(gameId, decision.syncResult);
  }
  return false;
}

export function announceLibraryChange() {
  window.dispatchEvent(new CustomEvent("newfreedeck-installed-changed"));
}

const inFlight = new Map<string, Promise<number>>();
async function createOrReuse(info: LaunchInfo): Promise<number> {
  const apps = (window as any).SteamClient?.Apps;
  if (!apps) throw new Error("Steam 客户端未就绪，请在游戏模式下重试");
  const store = (window as any).appStore;
  const existing = info.appid >>> 0;
  if (existing && (!store?.GetAppOverviewByAppID || store.GetAppOverviewByAppID(existing))) {
    if (info.token && typeof apps.SetShortcutLaunchOptions === "function") await apps.SetShortcutLaunchOptions(existing, info.launch_options);
    if (info.token) requireData(await libraryCommitImport({ token: info.token, appid: existing }));
    return existing;
  }
  if (!info.executable) throw new Error("Steam 快捷方式已丢失，请从模拟器管理重新导入 ROM，或重新安装游戏");
  if (typeof apps.AddShortcut !== "function") throw new Error("Steam 不支持创建快捷方式");
  let created = 0;
  try {
    created = Number(await apps.AddShortcut(info.title, info.executable, info.start_dir, info.launch_options)) >>> 0;
    if (!created) throw new Error("Steam 未返回有效快捷方式编号");
    if (info.title && typeof apps.SetShortcutName === "function") {
      await apps.SetShortcutName(created, info.title);
    }
    if (info.compat_tool && apps.SpecifyCompatTool) await apps.SpecifyCompatTool(created, info.compat_tool);
    if (info.token) requireData(await libraryCommitImport({ token: info.token, appid: created }));
    else requireData(await libraryLinkShortcut({ game_id: info.game_id, appid: created }));
    announceLibraryChange();
    return created;
  } catch (error) {
    if (created && apps.RemoveShortcut) {
      try { await apps.RemoveShortcut(created); } catch { /* original error is more useful */ }
    }
    throw error;
  }
}

export async function ensureShortcut(info: LaunchInfo): Promise<number> {
  const current = inFlight.get(info.game_id);
  if (current) return current;
  const promise = createOrReuse(info);
  inFlight.set(info.game_id, promise);
  try { return await promise; } finally { inFlight.delete(info.game_id); }
}

export async function runShortcut(appid: number): Promise<void> {
  const apps = (window as any).SteamClient?.Apps;
  const overview = (window as any).appStore?.GetAppOverviewByAppID?.(appid >>> 0);
  // Non-Steam RunGame needs the 64-bit shortcut GameID, even before appStore refreshes.
  const gameId = overview?.m_gameid || ((BigInt(appid >>> 0) << BigInt(32)) | BigInt(0x02000000)).toString();
  if (typeof apps?.RunGame === "function") await apps.RunGame(String(gameId), "", -1, 100);
  else if (typeof apps?.RunApp === "function") await apps.RunApp(appid >>> 0, "", "");
  else throw new Error("Steam 启动接口不可用，请从 Steam 库中启动");
}

export async function importRomToSteam(platform: string, romPath: string): Promise<LaunchInfo> {
  const prepared = requireData(await libraryPrepareRom({ platform, path: romPath }));
  await ensureShortcut(prepared);
  announceLibraryChange();
  return prepared;
}

export async function launchLibraryGame(gameId: string): Promise<void> {
  const info = requireData(await libraryLaunchInfo({ game_id: gameId }));
  const proceed = await runPrelaunchSyncGate(gameId);
  if (!proceed) return;
  await runShortcut(await ensureShortcut(info));
}
