import { ActionButton as ButtonItem, SelectField as DropdownItem, UIStyles, PageHeader, ConfirmModal } from "./ui";
import { TextField, Focusable, SteamSpinner, Navigation, showModal } from "@decky/ui";
import { toaster } from "@decky/api";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { libraryDashboard, libraryFavorite, libraryForget, uninstallGame, toolboxRepairCovers, toolboxSaveSnapshotCreate } from "./api";
import type { LibraryGame } from "./api";
import { launchLibraryGame, announceLibraryChange, requireData } from "./steamLaunch";
import { selectLibraryGames, formatPlaytime } from "./libraryModel";
import type { LibraryFilter } from "./libraryModel";
import { EMU_MANAGER_ROUTE, LIBRARY_ROUTE } from "./routes";
import { useI18n } from "./i18n";
import { formatBytes } from "./toolboxModel";

export default function LibraryDashboard({ compact = false }: { compact?: boolean }) {
  const { t, locale } = useI18n();
  const [games, setGames] = useState<LibraryGame[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<LibraryFilter>("all");
  const [platform, setPlatform] = useState("all");
  const [sort, setSort] = useState("recent");
  const [showPlaytime, setShowPlaytime] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [repairing, setRepairing] = useState(false);
  const [brokenCovers, setBrokenCovers] = useState<Record<string, boolean>>({});
  const [coverStamp, setCoverStamp] = useState(0);
  const [snapped, setSnapped] = useState<Record<string, boolean>>({});
  const generation = useRef(0);
  const loadBusy = useRef(false);
  const actionBusy = useRef(false);
  const load = useCallback(async () => {
    if (loadBusy.current) return;
    loadBusy.current = true;
    const token = generation.current;
    try {
      const data = requireData(await libraryDashboard());
      if (token !== generation.current) return;
      setGames(data.games); setShowPlaytime(data.show_playtime); setError("");
    } catch (e: unknown) { if (token === generation.current) setError(e instanceof Error ? e.message : t("library.loadFailed")); }
    finally { loadBusy.current = false; if (token === generation.current) setLoading(false); }
  }, [t]);
  useEffect(() => {
    void load();
    const changed = () => { if (document.visibilityState !== "hidden") void load(); };
    const onVisible = () => { if (document.visibilityState === "visible") void load(); };
    window.addEventListener("newfreedeck-installed-changed", changed);
    window.addEventListener("newfreedeck-settings-changed", changed);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      ++generation.current;
      window.removeEventListener("newfreedeck-installed-changed", changed);
      window.removeEventListener("newfreedeck-settings-changed", changed);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [load]);
  const visible = useMemo(() => selectLibraryGames(games, query, filter, platform, sort), [games, query, filter, platform, sort]);
  const platforms = useMemo(() => [...new Set(games.filter(g => !g.game_id.endsWith("_emulator")).map(g => g.platform || "pc"))].sort((a, b) => a.localeCompare(b, locale)), [games, locale]);
  const act = async (game: LibraryGame, operation: () => Promise<void>) => {
    if (actionBusy.current) return;
    actionBusy.current = true; setBusy(game.game_id);
    try { await operation(); await load(); }
    catch (e: unknown) { toaster.toast({ title: game.title || t("library.title"), body: e instanceof Error ? e.message : t("library.actionFailed") }); }
    finally { actionBusy.current = false; setBusy(null); }
  };
  const remove = (game: LibraryGame, files: boolean) => {
    const modal = showModal(<ConfirmModal strTitle={files ? t("library.uninstallTitle") : t("library.forgetTitle")}
      strDescription={files ? t("library.uninstallBody", { title: game.title }) : t("library.forgetBody", { title: game.title })}
      strOKButtonText={files ? t("library.uninstallOk") : t("library.remove")} strCancelButtonText={t("library.keep")}
      onCancel={() => modal.Close()} onOK={() => { modal.Close(); void act(game, async () => {
        requireData(await (files ? uninstallGame : libraryForget)({ game_id: game.game_id }));
        if (game.steam_appid) {
          try {
            const apps = (window as unknown as { SteamClient?: { Apps?: { RemoveShortcut?: (id: number) => Promise<void> } } }).SteamClient?.Apps;
            if (!apps?.RemoveShortcut) throw new Error("Steam API unavailable");
            await apps.RemoveShortcut(game.steam_appid >>> 0);
          }
          catch { toaster.toast({ title: t("library.removed"), body: t("library.shortcutLeft") }); }
        }
        announceLibraryChange();
      }); }} />);
  };
  const repairCovers = async () => {
    if (repairing || actionBusy.current) return;
    setRepairing(true);
    try {
      const result = requireData(await toolboxRepairCovers({}));
      toaster.toast({
        title: t("library.repairCovers"),
        body: t("library.repairCoversDone", { repaired: result.repaired, ok: result.already_ok, failed: result.failed }),
      });
      setCoverStamp(Date.now());
      setBrokenCovers({});
      await load();
    } catch (e: unknown) {
      toaster.toast({ title: t("library.repairCovers"), body: e instanceof Error ? e.message : t("library.actionFailed") });
    } finally { setRepairing(false); }
  };
  const coverSrc = (url: string) => !url || !coverStamp || url.startsWith("data:") ? url : `${url}${url.includes("?") ? "&" : "?"}v=${coverStamp}`;
  const installed = games.filter(g => !g.game_id.endsWith("_emulator"));
  return <div className={`nfd-ui nfd-dashboard${compact ? " nfd-qam-library" : ""}`}>
    <UIStyles />
    <PageHeader title={t("library.title")} subtitle={t("library.subtitle", { count: installed.length, running: installed.filter(g => g.running).length })}
      actions={<><ButtonItem disabled={repairing || !!busy} onClick={() => void repairCovers()}>{repairing ? t("library.repairingCovers") : t("library.repairCovers")}</ButtonItem><ButtonItem onClick={() => Navigation.Navigate(EMU_MANAGER_ROUTE)}>{t("library.emulators")}</ButtonItem><ButtonItem onClick={() => Navigation.Navigate(LIBRARY_ROUTE)}>{t("library.discover")}</ButtonItem><ButtonItem onClick={() => void load()}>{t("library.refresh")}</ButtonItem></>} />
    <div className="nfd-search"><TextField label={t("library.search")} value={query} onChange={e => setQuery(e.target.value)} /></div>
    <div className="nfd-library-filters">
      <DropdownItem label={t("library.view")} selectedOption={filter} rgOptions={[{ data: "all", label: t("library.allGames") }, { data: "recent", label: t("library.recent") }, { data: "favorites", label: t("library.favorites") }, { data: "running", label: t("library.running") }]} onChange={o => setFilter(o.data as LibraryFilter)} />
      <DropdownItem label={t("library.platform")} selectedOption={platform} rgOptions={[{ data: "all", label: t("library.allPlatforms") }, ...platforms.map(p => ({ data: p, label: p.toUpperCase() }))]} onChange={o => setPlatform(String(o.data))} />
      <DropdownItem label={t("library.sort")} selectedOption={sort} rgOptions={[{ data: "recent", label: t("library.sortRecent") }, { data: "title", label: t("library.sortTitle") }, { data: "playtime", label: t("library.sortPlaytime") }, { data: "installed", label: t("library.sortInstalled") }]} onChange={o => setSort(String(o.data))} />
    </div>
    {error && <div role="alert" className="nfd-message is-error">{error}<ButtonItem onClick={() => void load()}>{t("common.retry")}</ButtonItem></div>}
    {loading ? <SteamSpinner style={{ width: 36, height: 36, margin: "40px auto" }} /> : !visible.length ? <div className="nfd-empty">{t("library.empty")}</div> : null}
    <Focusable className="nfd-library-items" flow-children="column">
      {visible.map(game => <Focusable key={game.game_id} className="nfd-library-row" flow-children="row">
        <div className="nfd-game-summary" role="button" onClick={() => { if (!busy && !game.running && game.available !== false) void act(game, () => launchLibraryGame(game.game_id)); }}>
          {game.cover_url && !brokenCovers[`${game.game_id}|${game.cover_url}`] ? <img className="nfd-game-cover" src={coverSrc(game.cover_url)} alt="" loading="lazy" onError={() => setBrokenCovers(current => ({ ...current, [`${game.game_id}|${game.cover_url}`]: true }))} /> : <div className="nfd-game-cover">{(game.platform || "PC").toUpperCase()}</div>}
          <div className="nfd-game-copy"><div className="nfd-game-title">{game.title || game.game_id}{snapped[game.game_id] && <span className="nfd-badge">{t("library.snapshotted")}</span>}</div><div className="nfd-muted">{game.running ? t("library.runningNow") : game.available === false ? t("library.missing") : (game.platform || "PC").toUpperCase()}{game.favorite ? ` · ${t("library.favoriteMark")}` : ""}</div>
            {showPlaytime && <div className="nfd-muted">{t("library.playtime", { time: formatPlaytime(game.playtime_seconds) })}</div>}
            <div className="nfd-muted">{game.last_played ? t("library.lastPlayed", { date: new Date(game.last_played * 1000).toLocaleDateString(locale) }) : t("library.never")}</div>
          </div>
        </div>
        <div className="nfd-game-actions">
          <ButtonItem className="is-primary" disabled={!!busy || game.running || game.available === false} onClick={() => void act(game, () => launchLibraryGame(game.game_id))}>{busy === game.game_id ? t("library.working") : game.running ? t("library.runningNow") : t("library.launch")}</ButtonItem>
          <ButtonItem disabled={!!busy} onClick={() => void act(game, async () => {
            const snap = requireData(await toolboxSaveSnapshotCreate({ game_id: game.game_id }));
            setSnapped(current => ({ ...current, [game.game_id]: true }));
            toaster.toast({ title: t("library.snapshotOk"), body: formatBytes(snap.size_bytes) });
          })}>{t("library.snapshot")}</ButtonItem>
          <ButtonItem disabled={!!busy} onClick={() => void act(game, async () => { requireData(await libraryFavorite({ game_id: game.game_id, favorite: !game.favorite })); })}>{game.favorite ? t("library.unfavorite") : t("library.favorite")}</ButtonItem>
          <ButtonItem disabled={!!busy || !game.steam_appid} onClick={() => Navigation.Navigate(`/library/app/${game.steam_appid >>> 0}`)}>{t("library.steam")}</ButtonItem>
          <ButtonItem disabled={!!busy || game.running} onClick={() => remove(game, false)}>{t("library.forget")}</ButtonItem>
          {game.managed_files !== false && <ButtonItem disabled={!!busy || game.running || game.available === false} onClick={() => remove(game, true)}>{t("library.uninstall")}</ButtonItem>}
        </div>
      </Focusable>)}
    </Focusable>
    {showPlaytime && <p className="nfd-muted" style={{ marginTop: 20 }}>{t("library.playtimeNote")}</p>}
  </div>;
}
