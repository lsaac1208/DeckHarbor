export const APP_VERSION = "1.0.4";
const FRONTEND_BUILD_MARKER = "__DECKHARBOR_FRONTEND_BUILD__";
export const FRONTEND_BUILD_ID = /^[0-9a-f]{12}$/.test(FRONTEND_BUILD_MARKER)
  ? FRONTEND_BUILD_MARKER
  : `dev-${APP_VERSION}`;

export const STORAGE_CLEAN_TARGETS = {
  coverCache: "cover_cache",
  logs: "logs",
  orphanedShadercache: "orphaned_shadercache",
  orphanedCompatdata: "orphaned_compatdata",
} as const;

export function formatBytes(bytes: number): string {
  const amount = Number(bytes);
  if (!Number.isFinite(amount) || amount <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let index = 0;
  let value = amount;
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index += 1; }
  const digits = index > 0 ? 1 : 0;
  return `${value.toFixed(digits)} ${units[index]}`;
}

export function diskUsedRatio(total?: number, free?: number): number {
  const capacity = Number(total) || 0;
  if (capacity <= 0) return 0;
  const available = Math.max(0, Math.min(capacity, Number(free) || 0));
  return Math.max(0, Math.min(1, (capacity - available) / capacity));
}

export function orphanHasSaves(item: { has_saves?: boolean } | null | undefined): boolean {
  return item?.has_saves === true;
}

export function orphanSaveStatus(
  item: { has_saves?: boolean; save_status?: string; unidentified_count?: number } | null | undefined,
): "has_saves" | "unidentified_saves" | "empty_prefix" {
  if (item?.save_status === "has_saves" || item?.has_saves === true) return "has_saves";
  if (item?.save_status === "unidentified_saves" || Number(item?.unidentified_count || 0) > 0) {
    return "unidentified_saves";
  }
  return "empty_prefix";
}

export function pickRemovableMount<T extends { path?: string; is_removable?: boolean; mounted?: boolean }>(
  mounts: readonly T[] | null | undefined,
): T | null {
  if (!mounts?.length) return null;
  const removable = mounts.find(m => Boolean(m?.path) && m?.is_removable !== false && m?.mounted !== false);
  return removable ?? null;
}

export function buildOrphanCleanPayload(
  targets: string[],
  items: readonly { appid: string | number; path: string; canonical_path?: string; preview_token?: string }[],
  mode: "quarantine" | "delete" = "quarantine",
) {
  return {
    targets,
    orphan_items: items.map(item => ({
      appid: String(item.appid),
      path: String(item.canonical_path || item.path),
      preview_token: item.preview_token,
      mode,
    })),
  };
}

export function buildSnapshotRestorePayload(
  gameId: string,
  snapshotId: string,
  preview: { preview_token?: string; scope?: "game" | "platform" },
) {
  return {
    game_id: gameId,
    snapshot_id: snapshotId,
    expected_token: preview.preview_token,
    allow_platform_scope: preview.scope === "platform",
  };
}

export function unimportedRoms<T extends { already_imported?: boolean }>(roms: readonly T[]): T[] {
  return roms.filter(rom => rom.already_imported !== true);
}

export function toggleSelected(selected: readonly string[], id: string): string[] {
  return selected.includes(id) ? selected.filter(item => item !== id) : [...selected, id];
}

export function summarizeImports(results: readonly { ok: boolean }[]): { ok: number; fail: number } {
  return results.reduce((summary, item) => {
    if (item.ok) summary.ok += 1;
    else summary.fail += 1;
    return summary;
  }, { ok: 0, fail: 0 });
}

export function updateReady(info: { has_update?: boolean; asset_url?: string; sha256_url?: string; latest_version?: string } | null | undefined): boolean {
  if (!info?.has_update) return false;
  return Boolean(info.asset_url && info.sha256_url && info.latest_version);
}
