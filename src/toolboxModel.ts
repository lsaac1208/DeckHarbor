export const APP_VERSION = "0.5.3";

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
