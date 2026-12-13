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
  uploaded?: { file_name: string; local_path: string; remote_file_id?: string; size: number }[];
  downloaded?: { file_name: string; extracted_to: string; size: number }[];
  count: number;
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
  ApiResponse<{ deleted: string; deleted_paths?: string[]; skipped?: string }>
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
  [{ task_id: string; appid: number }],
  ApiResponse<{ appid: number; task_id: string }>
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
export const cloudSaveDownload = callable<[{ game_id?: string }?], ApiResponse<CloudSaveResult>>("cloud_save_download");
export const cloudSaveHistory = callable<[], ApiResponse<{ records: CloudSaveRecord[] }>>("cloud_save_history");

/* ── 云存档 自动同步 callable ──────────── */

export type SyncLaunchResult = {
  status: "ok" | "offline" | "cloud_newer" | "conflict" | "first_play";
  files_down?: number;
  files_up?: number;
  message?: string;
  cloud_files?: { name: string; md5: string }[];
  local_files?: { name: string; md5: string }[];
};

export type SyncExitResult = {
  status: "ok" | "offline" | "pending" | "no_change";
  files_up?: number;
  count?: number;
  message?: string;
};

export const cloudSaveSyncOnLaunch = callable<
  [{ game_id?: string; appid?: number }],
  ApiResponse<SyncLaunchResult>
>("cloud_save_sync_on_launch");

export const cloudSaveSyncOnExit = callable<
  [{ game_id?: string; appid?: number }],
  ApiResponse<SyncExitResult>
>("cloud_save_sync_on_exit");

export const cloudSaveResolveConflict = callable<
  [{ game_id: string; choice: "use_cloud" | "keep_local" }],
  ApiResponse<{ status: string; chosen: string }>
>("cloud_save_resolve_conflict");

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

export interface DownloadTask {
  task_id: string; gid: string; game_id: string; game_title: string;
  file_name: string; file_size: number; status: string;
  progress: number; speed: number; completed: number; total: number;
  error: string;
  pending_count?: number;
  active_file?: string;
  file_path?: string;
  rom_path?: string;
  has_extracted_archives?: boolean;
  // 自动解压
  extract_task_id?: string;
  extract_status?: string;    // "running" | "complete" | "failed"
  extract_progress?: number;  // 0–100
  extract_file?: string;      // 当前解压文件名
  extract_error?: string;
  extract_output?: string;    // 解压输出目录
  // Steam 导入
  import_status?: string;     // "discovering" | "importing" | "applying" | "complete" | "failed"
  import_error?: string;
  steam_appid?: number;
  steam_exe?: string;
  compat_tool?: string;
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

export const downloadStart = callable<
  [{ share_url: string; file_id?: string; file_name?: string; file_size?: number;
     game_id?: string; game_title?: string; access_code?: string;
     openpath?: string; platform?: string }],
  ApiResponse<DownloadTask>
>("download_start");

export const downloadPoll = callable<
  [{ task_id: string }],
  ApiResponse<DownloadTask>
>("download_poll");

export const downloadList = callable<
  [],
  ApiResponse<{ tasks: DownloadTask[] }>
>("download_list");

export const downloadCancel = callable<
  [{ task_id: string }],
  ApiResponse<{ cancelled: boolean }>
>("download_cancel");

export const getPendingArtwork = callable<
  [{ appid: number }],
  ApiResponse<{ grid?: ArtworkAsset; hero?: ArtworkAsset; logo?: ArtworkAsset } | null>
>("get_pending_artwork");

export const importApplied = callable<
  [{ task_id: string; error?: string }],
  ApiResponse<{ ok: boolean }>
>("import_applied");

export const downloadPause = callable<
  [{ task_id: string }],
  ApiResponse<DownloadTask>
>("download_pause");

export const downloadResume = callable<
  [{ task_id: string }],
  ApiResponse<DownloadTask>
>("download_resume");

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
export type LibraryGame = InstalledGame & {
  platform?: string; game_type?: string; favorite: boolean; running: boolean;
  playtime_seconds: number; last_played: number; sessions: number;
  available?: boolean; managed_files?: boolean; rom_path?: string;
};
export type LaunchInfo = { game_id: string; title: string; appid: number; executable: string; start_dir: string; launch_options: string; compat_tool?: string; token?: string };
export type EmulatorDetail = {
  platform: string; name: string; adapter: string; icon: string; installed: boolean;
  executable: string; install_dir: string; external: boolean;
  checks: { label: string; path: string; ok: boolean }[];
  firmware_files: string[]; guidance: string; backup_count: number; latest_backup: string;
};
export const libraryDashboard = callable<[], ApiResponse<{ games: LibraryGame[]; show_playtime: boolean }>>("library_dashboard");
export const libraryFavorite = callable<[{ game_id: string; favorite: boolean }], ApiResponse<{ ok: boolean }>>("library_favorite");
export const libraryForget = callable<[{ game_id: string }], ApiResponse<{ ok: boolean }>>("library_forget");
export const libraryLaunchInfo = callable<[{ game_id: string }], ApiResponse<LaunchInfo>>("library_launch_info");
export const libraryLinkShortcut = callable<[{ game_id: string; appid: number }], ApiResponse<{ ok: boolean }>>("library_link_shortcut");
export const libraryPrepareRom = callable<[{ platform: string; path: string }], ApiResponse<LaunchInfo>>("library_prepare_rom");
export const libraryCommitImport = callable<[{ token: string; appid: number }], ApiResponse<{ ok: boolean }>>("library_commit_import");
export const emulatorInventory = callable<[], ApiResponse<{ emulators: EmulatorDetail[] }>>("emulator_inventory");
export const emulatorRegisterLocal = callable<[{ platform: string; path: string }], ApiResponse<EmulatorDetail>>("emulator_register_local");
export const emulatorConfigure = callable<[{ platform: string }], ApiResponse<{ ok: boolean; messages: string[]; backup: string }>>("emulator_configure");
export const emulatorRestoreConfig = callable<[{ platform: string; backup: string }], ApiResponse<{ ok: boolean; messages: string[] }>>("emulator_restore_config");
export const emulatorRemove = callable<[{ platform: string }], ApiResponse<{ ok: boolean; message: string; backup: string; appids: number[] }>>("emulator_remove");
export const emulatorPrepareShortcut = callable<[{ platform: string }], ApiResponse<LaunchInfo>>("emulator_prepare_shortcut");

export const emulatorImportFirmware = callable<[{ platform: string; path: string }], ApiResponse<{ ok: boolean; message: string }>>("emulator_import_firmware");

/* ── 掌机管家 Toolbox ───────────────────── */

export type StorageOrphanCompat = { appid: string | number; size_bytes: number; has_saves: boolean; path: string };
export type StorageOrphanShader = { appid: string | number; size_bytes: number; path: string };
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
};
export type StorageCleanResult = { freed_bytes: number; cleaned: string[]; skipped: string[] };
export type CoverRepairResult = { total: number; already_ok: number; repaired: number; failed: number; updated_records: number };
export type DiscoveredEmulator = {
  platform: string;
  name: string;
  source: string;
  executable: string;
  launch_args?: string;
  rom_dirs: string[];
  already_configured: boolean;
};
export type DiscoveredRom = {
  platform: string;
  title: string;
  path: string;
  size_bytes: number;
  ext: string;
  already_imported: boolean;
};
export type SaveSnapshot = { snapshot_id: string; created_at: string; label: string; size_bytes: number; file_count: number };
export type SaveSnapshotGame = { game_id: string; title: string; platform: string; save_paths: string[]; snapshots: SaveSnapshot[] };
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

export const toolboxStorageOverview = callable<[], ApiResult<StorageOverview>>("toolbox_storage_overview");
export const toolboxStorageClean = callable<[{ targets: string[]; orphan_appids?: string[] }], ApiResult<StorageCleanResult>>("toolbox_storage_clean");
export const toolboxRepairCovers = callable<[{ force?: boolean }?], ApiResult<CoverRepairResult>>("toolbox_repair_covers");
export const toolboxDiscoverEmulators = callable<[], ApiResult<{ emulators: DiscoveredEmulator[] }>>("toolbox_discover_emulators");
export const toolboxApplyDiscoveredEmulator = callable<[{ platform: string; executable: string; rom_dir?: string }], ApiResult<{ platform: string; configured: boolean }>>("toolbox_apply_discovered_emulator");
export const toolboxScanRoms = callable<[{ platform?: string; limit?: number }?], ApiResult<{ roms: DiscoveredRom[]; scanned_dirs: string[] }>>("toolbox_scan_roms");
export const toolboxSaveSnapshotList = callable<[{ game_id?: string }?], ApiResult<{ games: SaveSnapshotGame[] }>>("toolbox_save_snapshot_list");
export const toolboxSaveSnapshotCreate = callable<[{ game_id: string; label?: string }], ApiResult<SaveSnapshot>>("toolbox_save_snapshot_create");
export const toolboxSaveSnapshotRestore = callable<[{ game_id: string; snapshot_id: string }], ApiResult<{ restored_files: number; backup_snapshot_id: string }>>("toolbox_save_snapshot_restore");
export const toolboxSaveSnapshotDelete = callable<[{ game_id: string; snapshot_id: string }], ApiResult<{ deleted: boolean }>>("toolbox_save_snapshot_delete");
export const toolboxCheckUpdate = callable<[], ApiResult<ToolboxUpdate>>("toolbox_check_update");
export const toolboxApplyUpdate = callable<[{ asset_url: string; sha256_url: string; expected_version: string }], ApiResult<{ updated: boolean; version: string; backup_path: string; needs_reload: boolean }>>("toolbox_apply_update");
