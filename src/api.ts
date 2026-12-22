/* ═══════════════════════════════════════════
   NewFreedeck — callable 绑定 + 类型
   ═══════════════════════════════════════════ */

import { callable } from "@decky/api";

/* ── 类型 ───────────────────────────────── */

export type LoginState = {
  logged_in?: boolean;
  account_name?: string;
  message?: string;
};

export type PanelStateSnapshot = {
  login?: LoginState;
  tasks?: unknown[];
  installed?: unknown[];
};

export type QrState = {
  session_id?: string;
  stage?: string;
  message?: string;
  reason?: string;
  user_account?: string;
  qr_data_url?: string;
};

export type ApiResponse<T> = {
  status?: string;
  data?: T;
  message?: string;
};

export type CatalogItem = {
  source_id?: string; source_name?: string; source_url?: string; source_item_id?: string;
  acquisition?: "external"; action_url?: string; acquisition_note?: string; summary?: string; license?: string; creator?: string; verified_at?: string;
  game_id: string;
  title: string;
  title_zh: string;
  title_en: string;
  platform: string;
  openpath?: string;
  cover_url: string;
  down_url: string;
  pwd: string;
  size_text: string;
  size_bytes: number;
  file_name?: string;
  server?: string;
  version?: string;
  validity?: string;
  genre?: string;
  install_size_bytes?: number;
  install_size_text?: string;
  category_parent?: string;
  grouped?: boolean;
  variant_count?: number;
  multi_disc?: boolean;
  disc_count?: number;
  variants?: CatalogItem[];
};

export type StorageMount = {
  path: string;
  label: string;
  free_bytes?: number;
  total_bytes?: number;
  is_removable?: boolean;
  mounted?: boolean;
  volume_id?: string;
};

export type BuildInfo = {
  version: string;
  package_version: string;
  backend_version: string;
  backend_build_id: string;
  frontend_version: string;
  frontend_build_id: string;
  frontend_bundle_id?: string;
  manifest_present: boolean;
  manifest_version?: string;
  git_commit?: string;
  mixed_build: boolean;
  adapter_mismatch?: boolean;
  mismatched_files?: string[];
  mismatch_reasons?: string[];
  files_checked?: number;
};

export type SettingsData = {
  download_path: string;
  install_path: string;
  auto_delete_after_install: boolean;
  auto_suspend_on_download: boolean;
  emulator_crt_enabled: boolean;
  lsfg_enabled: boolean;
  // 运行
  show_playtime_widget: boolean;
  show_freedeck_library_entry: boolean;
  screen_off_auto_suspend: boolean;
  // 云存档
  cloud_save_auto_upload: boolean;
  cloud_save_sync_on_launch?: boolean;
  cloud_save_auto_restore_on_install?: boolean;
  cloud_save_provider: string;
  ui_language: "auto" | "zh-CN" | "en";
  library_tab_merge: boolean;
  sgdb_api_key: string;
};

export type ApiResult<T> = {
  status: "success" | "error";
  data?: T;
  message?: string;
};

export type CatalogVersion = { date?: string; csv_path?: string };

export type EmulatorStatus = {
  installed: boolean;
  version?: string;
  size_text?: string;
  loaded?: boolean;
};

export type CloudSaveState = {
  upload_status?: string;
  message?: string;
};

export type CloudSaveRecord = {
  id: string;
  file_name: string;
  direction: "upload" | "download";
  timestamp: string;
  size?: number;
};

export type CloudSaveResult = {
  uploaded?: { file_name?: string; name?: string; game_id?: string; local_path?: string; remote_file_id?: string; size?: number }[];
  downloaded?: { file_name?: string; name?: string; game_id?: string; extracted_to?: string; size?: number }[];
  count: number;
  uploaded_count?: number;
  downloaded_count?: number;
  skipped_count?: number;
  conflict_count?: number;
  failed_count?: number;
  failed_files?: { name: string; error?: string }[];
  backups?: { game_id: string; cloud_id: string; backup_path: string }[];
  details?: any[];
  message?: string;
  history?: CloudSaveRecord[];
  remote_files?: { file_name: string; size: number }[];
};

export type RuntimeRepairState = {
  repaired_count?: number;
  message?: string;
};

export type PluginReleaseState = {
  current_version?: string;
  latest_version?: string;
  has_update?: boolean;
  download_progress?: number;
  message?: string;
};

export type ArtworkAsset = {
  data: string;
  format?: string;
};

/* ── 核心 callable ─────────────────────── */

export const getPanelState = callable<[], ApiResponse<PanelStateSnapshot>>("tianyi_get_panel_state");
export const checkLogin = callable<[{ force?: boolean }?], ApiResponse<LoginState>>("tianyi_check_login");
export const clearLogin = callable<[], ApiResponse<LoginState>>("tianyi_clear_login");
export type CloudProviderCredentialStatus = {
  provider: string;
  requires_auth: boolean;
  logged_in: boolean;
  account_name: string;
  message: string;
  alist_url?: string;
  has_token?: boolean;
  has_cookie?: boolean;
};

export const baiduGetAuthUrl = callable<[], ApiResponse<{ url: string }>>("baidu_get_auth_url");
export const baiduExchangeCode = callable<[{ code: string }], ApiResponse<{}>>("baidu_exchange_code");
export const baiduCheckLogin = callable<[], ApiResponse<LoginState>>("baidu_check_login");
export const baiduClearLogin = callable<[], ApiResponse<{}>>("baidu_clear_login");
export const cloudProviderStatus = callable<
  [{ provider?: string }?],
  ApiResponse<{ providers: Record<string, CloudProviderCredentialStatus> }>
>("cloud_provider_status");
export const cloudSaveCredential = callable<
  [{ provider: string; cookie?: string; access_token?: string; alist_url?: string }],
  ApiResponse<CloudProviderCredentialStatus>
>("cloud_save_credential");
export const cloudClearCredential = callable<
  [{ provider: string }],
  ApiResponse<CloudProviderCredentialStatus>
>("cloud_clear_credential");
export const qrStart = callable<[], ApiResponse<QrState>>("tianyi_qr_start");
export const qrStatus = callable<[string], ApiResponse<QrState>>("tianyi_qr_status");
export const qrStop = callable<[string], ApiResponse<QrState>>("tianyi_qr_stop");
export const listCatalog = callable<
  [{ page?: number; page_size?: number; platform?: string; query?: string; genre?: string; source?: string }],
  ApiResponse<{ items: CatalogItem[]; page: number; total: number; has_more: boolean; genres?: string[]; sources?: string[] }>
>("list_catalog");

/* ── 设置 callable ─────────────────────── */

export const getSettings = callable<[], ApiResponse<SettingsData>>("get_settings");
export const setSettings = callable<[Partial<SettingsData>], ApiResponse<SettingsData>>("set_settings");
export const listMediaMounts = callable<[], ApiResponse<{ mounts: StorageMount[] }>>("list_media_mounts");
export const deleteArchive = callable<
  [{ file_path: string; task_id?: string }],
  ApiResponse<{
    deleted: string;
    deleted_paths?: string[];
    freed_bytes?: number;
    skipped?: string;
    skipped_details?: { path: string; reason: string }[];
  }>
>("delete_archive");
export const getCatalogVersion = callable<[], ApiResponse<CatalogVersion>>("get_catalog_version");
export const updateCatalog = callable<[payload?: { source?: string }], ApiResponse<{ total: number; queued: boolean }>>("update_catalog");
export type CatalogSource = { id: string; name: string; count: number; refreshing: boolean; error: string; updated_at: number; description: string };
export const getCatalogSources = callable<[], ApiResponse<{ sources: CatalogSource[]; total: number }>>("get_catalog_sources");

/* ── 模拟器 callable ─────────────── */

export interface EmulatorInfo {
  platform: string;
  display: string;
  adapter: string;
  icon: string;
  installed: boolean;
  has_download: boolean;
}

export interface EmulatorBootstrapResult {
  ok: boolean;
  messages: string[];
  appimage?: string;
}

export const emulatorList = callable<[], ApiResponse<{ emulators: EmulatorInfo[] }>>("emulator_list");
export const emulatorDownload = callable<[{ platform: string }], ApiResponse<{ task_id: string; platform: string }>>("emulator_download");
export const emulatorBootstrap = callable<[{ platform: string }], ApiResponse<EmulatorBootstrapResult>>("emulator_bootstrap");
export const emulatorImportSteam = callable<[{ platform: string }], ApiResponse<{ appid?: number; platform: string }>>("emulator_import_steam");

export interface EmulatorAppimageInfo {
  appimage: string;
  install_dir: string;
  platform: string;
  display: string;
}

export const emulatorLaunchAppimage = callable<
  [{ platform: string }],
  ApiResponse<EmulatorAppimageInfo>
>("emulator_launch_appimage");

export const steamFinishImport = callable<
  [{ task_id: string; appid: number; steam_sync_pending?: boolean }],
  ApiResponse<{ appid: number; task_id: string; awaiting_steam_sync?: boolean }>
>("steam_finish_import");

/* ── 模拟器管理中心 callable ──────────── */

export interface EmuManagerInfo {
  platform: string; name: string; icon: string; color: string;
  installed: boolean; config_ok: number; config_total: number; bios: string;
}
export const emuManagerList = callable<[], ApiResponse<EmuManagerInfo[]>>("emu_manager_list");
export const emuManagerLaunch = callable<[{ platform: string }], ApiResponse<{ launched: boolean }>>("emu_manager_launch");
export const emuManagerBootstrap = callable<[{ platform: string }], ApiResponse<{ ok: boolean; messages?: string[] }>>("emu_manager_bootstrap");

export const getEmulatorStatus = callable<[{ emulator_id: string }], ApiResponse<EmulatorStatus>>("get_emulator_status");
export const downloadEmulator = callable<[{ emulator_id: string }], ApiResponse<{}>>("download_emulator");
export const uninstallEmulator = callable<[{ platform: string }], ApiResponse<{ ok: boolean }>>("uninstall_emulator");

/* ── 运行 / 修复 callable (占位) ────────── */

export const getRuntimeRepairState = callable<[], ApiResponse<RuntimeRepairState>>("get_runtime_repair_state");
export const startRuntimeRepair = callable<[], ApiResponse<{}>>("start_runtime_repair");

/* ── 云存档 callable ─────────────── */

export const cloudSaveUpload = callable<[{ game_id?: string }?], ApiResponse<CloudSaveResult>>("cloud_save_upload");
export const cloudSaveDownload = callable<
  [{ game_id?: string; confirm_batch?: boolean; platform_token?: string; force?: boolean; root_choices?: Record<string, string> }?],
  ApiResponse<CloudSaveResult>
>("cloud_save_download");
export const cloudSaveHistory = callable<[], ApiResponse<{ records: CloudSaveRecord[] }>>("cloud_save_history");

/* ── 云存档 自动同步 callable ──────────── */

export type SyncLaunchResult = {
  status:
    | "ok"
    | "offline"
    | "timeout"
    | "corrupt_manifest"
    | "auth_error"
    | "error"
    | "cloud_newer"
    | "conflict"
    | "first_play"
    | "no_change"
    | "local_newer"
    | "auto_downloaded"
    | "need_confirm"
    | "not_managed"
    | "no_paths";
  confirm_type?: string;
  deferred?: boolean;
  reason?: string;
  game_id?: string;
  cloud_id?: string;
  title?: string;
  files_down?: number;
  files_up?: number;
  count?: number;
  message?: string;
  cloud_files?: { name: string; md5: string }[];
  local_files?: { name: string; md5: string }[];
  local_timestamp?: string;
  cloud_timestamp?: string;
  cloud_device?: string;
  local_summary?: string;
  cloud_summary?: string;
  last_sync_at?: string;
  pending_upload?: boolean;
};

export type SyncExitResult = {
  status: "ok" | "offline" | "timeout" | "partial_error" | "error" | "pending" | "no_change" | "conflict_pending" | "no_paths";
  files_up?: number;
  count?: number;
  blocked?: boolean;
  pending_upload?: boolean;
  message?: string;
};

export type CloudSavePendingEntry = {
  game_id: string;
  title?: string;
  platform?: string;
  type: string;
  created_at: string;
  local_timestamp?: string;
  cloud_timestamp?: string;
  cloud_device?: string;
  local_device?: string;
  local_count?: number;
  cloud_count?: number;
  local_summary?: string;
  cloud_summary?: string;
  last_sync_at?: string;
  reason?: string;
  cloud_files?: { name: string; md5: string }[];
  local_files?: { name: string; md5: string }[];
};

export type CloudSavePendingUpload = {
  game_id: string;
  title?: string;
  platform?: string;
  pending_since?: string;
  pending_reason?: string;
  last_error?: string;
  last_sync_at?: string;
  retry_count?: number;
};

export type CloudSaveBackupEntry = {
  backup_id: string;
  game_key: string;
  backup_path: string;
  created_at: string;
  file_count: number;
  size_bytes: number;
  files: { key: string; source_path: string; size_bytes: number }[];
};

export type CloudSaveScopePreview = {
  platform_token?: string;
  affected_games?: string[];
  game_id: string;
  title: string;
  platform?: string;
  cloud_id?: string;
  has_rule: boolean;
  rule_source?: string;
  paths: string[];
  file_count: number;
  total_bytes: number;
  skipped_count: number;
  skipped?: { name: string; path?: string; size_bytes?: number; reason: string }[];
  files?: string[];
  newest_timestamp?: string;
  pending_upload?: boolean;
  has_conflict?: boolean;
  last_sync_at?: string;
  reason?: string;
};

export const cloudSaveSyncOnLaunch = callable<
  [{ game_id?: string; appid?: number; source?: string; allow_live_overwrite?: boolean; flush_pending?: boolean }],
  ApiResponse<SyncLaunchResult>
>("cloud_save_sync_on_launch");

export const cloudSaveSyncOnExit = callable<
  [{ game_id?: string; appid?: number }],
  ApiResponse<SyncExitResult>
>("cloud_save_sync_on_exit");

export const cloudSaveResolveConflict = callable<
  [{ game_id: string; choice: "use_cloud" | "keep_local" | "keep_both"; root_choices?: Record<string, string> }],
  ApiResponse<{ status: string; chosen: string; resolved?: boolean; verified?: boolean; backup_path?: string; count?: number; message?: string; pending_cleared?: boolean }>
>("cloud_save_resolve_conflict");

export const cloudSaveGetPending = callable<
  [],
  ApiResponse<{
    pending: Record<string, CloudSavePendingEntry>;
    pending_list: CloudSavePendingEntry[];
    default_game_id: string;
    pending_uploads: CloudSavePendingUpload[];
    backups: CloudSaveBackupEntry[];
  }>
>("cloud_save_get_pending");

export const cloudSavePreview = callable<
  [{ game_id?: string }?],
  ApiResponse<{ games: CloudSaveScopePreview[]; default_game_id: string }>
>("cloud_save_preview");

export const cloudSaveBackupsList = callable<
  [{ game_id?: string }?],
  ApiResponse<{ backups: CloudSaveBackupEntry[] }>
>("cloud_save_backups_list");

export const cloudSaveBackupRestore = callable<
  [{ backup_path: string }],
  ApiResponse<{ status: string; restored_files: number; backup_path: string; message?: string }>
>("cloud_save_backup_restore");

export const getBuildInfo = callable<
  [{ frontend_version?: string; frontend_build_id?: string }?],
  ApiResult<BuildInfo>
>("get_build_info");

/* ── 插件更新 callable (占位) ───────────── */

export const checkPluginUpdate = callable<[], ApiResponse<PluginReleaseState>>("check_plugin_update");
export const startPluginUpdate = callable<[], ApiResponse<{}>>("start_plugin_update");

/* ── Rust crypto 桥接 ───────────────────── */

export const signDownload = callable<
  [{ access_token: string; file_id: string; share_id: string }],
  ApiResponse<{ signature: string; timestamp: string }>
>("sign_download");

/* ── 远程目录 (CSP 代理) ────────────────── */

export const fetchRemoteCatalog = callable<[], ApiResponse<{ items: any[]; total: number; loaded: boolean }>>("fetch_remote_catalog");

export const getShelfGames = callable<[{ limit?: number }], ApiResponse<{ games: CatalogItem[]; total: number; loaded: boolean }>>("get_shelf_games");

export const getCuratedShelf = callable<
  [{ platform: string; limit?: number }],
  ApiResponse<{ games: CatalogItem[]; total: number; platform: string }>
>("get_curated_shelf");

export const getPlatformGames = callable<
  [{ platform: string; page?: number; page_size?: number }],
  ApiResponse<{ games: CatalogItem[]; total: number; page: number; has_more: boolean }>
>("get_platform_games");

/* ── 下载 ── */

export type TaskStage =
  | "downloading"
  | "paused"
  | "verifying"
  | "extracting"
  | "importing"
  | "awaiting_steam_sync"
  | "awaiting_verification"
  | "complete"
  | "failed"
  | "cancelled";

export type TaskOutcome = "in_progress" | "success" | "failed" | "paused" | "cancelled" | "needs_action";

export type EngineHealth = {
  status: "healthy" | "degraded" | "disconnected" | "stopped";
  consecutive_failures: number;
  last_success_at: number;
  last_error?: string;
  ready?: boolean;
};

export interface DownloadTask {
  task_id: string; gid: string; game_id: string; game_title: string;
  file_name: string; file_size: number; status: string;
  progress: number; speed: number; completed: number; total: number;
  error: string;
  revision?: number;
  phase?: TaskStage;
  stage?: TaskStage | string;
  outcome?: TaskOutcome;
  allowed_actions?: string[];
  updated_at?: number;
  request_id?: string;
  error_category?: string;
  error_code?: string;
  file_names?: string[];
  failed_archive?: string;
  first_failed_file?: string;
  verify_status?: string;
  staging_dir?: string;
  staging_bytes?: number;
  pending_count?: number;
  active_file?: string;
  file_path?: string;
  rom_path?: string;
  has_extracted_archives?: boolean;
  // 多包与分片信息
  archive_index?: number;
  archive_total?: number;
  archive_name?: string;
  // 自动解压
  extract_task_id?: string;
  extract_status?: string;    // "running" | "complete" | "failed" | "cancelled"
  extract_progress?: number;  // 0–100
  extract_file?: string;      // 当前解压文件名
  extract_error?: string;
  extract_output?: string;    // 解压输出目录
  // Steam 导入
  import_status?: string;     // "discovering" | "need_shortcut" | "importing" | "applying" | "awaiting_steam_sync" | "awaiting_verification" | "config_failed" | "complete" | "failed"
  import_error?: string;
  steam_appid?: number;
  steam_exe?: string;
  compat_tool?: string;
  steam_imported?: boolean;
  verified_playable?: boolean;
  shortcut_candidates?: { appid: number; app_name?: string; exe?: string; launch_options?: string; start_dir?: string }[];
}

/** 把后端、网盘或 aria2 的原始错误转成可操作的中文；已经可读的中文原样保留。 */
export function formatDownloadErrorMessage(raw: string): string {
  const text = String(raw ?? "").replace(/\s+/g, " ").trim();
  if (!text) return "请检查网络或网盘登录状态";

  if (/shareexpirederror|share has expired|share expired|分享已过期|分享已失效/i.test(text)) {
    return "分享链接已过期或已失效，请更换有效分享后再试";
  }
  if (/人机验证|captcha|需要浏览器验证|安全验证|verify\s*required/i.test(text)) {
    return /[\u4e00-\u9fff]/.test(text)
      ? text
      : "当前分享触发人机验证，请先在浏览器中打开该分享链接完成验证后重试";
  }
  if (/百度网盘/.test(text)) {
    const han = text.match(/[\u4e00-\u9fff]/g)?.length ?? 0;
    if (han >= 6 && /请|失败|需要|无效|过期|授权|验证|提取码|限流/.test(text)) return text;
    return "百度网盘访问失败，请在设置中重新授权百度网盘，或确认分享链接有效";
  }
  if (/夸克网盘|\bquark\b/i.test(text)) {
    const han = text.match(/[\u4e00-\u9fff]/g)?.length ?? 0;
    if (han >= 6 && /请|失败|需要|无效|过期|cookie|容量|提取码|限流/i.test(text)) return text;
    return "夸克网盘 Cookie 未配置或已失效，请在设置 → 账号中重新保存夸克 Cookie";
  }
  if (/123\s*云盘|\b123pan\b/i.test(text)) {
    const han = text.match(/[\u4e00-\u9fff]/g)?.length ?? 0;
    if (han >= 6 && /请|失败|需要|无效|过期|提取码|限流|流量|验证/i.test(text)) return text;
    return "123 云盘分享访问受限或流量已达上限，请确认提取码有效或稍后重试";
  }
  if (/城通网盘|\bctfile\b/i.test(text)) {
    const han = text.match(/[\u4e00-\u9fff]/g)?.length ?? 0;
    if (han >= 6 && /请|失败|需要|无效|过期|提取码|密码|限流|队列|验证/i.test(text)) return text;
    return "城通网盘直链获取失败，请检查提取码或稍后重试";
  }
  if (/openlist|alist|直链服务/i.test(text)) {
    const han = text.match(/[\u4e00-\u9fff]/g)?.length ?? 0;
    if (han >= 6 && /请|失败|需要|无效|过期|地址|密码|token|连接/i.test(text)) return text;
    return "OpenList / AList 服务连接或鉴权失败，请检查设置中的服务地址与 Token";
  }
  if (/loginexpirederror|login expired|登录已过期|登录态已过期|登录态失效/i.test(text)) {
    return "网盘登录已过期，请到设置中重新登录后再下载";
  }
  if (/userstatusfreezed|已冻结|status\s*=\s*400/i.test(text)) {
    return /[\u4e00-\u9fff]/.test(text)
      ? text
      : "分享资源或分享者账号异常（HTTP 400），请更换其他游戏来源";
  }
  if (/ssl\/tls|\bssl\b|\btls\b|certificate|证书|status\s*=\s*403|\bhttp\/?\s*403\b|\b403\b/i.test(text)) {
    return "连接被拒绝或证书校验失败（TLS/403），请检查网络和系统时间后重试";
  }
  if (/(?:exe|appimage)\s+not\s+found|解压失败|\b7zz\b|steam\s*(?:shortcut|client|未能识别)|快捷方式/i.test(text)) {
    return /[\u4e00-\u9fff]/.test(text) ? text : "解压完成但未找到可启动的游戏程序或缺少运行环境";
  }
  if (/未找到匹配/.test(text)) {
    return "未找到匹配的文件，请确认分享内容和游戏版本是否一致";
  }
  if (/[\u4e00-\u9fff]/.test(text)) return text;
  return "下载失败，请检查网络或网盘登录状态后重试";
}

export type DownloadVolumeInfo = {
  path: string;
  mount_point?: string;
  volume_id: string;
  label: string;
  is_removable: boolean;
  mounted: boolean;
  total_bytes: number;
  free_bytes: number;
  ok: boolean;
};

export type DownloadPreflight = {
  download_bytes: number | null;
  download_known: boolean;
  install_bytes: number | null;
  install_known: boolean;
  staging_bytes: number | null;
  same_volume: boolean;
  same_volume_peak_bytes: number | null;
  download_volume: DownloadVolumeInfo;
  install_volume: DownloadVolumeInfo;
  sufficient: boolean;
  warnings: string[];
  mounts?: StorageMount[];
  removable_mounts?: StorageMount[];
};

export const downloadPreflight = callable<
  [{
    game_id?: string;
    file_name?: string;
    file_size?: number;
    install_size_bytes?: number;
    platform?: string;
    has_archives?: boolean;
    download_path?: string;
    install_path?: string;
  }],
  ApiResponse<DownloadPreflight>
>("download_preflight");

export const downloadStart = callable<
  [{
    share_url: string;
    file_id?: string;
    file_name?: string;
    file_size?: number;
    game_id?: string;
    game_title?: string;
    access_code?: string;
    openpath?: string;
    platform?: string;
    request_id?: string;
    download_path?: string;
    install_path?: string;
    install_size_bytes?: number;
  }],
  ApiResponse<DownloadTask>
>("download_start");

export const downloadPoll = callable<
  [{ task_id: string }],
  ApiResponse<DownloadTask & { engine_health?: EngineHealth }>
>("download_poll");

export const downloadList = callable<
  [],
  ApiResponse<{ tasks: DownloadTask[]; engine_health?: EngineHealth; server_ts?: number }>
>("download_list");

export const downloadCancel = callable<
  [{ task_id: string; request_id?: string }],
  ApiResponse<{ cancelled: boolean; request_cancelled?: boolean }>
>("download_cancel");

export const getPendingArtwork = callable<
  [{ appid: number }],
  ApiResponse<{ grid?: ArtworkAsset; hero?: ArtworkAsset; logo?: ArtworkAsset } | null>
>("get_pending_artwork");

export const steamCheckImportAccount = callable<[{ task_id: string }], ApiResponse<{ account_id: string }>>("steam_check_import_account");
export const importApplied = callable<
  [{ task_id: string; error?: string; compat_applied?: boolean }],
  ApiResponse<{ ok: boolean; steam_imported?: boolean; verified_playable?: boolean; config_failed?: boolean }>
>("import_applied");

export const downloadPause = callable<
  [{ task_id: string }],
  ApiResponse<DownloadTask>
>("download_pause");

export const downloadResume = callable<
  [{ task_id: string }],
  ApiResponse<DownloadTask>
>("download_resume");

export const downloadRetry = callable<
  [{ task_id: string }],
  ApiResponse<DownloadTask>
>("download_retry");

export const downloadSwitchSource = callable<
  [{ task_id: string; share_url: string; access_code?: string }],
  ApiResponse<DownloadTask>
>("download_switch_source");

export const downloadVerifyArchives = callable<
  [{ task_id: string }],
  ApiResponse<{ verified: boolean; category: string; first_failed_file: string; failed_archive?: string; message: string }>
>("download_verify_archives");

export const downloadExtractCancel = callable<
  [{ task_id: string }],
  ApiResponse<DownloadTask>
>("download_extract_cancel");

export const downloadCleanupStaging = callable<
  [{ task_id: string }],
  ApiResponse<{ freed_bytes: number; task: DownloadTask }>
>("download_cleanup_staging");

export type DownloadCleanupPreviewFile = { path: string; size_bytes: number };
export type DownloadCleanupResult = {
  preview: boolean;
  files?: DownloadCleanupPreviewFile[];
  total_bytes?: number;
  freed_bytes?: number;
  deleted_paths?: string[];
  skipped_details?: { path: string; reason: string }[];
  failed_details?: { path: string; reason: string }[];
  removed_record?: boolean;
};

export const downloadCleanupFiles = callable<
  [{ task_id: string; preview?: boolean; remove_record?: boolean }],
  ApiResponse<DownloadCleanupResult>
>("download_cleanup_files");

export const downloadReplacePackage = callable<
  [{ task_id: string; file_name?: string }],
  ApiResponse<DownloadTask>
>("download_replace_package");

export const downloadReconcileImport = callable<
  [{ task_id: string; appid?: number }],
  ApiResponse<DownloadTask>
>("download_reconcile_import");

/* ── 日志 ── */

export const readLog = callable<
  [{ lines?: number }],
  ApiResponse<{ log: string; total?: number }>
>("read_log");

/* ── 已安装游戏 ── */

export interface InstalledGame {
  game_id: string;
  title: string;
  steam_appid: number;
  install_dir: string;
  size_bytes: number;
  cover_url: string;
  installed_at: string;
}

export const listInstalledGames = callable<[], ApiResponse<{ games: InstalledGame[] }>>("list_installed_games");
export const uninstallGame = callable<[{ game_id: string }], ApiResponse<{ ok: boolean }>>("uninstall_game");
export const installedShortcutAppIds = callable<[], ApiResponse<{ appids: number[] }>>("installed_shortcut_appids");
/** 库 tab 注入诊断上报（写入 plugin.log，便于脱离 CEF console 排查） */
export const logFrontendDiag = callable<[{ message: string }], ApiResponse<{ ok: boolean }>>("log_frontend_diag");

/* ── 稍后再玩 ── */

export type PlayLaterItem = CatalogItem & {
  play_later_id?: string;
  play_later_added_at?: number;
  play_later_updated_at?: number;
};

export const playLaterList = callable<
  [],
  ApiResponse<{ total: number; items: PlayLaterItem[] }>
>("play_later_list");

export const playLaterAdd = callable<
  [{ item: Partial<PlayLaterItem> }],
  ApiResponse<{ added: boolean; message: string; item?: PlayLaterItem }>
>("play_later_add");

export const playLaterRemove = callable<
  [{ item_id: string }],
  ApiResponse<{ removed: boolean; message: string; item_id: string; title?: string; item?: PlayLaterItem }>
>("play_later_remove");

export const PAGE_SIZE = 30;

/* Library workspace */
export type ShortcutCandidate = {
  appid: number;
  app_name: string;
  exe?: string;
  launch_options?: string;
  start_dir?: string;
};
export type LibrarySnapshotStatus = {
  count: number;
  latest_at: string;
  latest_label: string;
  latest_file_count: number;
  reason?: string;
};
export type LibraryGame = InstalledGame & {
  platform?: string; game_type?: string; favorite: boolean; running: boolean;
  playtime_seconds: number; last_played: number; sessions: number;
  available?: boolean;
  availability_status?: "available" | "offline" | "missing_dir" | "missing_exe" | "missing_rom" | "missing_emulator" | "emulator_mismatch";
  availability_reason?: string;
  can_relocate?: boolean;
  managed_files?: boolean;
  rom_path?: string;
  download_bytes?: number;
  install_size_bytes?: number;
  mount_root?: string;
  manual_cover?: boolean;
  manual_overrides?: string[];
  shortcut_link_skipped?: boolean;
  shortcut_candidates?: ShortcutCandidate[];
  snapshot_status?: LibrarySnapshotStatus;
};
export type LaunchInfo = { game_id: string; title: string; appid: number; executable: string; start_dir: string; launch_options: string; compat_tool?: string; token?: string };
export type EmulatorBackupEntry = {
  backup_id: string;
  kind: "config" | "firmware" | "removed_emulator" | "plugin_update";
  platform?: string;
  path: string;
  size_bytes: number;
  created_at: string;
  retention_policy?: string;
  restorable?: boolean;
};
export type EmulatorAffectedGame = {
  game_id: string;
  title: string;
  steam_appid: number;
  steam_exe: string;
  rom_path: string;
  launch_options: string;
  can_auto_repair: boolean;
  reason?: string;
};
export type EmulatorImpactPreview = {
  platform: string;
  current_executable: string;
  affected_games: EmulatorAffectedGame[];
};
export type EmulatorDetail = {
  platform: string; name: string; adapter: string; icon: string; installed: boolean;
  executable: string; install_dir: string; external: boolean;
  checks: { label: string; path: string; ok: boolean }[];
  firmware_files: string[]; guidance: string; backup_count: number; latest_backup: string;
  readiness_stage?: "not_found" | "program_found" | "needs_config" | "needs_launch_verify" | "verified_launch";
  readiness_label?: string;
  launch_verified?: boolean;
  next_step?: string;
};
export const libraryDashboard = callable<[], ApiResponse<{ games: LibraryGame[]; show_playtime: boolean }>>("library_dashboard");
export const libraryFavorite = callable<[{ game_id: string; favorite: boolean }], ApiResponse<{ ok: boolean }>>("library_favorite");
export const libraryForget = callable<[{ game_id: string; remove_shortcut?: boolean }], ApiResponse<{ ok: boolean; remove_shortcut?: boolean }>>("library_forget");
export const libraryLaunchInfo = callable<[{ game_id: string }], ApiResponse<LaunchInfo>>("library_launch_info");
export const libraryRelocateGame = callable<[{ game_id: string; path: string }], ApiResponse<{ ok: boolean; game: LibraryGame }>>("library_relocate_game");
export const libraryLinkShortcut = callable<[{ game_id: string; appid?: number; skip?: boolean; title?: string; cover_url?: string }], ApiResponse<{ ok: boolean; appid?: number; skipped?: boolean; managed_files?: boolean }>>("library_link_shortcut");
export const libraryUpdateEntry = callable<[{ game_id: string; title?: string; cover_url?: string }], ApiResponse<{ ok: boolean; game: LibraryGame }>>("library_update_entry");
export const libraryPrepareRom = callable<[{ platform: string; path: string }], ApiResponse<LaunchInfo>>("library_prepare_rom");
export const libraryCommitImport = callable<[{ token: string; appid: number }], ApiResponse<{ ok: boolean }>>("library_commit_import");
export const emulatorInventory = callable<[], ApiResponse<{ emulators: EmulatorDetail[] }>>("emulator_inventory");
export const emulatorRegisterLocal = callable<[{ platform: string; path: string }], ApiResponse<EmulatorDetail>>("emulator_register_local");
export const emulatorConfigure = callable<[{ platform: string }], ApiResponse<{ ok: boolean; messages: string[]; backup: string }>>("emulator_configure");
export const emulatorRestoreConfig = callable<[{ platform: string; backup: string }], ApiResponse<{ ok: boolean; messages: string[] }>>("emulator_restore_config");
export const emulatorRemove = callable<[{ platform: string }], ApiResponse<{ ok: boolean; message: string; backup: string; appids: number[] }>>("emulator_remove");
export const emulatorPrepareShortcut = callable<[{ platform: string }], ApiResponse<LaunchInfo>>("emulator_prepare_shortcut");
export const emulatorMarkVerified = callable<[{ platform: string }], ApiResponse<EmulatorDetail>>("emulator_mark_verified");
export const emulatorImpactPreview = callable<[{ platform: string; new_executable?: string }], ApiResponse<EmulatorImpactPreview>>("emulator_impact_preview");
export const emulatorRepairShortcuts = callable<[{ platform: string; game_ids?: string[]; confirm: boolean }], ApiResponse<{ updated_count: number; skipped: { game_id: string; reason: string }[]; updated_games: string[] }>>("emulator_repair_shortcuts");
export const emulatorImportFirmware = callable<[{ platform: string; path: string }], ApiResponse<{ ok: boolean; message: string }>>("emulator_import_firmware");
export const toolboxBackupsList = callable<[], ApiResult<{ backups: EmulatorBackupEntry[] }>>("toolbox_backups_list");
export const toolboxBackupDelete = callable<[{ kind: string; backup_id: string; platform?: string }], ApiResult<{ deleted: boolean; freed_bytes: number }>>("toolbox_backup_delete");

/* ── 掌机管家 Toolbox ───────────────────── */

export type StorageOrphanCompat = {
  appid: string | number;
  size_bytes: number;
  has_saves: boolean;
  path: string;
  save_status?: "has_saves" | "unidentified_saves" | "empty_prefix";
  unidentified_count?: number;
  keep_by_default?: boolean;
  volume_id?: string;
  volume_label?: string;
  canonical_path?: string;
  preview_token?: string;
};
export type StorageOrphanShader = {
  appid: string | number;
  size_bytes: number;
  path: string;
  volume_id?: string;
  volume_label?: string;
  canonical_path?: string;
  preview_token?: string;
};
export type StorageLibraryStatus = {
  path: string;
  label?: string;
  volume_id?: string;
  online: boolean;
};
export type StorageQuarantineItem = {
  quarantine_id: string;
  appid: string;
  original_path: string;
  size_bytes: number;
  created_at: string;
};
export type StorageVolume = {
  volume_id: string;
  label: string;
  mount_path: string;
  is_removable: boolean;
  online: boolean;
  disk_total_bytes: number;
  disk_free_bytes: number;
  steam_shadercache_bytes: number;
  steam_compatdata_bytes: number;
  orphaned_shadercache_bytes: number;
  orphaned_compatdata_bytes: number;
  library_paths: string[];
};
export type StorageProton = { name: string; path: string; is_ge: boolean; size_bytes: number };
export type StorageOverview = {
  disk_total_bytes: number;
  disk_free_bytes: number;
  deckharbor_cache_bytes: number;
  deckharbor_downloads_bytes: number;
  deckharbor_snapshots_bytes: number;
  deckharbor_logs_bytes: number;
  steam_shadercache_bytes: number;
  steam_compatdata_bytes: number;
  orphaned_compatdata: StorageOrphanCompat[];
  orphaned_shadercache: StorageOrphanShader[];
  protons: StorageProton[];
  libraries?: StorageLibraryStatus[];
  offline_libraries?: StorageLibraryStatus[];
  volumes?: StorageVolume[];
  quarantine_items?: StorageQuarantineItem[];
  cached?: boolean;
  throttled?: boolean;
};
export type StorageCleanVolumeFreed = { volume_id: string; label: string; freed_bytes: number };
export type StorageCleanDetail = { target?: string; appid?: string; path?: string; reason: string };
export type StorageCleanResult = {
  freed_bytes: number;
  freed_by_volume?: StorageCleanVolumeFreed[];
  cleaned: string[];
  skipped: string[];
  skipped_details?: StorageCleanDetail[];
  failed_details?: StorageCleanDetail[];
  needs_repreview?: boolean;
  quarantined?: StorageQuarantineItem[];
};
export type CoverRepairResult = { total: number; already_ok: number; repaired: number; failed: number; updated_records: number };
export type DiscoveredEmulator = {
  platform: string;
  name: string;
  source: string;
  executable: string;
  launch_args?: string;
  rom_dirs: string[];
  already_configured: boolean;
  readiness_stage?: "not_found" | "program_found" | "needs_config" | "needs_launch_verify" | "verified_launch";
  readiness_label?: string;
};
export type DiscoveredRom = {
  platform: string;
  title: string;
  path: string;
  size_bytes: number;
  ext: string;
  already_imported: boolean;
};
export type SaveSnapshot = {
  snapshot_id: string;
  created_at: string;
  label: string;
  size_bytes: number;
  file_count: number;
  scope?: "game" | "platform";
  affected_games?: string[];
  kind?: "manual" | "auto";
  pinned?: boolean;
};
export type SaveSnapshotGame = {
  game_id: string;
  title: string;
  platform: string;
  save_paths: string[];
  scope?: "game" | "platform";
  affected_games?: string[];
  snapshots: SaveSnapshot[];
  orphaned?: boolean;
  manual_count?: number;
  manual_limit?: number;
  manual_remaining?: number;
  auto_count?: number;
  auto_limit?: number;
  auto_remaining?: number;
};
export type SnapshotRestorePreview = {
  snapshot_id: string;
  label: string;
  created_at: string;
  file_count: number;
  size_bytes: number;
  scope: "game" | "platform";
  affected_games: string[];
  files: string[];
  preview_token: string;
  backup_will_create: boolean;
};
export type ToolboxUpdate = {
  current_version: string;
  latest_version: string;
  has_update: boolean;
  release_name: string;
  release_notes: string;
  release_url: string;
  asset_url: string;
  sha256_url: string;
  asset_size: number;
};

export const toolboxStorageOverview = callable<[{ force?: boolean }?], ApiResult<StorageOverview>>("toolbox_storage_overview");
export const toolboxStorageClean = callable<[{
  targets: string[];
  orphan_appids?: string[];
  orphan_items?: { appid: string; path: string; preview_token?: string; mode?: "quarantine" | "delete" }[];
}], ApiResult<StorageCleanResult>>("toolbox_storage_clean");
export const toolboxStorageQuarantineRestore = callable<[{ quarantine_id: string }], ApiResult<{ restored: boolean; path: string; files: number }>>("toolbox_storage_quarantine_restore");
export const toolboxRepairCovers = callable<[{ force?: boolean }?], ApiResult<CoverRepairResult>>("toolbox_repair_covers");
export const toolboxDiscoverEmulators = callable<[], ApiResult<{ emulators: DiscoveredEmulator[] }>>("toolbox_discover_emulators");
export const toolboxApplyDiscoveredEmulator = callable<[{ platform: string; executable: string; rom_dir?: string }], ApiResult<{ platform: string; configured: boolean }>>("toolbox_apply_discovered_emulator");
export const toolboxScanRoms = callable<[{ platform?: string; limit?: number }?], ApiResult<{ roms: DiscoveredRom[]; scanned_dirs: string[] }>>("toolbox_scan_roms");
export const toolboxSaveSnapshotList = callable<[{ game_id?: string }?], ApiResult<{ games: SaveSnapshotGame[] }>>("toolbox_save_snapshot_list");
export const toolboxSaveSnapshotPreview = callable<[{ game_id: string; snapshot_id: string }], ApiResult<SnapshotRestorePreview>>("toolbox_save_snapshot_preview");
export const toolboxSaveSnapshotCreate = callable<[{ game_id: string; label?: string; pinned?: boolean }], ApiResult<SaveSnapshot>>("toolbox_save_snapshot_create");
export const toolboxSaveSnapshotRestore = callable<[{ game_id: string; snapshot_id: string; expected_token?: string; allow_platform_scope?: boolean }], ApiResult<{ restored_files: number; backup_snapshot_id: string }>>("toolbox_save_snapshot_restore");
export const toolboxSaveSnapshotDelete = callable<[{ game_id: string; snapshot_id: string }], ApiResult<{ deleted: boolean }>>("toolbox_save_snapshot_delete");
export const toolboxSaveSnapshotPin = callable<[{ game_id: string; snapshot_id: string; pinned: boolean }], ApiResult<SaveSnapshot>>("toolbox_save_snapshot_pin");
export const toolboxSaveSnapshotExport = callable<[{ game_id: string; snapshot_id: string; dest_dir?: string }], ApiResult<{ snapshot_id: string; archive_path: string; size_bytes: number }>>("toolbox_save_snapshot_export");
export const toolboxSaveSnapshotRebind = callable<[{ source_game_id: string; target_game_id: string; snapshot_id?: string; confirm: boolean }], ApiResult<{ source_game_id: string; target_game_id: string; moved_count: number }>>("toolbox_save_snapshot_rebind");
export const toolboxCheckUpdate = callable<[], ApiResult<ToolboxUpdate>>("toolbox_check_update");
export const toolboxApplyUpdate = callable<[{ asset_url: string; sha256_url: string; expected_version: string }], ApiResult<{ updated: boolean; version: string; backup_path: string; needs_reload: boolean }>>("toolbox_apply_update");
