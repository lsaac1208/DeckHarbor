import type { LibraryGame } from "./api";
import { getLocale, t } from "./i18n";
export type LibraryFilter = "all" | "recent" | "favorites" | "running";

function compareTitle(a: string, b: string): number {
  const locale = getLocale() === "en" ? "en" : "zh-CN";
  return a.localeCompare(b, locale, { sensitivity: "base", numeric: true });
}

export function selectLibraryGames(games: LibraryGame[], query: string, filter: LibraryFilter, platform: string, sort: string): LibraryGame[] {
  const q = query.trim().toLocaleLowerCase();
  return games.filter(g => !g.game_id.endsWith("_emulator"))
    .filter(g => !q || (g.title || "").toLocaleLowerCase().includes(q))
    .filter(g => platform === "all" || (g.platform || "pc") === platform)
    .filter(g => filter === "all" || (filter === "favorites" ? g.favorite : filter === "running" ? g.running : g.last_played > 0))
    .sort((a, b) => {
      if (sort === "title") return compareTitle(a.title || "", b.title || "");
      if (sort === "playtime") return b.playtime_seconds - a.playtime_seconds;
      if (sort === "installed") return Date.parse(b.installed_at || "1970-01-01") - Date.parse(a.installed_at || "1970-01-01");
      return Number(b.running) - Number(a.running) || b.last_played - a.last_played || compareTitle(a.title || "", b.title || "");
    });
}
export function formatPlaytime(seconds: number): string {
  if (seconds < 60) return seconds > 0 ? t("playtime.under") : t("playtime.none");
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return t("playtime.minutes", { count: minutes });
  return t("playtime.hours", { hours: Math.floor(minutes / 60), minutes: minutes % 60 });
}
