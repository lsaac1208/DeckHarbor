import { ActionButton as ButtonItem, ActionGrid, SelectField as DropdownItem, UIStyles, PageHeader, ConfirmModal } from "./ui";
import { TextField, Focusable, SteamSpinner, Navigation, showModal } from "@decky/ui";
import { addEventListener, openFilePicker, FileSelectionType, removeEventListener, toaster } from "@decky/api";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  libraryDashboard,
  libraryFavorite,
  libraryForget,
  libraryLinkShortcut,
  libraryRelocateGame,
  libraryUpdateEntry,
  uninstallGame,
  toolboxRepairCovers,
  toolboxSaveSnapshotCreate,
} from "./api";
import { setInstalledGamesSnapshot } from "./downloadStore";
import type { LibraryGame } from "./api";
import { launchLibraryGame, announceLibraryChange, requireData } from "./steamLaunch";
import { selectLibraryGames, formatPlaytime, hasActiveLibraryFilters, resolveLibraryPrimaryAction } from "./libraryModel";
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
      setGames(data.games);
      setInstalledGamesSnapshot(data.games);
      setShowPlaytime(data.show_playtime);
      setError("");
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
    const onRunningChanged = addEventListener<[string[]]>("game_running_changed", () => {
      void load();
    });
    return () => {
      ++generation.current;
      window.removeEventListener("newfreedeck-installed-changed", changed);
      window.removeEventListener("newfreedeck-settings-changed", changed);
      document.removeEventListener("visibilitychange", onVisible);
      removeEventListener("game_running_changed", onRunningChanged);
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
  const remove = (game: LibraryGame, mode: "forget_only" | "forget_with_shortcut" | "uninstall_files") => {
    const isUninstall = mode === "uninstall_files";
    const withShortcut = mode === "forget_with_shortcut";
    const title = isUninstall
      ? t("library.uninstallTitle")
      : withShortcut ? t("library.forgetWithShortcutTitle") : t("library.forgetTitle");
    const desc = isUninstall
      ? t("library.uninstallBody", { title: game.title })
      : withShortcut ? t("library.forgetWithShortcutBody", { title: game.title }) : t("library.forgetBody", { title: game.title });
    const okLabel = isUninstall
      ? t("library.uninstallOk")
      : withShortcut ? t("library.forgetWithShortcut") : t("library.remove");
    const modal = showModal(<ConfirmModal strTitle={title}
      strDescription={desc}
      strOKButtonText={okLabel} strCancelButtonText={t("library.keep")}
      onCancel={() => modal.Close()} onOK={() => { modal.Close(); void act(game, async () => {
        const apps = (window as unknown as { SteamClient?: { Apps?: { RemoveShortcut?: (id: number) => Promise<void> } } }).SteamClient?.Apps;
        if (withShortcut) {
          if (game.steam_appid) {
            if (!apps?.RemoveShortcut) throw new Error(t("library.shortcutLeft"));
            await apps.RemoveShortcut(game.steam_appid >>> 0);
          }
          requireData(await libraryForget({ game_id: game.game_id, remove_shortcut: true }));
        } else if (isUninstall) {
          requireData(await uninstallGame({ game_id: game.game_id }));
          if (game.steam_appid) {
            try {
              if (!apps?.RemoveShortcut) throw new Error("Steam API unavailable");
              await apps.RemoveShortcut(game.steam_appid >>> 0);
            }
            catch { toaster.toast({ title: t("library.removed"), body: t("library.shortcutLeft") }); }
          }
        } else {
          requireData(await libraryForget({ game_id: game.game_id, remove_shortcut: false }));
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
  const relocateGame = async (game: LibraryGame) => {
    const startDir = game.install_dir && game.availability_status !== "missing_dir" && game.availability_status !== "offline"
      ? game.install_dir
      : "/home/deck";
    let picked = "";
    try {
      const res = await openFilePicker(FileSelectionType.FILE, startDir, true, true);
      picked = String(res?.realpath || res?.path || "").trim();
    } catch {
      return;
    }
    if (!picked) return;
    await act(game, async () => {
      requireData(await libraryRelocateGame({ game_id: game.game_id, path: picked }));
      announceLibraryChange();
      toaster.toast({ title: game.title || game.game_id, body: t("library.relocated") });
    });
  };

  const openShortcutLinkModal = (game: LibraryGame) => {
    const candidates = game.shortcut_candidates || [];
    const modal = showModal(<ConfirmModal
      strTitle={t("library.linkShortcut")}
      strOKButtonText={t("library.candidateSkip")}
      strCancelButtonText={t("common.cancel")}
      onCancel={() => modal.Close()}
      onOK={() => {
        modal.Close();
        void act(game, async () => {
          requireData(await libraryLinkShortcut({ game_id: game.game_id, skip: true }));
          announceLibraryChange();
          toaster.toast({ title: game.title || game.game_id, body: t("library.shortcutSkipped") });
        });
      }}
      strDescription={
        <Focusable flow-children="column" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <div className="nfd-muted">{t("library.candidatesTitle")}</div>
          {candidates.map(cand => (
            <div key={cand.appid} style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, padding: "8px 10px", background: "#152231", borderRadius: 6 }}>
              <div style={{ minWidth: 0, flex: 1 }}>
                <div style={{ fontWeight: 600 }}>{cand.app_name || `AppID ${cand.appid}`}</div>
                <div className="nfd-path">{cand.exe || ""} · AppID {cand.appid >>> 0}</div>
              </div>
              <ButtonItem className="is-primary" onClick={() => {
                modal.Close();
                void act(game, async () => {
                  requireData(await libraryLinkShortcut({ game_id: game.game_id, appid: cand.appid >>> 0 }));
                  announceLibraryChange();
                  toaster.toast({ title: game.title || game.game_id, body: t("library.shortcutLinked") });
                });
              }}>{t("library.candidateBind")}</ButtonItem>
            </div>
          ))}
        </Focusable>
      }
    />);
  };

  const openEditModal = (game: LibraryGame) => {
    function EntryEditor({ close }: { close: () => void }) {
      const [titleVal, setTitleVal] = useState(game.title || "");
      const [coverVal, setCoverVal] = useState(game.cover_url || "");
      return (
        <ConfirmModal
          strTitle={t("library.editEntry")}
          strOKButtonText={t("library.saveEdit")}
          strCancelButtonText={t("common.cancel")}
          onCancel={close}
          onOK={() => {
            close();
            void act(game, async () => {
              requireData(await libraryUpdateEntry({
                game_id: game.game_id,
                title: titleVal.trim() || undefined,
                cover_url: coverVal.trim(),
              }));
              setCoverStamp(Date.now());
              setBrokenCovers({});
              toaster.toast({ title: titleVal.trim() || game.title, body: t("library.editSaved") });
            });
          }}
          strDescription={
            <Focusable flow-children="column" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <TextField label={t("library.editTitle")} value={titleVal} onChange={e => setTitleVal(e.target.value)} />
              <TextField label={t("library.editCover")} value={coverVal} onChange={e => setCoverVal(e.target.value)} />
            </Focusable>
          }
        />
      );
    }
    const modal = showModal(<EntryEditor close={() => modal.Close()} />);
  };

  const openMoreModal = (game: LibraryGame) => {
    const snapCount = Number(game.snapshot_status?.count || 0);
    const snapText = snapCount > 0
      ? `${t("library.snapshotCount", { count: snapCount })}${game.snapshot_status?.latest_at ? ` · ${game.snapshot_status.latest_at.slice(0, 16).replace("T", " ")}` : ""}`
      : (game.snapshot_status?.reason || (snapped[game.game_id] ? t("library.snapshotted") : t("library.snapshotNone")));

    const modal = showModal(<ConfirmModal
      strTitle={t("library.moreTitle", { title: game.title || game.game_id })}
      strOKButtonText={t("common.back")}
      strCancelButtonText={t("common.cancel")}
      onOK={() => modal.Close()}
      onCancel={() => modal.Close()}
      strDescription={
        <Focusable flow-children="column" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {game.availability_reason && <div className="nfd-message is-error" style={{ margin: 0 }}>{game.availability_reason}</div>}
          <div className="nfd-muted">{snapText}</div>
          {game.managed_files === false && <div className="nfd-muted">{t("library.unmanagedNotice")}</div>}
          <ActionGrid columns={2}>
            <ButtonItem disabled={!!busy || game.running} onClick={() => {
              modal.Close();
              void act(game, async () => {
                const snap = requireData(await toolboxSaveSnapshotCreate({ game_id: game.game_id }));
                setSnapped(current => ({ ...current, [game.game_id]: true }));
                toaster.toast({ title: t("library.snapshotOk"), body: formatBytes(snap.size_bytes) });
              });
            }}>{t("library.snapshot")}</ButtonItem>
            <ButtonItem disabled={!!busy} onClick={() => {
              modal.Close();
              void act(game, async () => { requireData(await libraryFavorite({ game_id: game.game_id, favorite: !game.favorite })); });
            }}>{game.favorite ? t("library.unfavorite") : t("library.favorite")}</ButtonItem>
            {!!game.steam_appid && <ButtonItem disabled={!!busy} onClick={() => {
              modal.Close();
              Navigation.Navigate(`/library/app/${game.steam_appid >>> 0}`);
            }}>{t("library.steam")}</ButtonItem>}
            {(game.can_relocate || game.availability_status !== "offline") && (
              <ButtonItem disabled={!!busy || game.running} onClick={() => {
                modal.Close();
                void relocateGame(game);
              }}>{t("library.relocate")}</ButtonItem>
            )}
            {(game.shortcut_candidates?.length || 0) > 0 && (
              <ButtonItem disabled={!!busy} onClick={() => {
                modal.Close();
                openShortcutLinkModal(game);
              }}>{t("library.linkShortcut")}</ButtonItem>
            )}
            <ButtonItem disabled={!!busy} onClick={() => {
              modal.Close();
              openEditModal(game);
            }}>{t("library.editEntry")}</ButtonItem>
            <ButtonItem disabled={!!busy || game.running} onClick={() => {
              modal.Close();
              remove(game, "forget_only");
            }}>{t("library.forget")}</ButtonItem>
            {!!game.steam_appid && (
              <ButtonItem disabled={!!busy || game.running} onClick={() => {
                modal.Close();
                remove(game, "forget_with_shortcut");
              }}>{t("library.forgetWithShortcut")}</ButtonItem>
            )}
            {game.managed_files !== false && (
              <ButtonItem className="is-danger" disabled={!!busy || game.running || game.available === false} onClick={() => {
                modal.Close();
                remove(game, "uninstall_files");
              }}>{t("library.uninstall")}</ButtonItem>
            )}
          </ActionGrid>
        </Focusable>
      }
    />);
  };

  const resetFilters = () => {
    setQuery("");
    setFilter("all");
    setPlatform("all");
    setSort("recent");
  };
  const filtersActive = hasActiveLibraryFilters(query, filter, platform, sort);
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
    {filtersActive && (
      <div className="nfd-filter-bar" role="status">
        <span className="nfd-muted">{t("library.filterSummary", { shown: visible.length, total: installed.length })}</span>
        <ButtonItem onClick={resetFilters}>{t("library.resetFilters")}</ButtonItem>
      </div>
    )}
    {error && <div role="alert" className="nfd-message is-error">{error}<ButtonItem onClick={() => void load()}>{t("common.retry")}</ButtonItem></div>}
    {loading ? <SteamSpinner style={{ width: 36, height: 36, margin: "40px auto" }} /> : !installed.length ? (
      <div className="nfd-empty">{t("library.emptyLibrary")}</div>
    ) : !visible.length ? (
      <div className="nfd-empty">
        <div>{t("library.emptyFiltered")}</div>
        <div style={{ marginTop: 10, display: "inline-block" }}><ButtonItem onClick={resetFilters}>{t("library.resetFilters")}</ButtonItem></div>
      </div>
    ) : null}
    <Focusable className="nfd-library-items" flow-children="column">
      {visible.map(game => {
        const primaryAction = resolveLibraryPrimaryAction(game);
        const snapCount = Number(game.snapshot_status?.count || 0);
        const hasSnap = snapCount > 0 || !!snapped[game.game_id];
        const statusText = game.running
          ? t("library.runningNow")
          : game.available === false
            ? (game.availability_reason || (game.availability_status === "offline" ? t("library.offlineTag") : t("library.missing")))
            : (game.platform || "PC").toUpperCase();
        const sizeParts: string[] = [];
        if (Number(game.install_size_bytes || 0) > 0) {
          sizeParts.push(t("library.sizeInstall", { size: formatBytes(Number(game.install_size_bytes)) }));
        }
        if (Number(game.download_bytes || 0) > 0) {
          sizeParts.push(t("library.sizeDownload", { size: formatBytes(Number(game.download_bytes)) }));
        }
        return <Focusable key={game.game_id} className="nfd-library-row" flow-children="row">
          <div className="nfd-game-summary" role="button" onClick={() => {
            if (busy) return;
            if (primaryAction === "launch") void act(game, () => launchLibraryGame(game.game_id));
            else if (primaryAction === "relocate") void relocateGame(game);
            else if (primaryAction === "link") openShortcutLinkModal(game);
          }}>
            {game.cover_url && !brokenCovers[`${game.game_id}|${game.cover_url}`] ? <img className="nfd-game-cover" src={coverSrc(game.cover_url)} alt="" loading="lazy" onError={() => setBrokenCovers(current => ({ ...current, [`${game.game_id}|${game.cover_url}`]: true }))} /> : <div className="nfd-game-cover">{(game.platform || "PC").toUpperCase()}</div>}
            <div className="nfd-game-copy">
              <div className="nfd-game-title">
                {game.title || game.game_id}
                {game.running && <span className="nfd-badge">{t("library.runningNow")}</span>}
                {game.available === false && <span className="nfd-badge is-warn">{game.availability_status === "offline" ? t("library.offlineTag") : game.availability_status === "missing_emulator" ? t("library.missingEmuTag") : t("library.missingExeTag")}</span>}
                {hasSnap && <span className="nfd-badge">{snapCount > 0 ? t("library.snapshotCount", { count: snapCount }) : t("library.snapshotted")}</span>}
              </div>
              <div className="nfd-muted">{statusText}{game.favorite ? ` · ${t("library.favoriteMark")}` : ""}{sizeParts.length ? ` · ${sizeParts.join(" · ")}` : ""}</div>
              {showPlaytime && <div className="nfd-muted">{t("library.playtime", { time: formatPlaytime(game.playtime_seconds) })}</div>}
              <div className="nfd-muted">{game.last_played ? t("library.lastPlayed", { date: new Date(game.last_played * 1000).toLocaleDateString(locale) }) : t("library.never")}</div>
            </div>
          </div>
          <div className="nfd-game-actions">
            {primaryAction === "relocate" ? (
              <ButtonItem className="is-primary" disabled={!!busy} onClick={() => void relocateGame(game)}>
                {busy === game.game_id ? t("library.working") : t("library.relocate")}
              </ButtonItem>
            ) : primaryAction === "link" ? (
              <ButtonItem className="is-primary" disabled={!!busy} onClick={() => openShortcutLinkModal(game)}>
                {t("library.linkShortcut")}
              </ButtonItem>
            ) : primaryAction === "offline" ? (
              <ButtonItem disabled>{game.availability_status === "missing_emulator" ? t("library.missingEmuTag") : t("library.offlineTag")}</ButtonItem>
            ) : (
              <ButtonItem className="is-primary" disabled={!!busy || game.running} onClick={() => void act(game, () => launchLibraryGame(game.game_id))}>
                {busy === game.game_id ? t("library.working") : game.running ? t("library.runningNow") : t("library.launch")}
              </ButtonItem>
            )}
            <ButtonItem disabled={!!busy} onClick={() => openMoreModal(game)}>{t("library.more")}</ButtonItem>
          </div>
        </Focusable>;
      })}
    </Focusable>
    {showPlaytime && <p className="nfd-muted" style={{ marginTop: 20 }}>{t("library.playtimeNote")}</p>}
  </div>;
}
