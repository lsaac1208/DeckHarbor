import { Focusable, showModal, SteamSpinner } from "@decky/ui";
import { toaster } from "@decky/api";
import { useCallback, useEffect, useState } from "react";
import {
  toolboxApplyDiscoveredEmulator, toolboxApplyUpdate, toolboxCheckUpdate, toolboxDiscoverEmulators,
  toolboxSaveSnapshotCreate, toolboxSaveSnapshotDelete, toolboxSaveSnapshotList, toolboxSaveSnapshotRestore,
  toolboxRepairCovers, toolboxScanRoms, toolboxStorageClean, toolboxStorageOverview,
} from "./api";
import type { DiscoveredEmulator, DiscoveredRom, SaveSnapshotGame, StorageOverview, ToolboxUpdate } from "./api";
import { useI18n } from "./i18n";
import { importRomToSteam, requireData } from "./steamLaunch";
import {
  APP_VERSION, STORAGE_CLEAN_TARGETS, diskUsedRatio, formatBytes, orphanHasSaves, summarizeImports, toggleSelected, unimportedRoms, updateReady,
} from "./toolboxModel";
import { ActionButton, ConfirmModal, PageHeader, PageShell, PageTabs, Section } from "./ui";

function confirmChoice(title: string, description: string, ok: string, cancel: string, action: () => void) {
  const modal = showModal(<ConfirmModal strTitle={title} strDescription={description} strOKButtonText={ok} strCancelButtonText={cancel}
    onCancel={() => modal.Close()} onOK={() => { modal.Close(); action(); }} />);
}

export default function ToolboxPage() {
  const { t, locale } = useI18n();
  const [tab, setTab] = useState("storage");
  return <PageShell className="nfd-toolbox">
    <PageHeader title={t("toolbox.title")} subtitle={t("toolbox.subtitle")} />
    <PageTabs activeTab={tab} onShowTab={setTab} tabs={[
      { id: "storage", title: t("toolbox.tab.storage"), content: <StorageTab /> },
      { id: "radar", title: t("toolbox.tab.radar"), content: <RadarTab /> },
      { id: "saves", title: t("toolbox.tab.saves"), content: <SnapshotTab locale={locale} /> },
      { id: "updates", title: t("toolbox.tab.updates"), content: <UpdateTab /> },
    ]} />
  </PageShell>;
}

function useVisibleReload(load: () => void) {
  useEffect(() => {
    const onVisible = () => { if (document.visibilityState === "visible") load(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [load]);
}

function StorageTab() {
  const { t } = useI18n();
  const [overview, setOverview] = useState<StorageOverview | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const load = useCallback(async () => {
    try {
      setOverview(requireData(await toolboxStorageOverview()));
      setError("");
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : t("toolbox.loadFailed"));
    } finally { setLoading(false); }
  }, [t]);
  useEffect(() => { void load(); }, [load]);
  useVisibleReload(load);
  const clean = async (targets: string[], orphanAppids?: string[]) => {
    const key = `${targets.join(",")}:${orphanAppids?.join(",") || ""}`;
    if (busy) return;
    setBusy(key);
    try {
      const payload = orphanAppids ? { targets, orphan_appids: orphanAppids } : { targets };
      const result = requireData(await toolboxStorageClean(payload));
      toaster.toast({ title: t("toolbox.title"), body: result.freed_bytes > 0 ? t("toolbox.cleanDone", { size: formatBytes(result.freed_bytes) }) : t("toolbox.cleanNone") });
      await load();
    } catch (e: unknown) {
      toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") });
    } finally { setBusy(""); }
  };
  const repairCovers = async () => {
    if (busy) return;
    setBusy("covers");
    try {
      const result = requireData(await toolboxRepairCovers({}));
      toaster.toast({
        title: t("toolbox.title"),
        body: t("library.repairCoversDone", { repaired: result.repaired, ok: result.already_ok, failed: result.failed }),
      });
    } catch (e: unknown) {
      toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") });
    } finally { setBusy(""); }
  };
  const cleanOrphan = (appid: string | number, path: string, hasSaves: boolean) => {
    confirmChoice(
      t("toolbox.cleanCompatTitle"),
      hasSaves ? t("toolbox.cleanCompatSaves", { path }) : t("toolbox.cleanCompatPlain", { path }),
      t("toolbox.cleanOne"),
      t("common.cancel"),
      () => { void clean([STORAGE_CLEAN_TARGETS.orphanedCompatdata], [String(appid)]); },
    );
  };
  if (loading && !overview) return <SteamSpinner style={{ width: 36, height: 36, margin: "28px auto" }} />;
  const ratio = diskUsedRatio(overview?.disk_total_bytes, overview?.disk_free_bytes);
  const orphans = overview?.orphaned_compatdata ?? [];
  const orphanShaders = overview?.orphaned_shadercache ?? [];
  const protons = overview?.protons ?? [];
  return <div>
    {error && <div role="alert" className="nfd-message is-error">{error}<ActionButton onClick={() => void load()}>{t("common.retry")}</ActionButton></div>}
    <Section title={t("toolbox.tab.storage")}>
      <div className="nfd-storage-bar" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(ratio * 100)}><span style={{ width: `${Math.round(ratio * 100)}%` }} /></div>
      <div className="nfd-muted">{t("toolbox.disk", { free: formatBytes(overview?.disk_free_bytes || 0), total: formatBytes(overview?.disk_total_bytes || 0) })} · {t("toolbox.used", { percent: Math.round(ratio * 100) })}</div>
      <SizeRow label={t("toolbox.cache")} bytes={overview?.deckharbor_cache_bytes} />
      <SizeRow label={t("toolbox.downloads")} bytes={overview?.deckharbor_downloads_bytes} />
      <SizeRow label={t("toolbox.snapshots")} bytes={overview?.deckharbor_snapshots_bytes} />
      <SizeRow label={t("toolbox.logs")} bytes={overview?.deckharbor_logs_bytes} />
      <SizeRow label={t("toolbox.shader")} bytes={overview?.steam_shadercache_bytes} />
      <SizeRow label={t("toolbox.compat")} bytes={overview?.steam_compatdata_bytes} />
      <div className="nfd-actions">
        <ActionButton disabled={!!busy} onClick={() => void repairCovers()}>{busy === "covers" ? t("toolbox.working") : t("toolbox.repairCovers")}</ActionButton>
        <ActionButton disabled={!!busy} onClick={() => void clean([STORAGE_CLEAN_TARGETS.coverCache])}>{t("toolbox.cleanCache")}</ActionButton>
        <ActionButton disabled={!!busy} onClick={() => void clean([STORAGE_CLEAN_TARGETS.logs])}>{t("toolbox.cleanLogs")}</ActionButton>
        <ActionButton disabled={!!busy || !orphanShaders.length} onClick={() => void clean([STORAGE_CLEAN_TARGETS.orphanedShadercache], orphanShaders.map(o => String(o.appid)))}>{t("toolbox.cleanShader")}{orphanShaders.length ? ` (${orphanShaders.length})` : ""}</ActionButton>
      </div>
    </Section>
    <Section title={t("toolbox.orphans")}>
      {!orphans.length && <p className="nfd-muted">{t("toolbox.noOrphans")}</p>}
      <div className="nfd-toolbox-list">
        {orphans.map(item => <div key={String(item.appid) + item.path} className="nfd-toolbox-item">
          <div className="nfd-grow">
            <strong>App {item.appid}</strong>
            <span className={orphanHasSaves(item) ? "nfd-badge is-warn" : "nfd-badge"}>{orphanHasSaves(item) ? t("toolbox.hasSaves") : t("toolbox.noSaves")}</span>
            <div className="nfd-muted">{formatBytes(item.size_bytes)}</div>
            <div className="nfd-path">{item.path}</div>
          </div>
          <ActionButton className="is-danger" disabled={!!busy} onClick={() => cleanOrphan(item.appid, item.path, orphanHasSaves(item))}>{t("toolbox.cleanOne")}</ActionButton>
        </div>)}
      </div>
    </Section>
    <Section title={t("toolbox.protons")}>
      {!protons.length && <p className="nfd-muted">{t("toolbox.noProtons")}</p>}
      <div className="nfd-toolbox-list">
        {protons.map(tool => <div key={tool.path} className="nfd-toolbox-item">
          <div className="nfd-grow">
            <strong>{tool.name}</strong> <span className="nfd-badge">{tool.is_ge ? t("toolbox.ge") : t("toolbox.proton")}</span>
            <div className="nfd-muted">{formatBytes(tool.size_bytes)}</div>
            <div className="nfd-path">{tool.path}</div>
          </div>
        </div>)}
      </div>
    </Section>
  </div>;
}

function SizeRow({ label, bytes }: { label: string; bytes?: number }) {
  return <div className="nfd-kv"><span>{label}</span><span>{formatBytes(bytes || 0)}</span></div>;
}

function RadarTab() {
  const { t } = useI18n();
  const [emulators, setEmulators] = useState<DiscoveredEmulator[] | null>(null);
  const [roms, setRoms] = useState<DiscoveredRom[] | null>(null);
  const [dirs, setDirs] = useState<string[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const scanEmulators = async () => {
    setBusy("emus"); setMessage("");
    try {
      const data = requireData(await toolboxDiscoverEmulators());
      setEmulators(data.emulators || []);
    } catch (e: unknown) { setMessage(e instanceof Error ? e.message : t("toolbox.loadFailed")); }
    finally { setBusy(""); }
  };
  const scanRoms = async () => {
    setBusy("roms"); setMessage("");
    try {
      const data = requireData(await toolboxScanRoms({}));
      setRoms(data.roms || []);
      setDirs(data.scanned_dirs || []);
      setSelected([]);
    } catch (e: unknown) { setMessage(e instanceof Error ? e.message : t("toolbox.loadFailed")); }
    finally { setBusy(""); }
  };
  const associate = async (emu: DiscoveredEmulator) => {
    const key = `${emu.platform}:${emu.executable}`;
    setBusy(key);
    try {
      requireData(await toolboxApplyDiscoveredEmulator({ platform: emu.platform, executable: emu.executable, rom_dir: emu.rom_dirs?.[0] }));
      setEmulators(current => (current || []).map(item => item.platform === emu.platform && item.executable === emu.executable ? { ...item, already_configured: true } : item));
      toaster.toast({ title: t("toolbox.title"), body: t("toolbox.associated") });
    } catch (e: unknown) { toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") }); }
    finally { setBusy(""); }
  };
  const importSelected = async () => {
    const pending = unimportedRoms(roms || []).filter(rom => selected.includes(rom.path));
    if (!pending.length || busy) return;
    setBusy("import");
    const results: { ok: boolean }[] = [];
    const importedPaths = new Set<string>();
    for (const rom of pending) {
      try { await importRomToSteam(rom.platform, rom.path); results.push({ ok: true }); importedPaths.add(rom.path); }
      catch { results.push({ ok: false }); }
    }
    const summary = summarizeImports(results);
    setMessage(t("toolbox.importDone", summary));
    setRoms(current => (current || []).map(rom => importedPaths.has(rom.path) ? { ...rom, already_imported: true } : rom));
    setSelected([]);
    setBusy("");
  };
  const fresh = unimportedRoms(roms || []);
  return <div>
    {message && <div role="status" className="nfd-message">{message}</div>}
    <Section title={t("toolbox.tab.radar")}>
      <div className="nfd-actions">
        <ActionButton className="is-primary" disabled={!!busy} onClick={() => void scanEmulators()}>{busy === "emus" ? t("toolbox.scanning") : t("toolbox.scanEmus")}</ActionButton>
        <ActionButton disabled={!!busy} onClick={() => void scanRoms()}>{busy === "roms" ? t("toolbox.scanning") : t("toolbox.scanRoms")}</ActionButton>
      </div>
    </Section>
    {emulators && <Section title={t("toolbox.scanEmus")}>
      {!emulators.length && <p className="nfd-muted">{t("toolbox.noEmus")}</p>}
      <Focusable className="nfd-toolbox-list" flow-children="column">
        {emulators.map(emu => <div key={`${emu.platform}:${emu.executable}`} className="nfd-toolbox-item">
          <div className="nfd-grow">
            <strong>{emu.name || emu.platform}</strong> <span className="nfd-badge">{emu.source}</span>
            {emu.already_configured && <span className="nfd-badge">{t("toolbox.configured")}</span>}
            <div className="nfd-muted">{emu.platform} · {t("toolbox.romDirs", { count: emu.rom_dirs?.length || 0 })}</div>
            <div className="nfd-path">{emu.executable}</div>
          </div>
          <ActionButton disabled={!!busy || emu.already_configured} onClick={() => void associate(emu)}>{t("toolbox.associate")}</ActionButton>
        </div>)}
      </Focusable>
    </Section>}
    {roms && <Section title={t("toolbox.scanRoms")}>
      {!!dirs.length && <p className="nfd-muted">{dirs.join(" · ")}</p>}
      {!roms.length && <p className="nfd-muted">{t("toolbox.noRoms")}</p>}
      <div className="nfd-actions">
        <ActionButton disabled={!fresh.length} onClick={() => setSelected(fresh.map(rom => rom.path))}>{t("toolbox.selectAll")}</ActionButton>
        <ActionButton disabled={!selected.length} onClick={() => setSelected([])}>{t("toolbox.clearSelection")}</ActionButton>
        <ActionButton className="is-primary" disabled={!selected.length || !!busy} onClick={() => void importSelected()}>{busy === "import" ? t("toolbox.importing") : t("toolbox.importSelected", { count: selected.length })}</ActionButton>
      </div>
      <Focusable className="nfd-toolbox-list" flow-children="column">
        {roms.map(rom => <div key={rom.path} className="nfd-toolbox-item">
          <div className="nfd-grow">
            <ActionButton className={selected.includes(rom.path) ? "is-active" : ""} disabled={rom.already_imported || !!busy} onClick={() => setSelected(current => toggleSelected(current, rom.path))}>{rom.title || rom.path}</ActionButton>
            <div className="nfd-muted">{rom.platform.toUpperCase()} · {rom.ext} · {formatBytes(rom.size_bytes)}{rom.already_imported ? ` · ${t("toolbox.imported")}` : ""}</div>
            <div className="nfd-path">{rom.path}</div>
          </div>
        </div>)}
      </Focusable>
    </Section>}
  </div>;
}

function SnapshotTab({ locale }: { locale: string }) {
  const { t } = useI18n();
  const [games, setGames] = useState<SaveSnapshotGame[] | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const load = useCallback(async () => {
    try { setGames(requireData(await toolboxSaveSnapshotList({})).games || []); setError(""); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : t("toolbox.loadFailed")); }
    finally { setLoading(false); }
  }, [t]);
  useEffect(() => { void load(); }, [load]);
  useVisibleReload(load);
  const create = async (gameId: string) => {
    setBusy(gameId);
    try {
      const snap = requireData(await toolboxSaveSnapshotCreate({ game_id: gameId }));
      toaster.toast({ title: t("toolbox.title"), body: t("toolbox.created", { size: formatBytes(snap.size_bytes) }) });
      await load();
    } catch (e: unknown) { toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") }); }
    finally { setBusy(""); }
  };
  const restore = (game: SaveSnapshotGame, snapshotId: string, label: string) => {
    confirmChoice(t("toolbox.restoreTitle"), t("toolbox.restoreBody", { label: label || snapshotId }), t("toolbox.restore"), t("common.cancel"), () => {
      void (async () => {
        setBusy(snapshotId);
        try {
          const result = requireData(await toolboxSaveSnapshotRestore({ game_id: game.game_id, snapshot_id: snapshotId }));
          toaster.toast({ title: t("toolbox.title"), body: t("toolbox.restored", { count: result.restored_files }) });
          await load();
        } catch (e: unknown) { toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") }); }
        finally { setBusy(""); }
      })();
    });
  };
  const remove = (game: SaveSnapshotGame, snapshotId: string, label: string) => {
    confirmChoice(t("toolbox.deleteTitle"), t("toolbox.deleteBody", { label: label || snapshotId }), t("toolbox.delete"), t("common.cancel"), () => {
      void (async () => {
        setBusy(snapshotId);
        try {
          requireData(await toolboxSaveSnapshotDelete({ game_id: game.game_id, snapshot_id: snapshotId }));
          toaster.toast({ title: t("toolbox.title"), body: t("toolbox.deleted") });
          await load();
        } catch (e: unknown) { toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") }); }
        finally { setBusy(""); }
      })();
    });
  };
  if (loading && !games) return <SteamSpinner style={{ width: 36, height: 36, margin: "28px auto" }} />;
  return <div>
    {error && <div role="alert" className="nfd-message is-error">{error}<ActionButton onClick={() => void load()}>{t("common.retry")}</ActionButton></div>}
    <p className="nfd-muted">{t("toolbox.snapshotHint")}</p>
    {!games?.length && <div className="nfd-empty">{t("toolbox.noGames")}</div>}
    {(games || []).map(game => <Section key={game.game_id} title={game.title || game.game_id}>
      <div className="nfd-muted">{(game.platform || "").toUpperCase()}</div>
      <div className="nfd-muted">{t("toolbox.savePaths")}</div>
      {(game.save_paths || []).map(path => <div key={path} className="nfd-path">{path}</div>)}
      <ActionButton className="is-primary" disabled={!!busy} onClick={() => void create(game.game_id)}>{busy === game.game_id ? t("toolbox.working") : t("toolbox.create")}</ActionButton>
      {!game.snapshots?.length && <p className="nfd-muted">{t("toolbox.noSnaps")}</p>}
      <div className="nfd-toolbox-list">
        {(game.snapshots || []).map(snap => <div key={snap.snapshot_id} className="nfd-toolbox-item">
          <div className="nfd-grow">
            <strong>{snap.label || snap.snapshot_id}</strong>
            <div className="nfd-muted">{formatWhen(snap.created_at, locale)} · {formatBytes(snap.size_bytes)} · {t("toolbox.files", { count: snap.file_count })}</div>
          </div>
          <ActionButton disabled={!!busy} onClick={() => restore(game, snap.snapshot_id, snap.label)}>{t("toolbox.restore")}</ActionButton>
          <ActionButton className="is-danger" disabled={!!busy} onClick={() => remove(game, snap.snapshot_id, snap.label)}>{t("toolbox.delete")}</ActionButton>
        </div>)}
      </div>
    </Section>)}
  </div>;
}

function formatWhen(value: string, locale: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value || "";
  return date.toLocaleString(locale);
}

function UpdateTab() {
  const { t } = useI18n();
  const [info, setInfo] = useState<ToolboxUpdate | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const check = async () => {
    setBusy("check"); setError("");
    try { setInfo(requireData(await toolboxCheckUpdate())); }
    catch (e: unknown) { setError(e instanceof Error ? e.message : t("toolbox.loadFailed")); }
    finally { setBusy(""); }
  };
  const apply = () => {
    if (!info || !updateReady(info)) return;
    confirmChoice(t("toolbox.updateTitle"), t("toolbox.updateBody", { version: info.latest_version }), t("toolbox.download"), t("common.cancel"), () => {
      void (async () => {
        setBusy("apply");
        try {
          const result = requireData(await toolboxApplyUpdate({ asset_url: info.asset_url, sha256_url: info.sha256_url, expected_version: info.latest_version }));
          toaster.toast({ title: t("toolbox.title"), body: t("toolbox.updated", { version: result.version || info.latest_version }) });
          setInfo({ ...info, current_version: result.version || info.latest_version, has_update: false });
        } catch (e: unknown) { setError(e instanceof Error ? e.message : t("toolbox.loadFailed")); }
        finally { setBusy(""); }
      })();
    });
  };
  return <Section title={t("toolbox.tab.updates")}>
    <h2>{t("toolbox.version", { version: APP_VERSION })}</h2>
    <ActionButton className="is-primary" disabled={!!busy} onClick={() => void check()}>{busy === "check" ? t("toolbox.checking") : t("toolbox.check")}</ActionButton>
    {error && <div role="alert" className="nfd-message is-error">{error}</div>}
    {info && <>
      <p>{info.has_update ? t("toolbox.available", { version: info.latest_version }) : t("toolbox.uptodate")}</p>
      {!!info.release_name && <p className="nfd-muted">{info.release_name}{info.asset_size ? ` · ${formatBytes(info.asset_size)}` : ""}</p>}
      <div className="nfd-muted">{t("toolbox.notes")}</div>
      <div className="nfd-notes">{info.release_notes || t("toolbox.noNotes")}</div>
      {updateReady(info) && <ActionButton className="is-primary" disabled={!!busy} onClick={apply}>{busy === "apply" ? t("toolbox.working") : t("toolbox.download")}</ActionButton>}
    </>}
  </Section>;
}
