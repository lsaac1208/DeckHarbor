import { Focusable, showModal, SteamSpinner, TextField } from "@decky/ui";
import { toaster } from "@decky/api";
import { useCallback, useEffect, useState } from "react";
import {
  getBuildInfo, toolboxApplyDiscoveredEmulator, toolboxApplyUpdate, toolboxBackupDelete, toolboxBackupsList, toolboxCheckUpdate, toolboxDiscoverEmulators,
  toolboxSaveSnapshotCreate, toolboxSaveSnapshotDelete, toolboxSaveSnapshotExport, toolboxSaveSnapshotList, toolboxSaveSnapshotPin, toolboxSaveSnapshotPreview, toolboxSaveSnapshotRebind, toolboxSaveSnapshotRestore,
  toolboxRepairCovers, toolboxScanRoms, toolboxStorageClean, toolboxStorageOverview, toolboxStorageQuarantineRestore,
} from "./api";
import type { BuildInfo, DiscoveredEmulator, DiscoveredRom, EmulatorBackupEntry, SaveSnapshot, SaveSnapshotGame, StorageOrphanCompat, StorageOverview, ToolboxUpdate } from "./api";
import { freezeBatchImportItems, retriableBatchPaths, updateBatchItemResult } from "./romImport";
import type { BatchImportItem } from "./romImport";
import { useI18n } from "./i18n";
import { importRomToSteam, requireData } from "./steamLaunch";
import {
  APP_VERSION, FRONTEND_BUILD_ID, STORAGE_CLEAN_TARGETS, buildOrphanCleanPayload, buildSnapshotRestorePayload,
  diskUsedRatio, formatBytes, orphanSaveStatus, summarizeImports, toggleSelected, unimportedRoms, updateReady,
} from "./toolboxModel";
import { ActionButton, ActionGrid, ConfirmModal, PageHeader, PageShell, PageTabs, Section } from "./ui";
import CloudSyncWorkspace from "./CloudSyncWorkspace";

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
  const load = useCallback(async (force = false) => {
    try {
      const data = requireData(await toolboxStorageOverview(force ? { force: true } : undefined));
      setOverview(data);
      setError("");
      if (force && data.throttled) {
        toaster.toast({ title: t("toolbox.title"), body: t("toolbox.throttled") });
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : t("toolbox.loadFailed"));
    } finally { setLoading(false); }
  }, [t]);
  useEffect(() => { void load(false); }, [load]);
  useVisibleReload(load);
  const clean = async (
    targets: string[],
    orphanAppids?: string[],
    orphanItems?: readonly StorageOrphanCompat[] | readonly { appid: string | number; path: string; canonical_path?: string; preview_token?: string }[],
    mode: "quarantine" | "delete" = "quarantine",
  ) => {
    const key = `${targets.join(",")}:${orphanItems?.map(i => `${i.appid}@${i.path}`).join(",") || orphanAppids?.join(",") || ""}`;
    if (busy) return;
    setBusy(key);
    try {
      const payload = orphanItems?.length
        ? buildOrphanCleanPayload(targets, orphanItems, mode)
        : (orphanAppids ? { targets, orphan_appids: orphanAppids } : { targets });
      const result = requireData(await toolboxStorageClean(payload));
      const parts: string[] = [];
      if (result.freed_bytes > 0) parts.push(t("toolbox.cleanDone", { size: formatBytes(result.freed_bytes) }));
      else if (!result.quarantined?.length) parts.push(t("toolbox.cleanNone"));
      if (result.quarantined?.length) parts.push(t("toolbox.quarantineResult", { size: formatBytes(result.quarantined.reduce((n, x) => n + x.size_bytes, 0)) }));
      if (result.freed_by_volume?.length) {
        parts.push(result.freed_by_volume.map(v => `${v.label} ${formatBytes(v.freed_bytes)}`).join(" · "));
      }
      if (result.skipped_details?.length) parts.push(t("toolbox.cleanSkipped", { count: result.skipped_details.length }));
      if (result.failed_details?.length) parts.push(t("toolbox.cleanFailed", { count: result.failed_details.length }));
      if (result.needs_repreview) parts.push(t("toolbox.repreviewNeeded"));
      toaster.toast({ title: t("toolbox.title"), body: parts.join(" · ") });
      await load(Boolean(result.needs_repreview));
    } catch (e: unknown) {
      toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") });
    } finally { setBusy(""); }
  };
  const restoreQuarantine = async (quarantineId: string) => {
    if (busy) return;
    setBusy(`q:${quarantineId}`);
    try {
      const res = requireData(await toolboxStorageQuarantineRestore({ quarantine_id: quarantineId }));
      toaster.toast({ title: t("toolbox.title"), body: t("toolbox.quarantineRestored", { files: res.files }) });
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
  const cleanOrphan = (item: StorageOrphanCompat) => {
    const status = orphanSaveStatus(item);
    const displayPath = item.canonical_path || item.path;
    const msg = status === "has_saves"
      ? t("toolbox.cleanCompatSaves", { path: displayPath })
      : status === "unidentified_saves"
        ? t("toolbox.cleanCompatUnknown", { path: displayPath, count: item.unidentified_count || 1 })
        : t("toolbox.cleanCompatPlain", { path: displayPath, volume: item.volume_label || item.volume_id || "-" });
    confirmChoice(
      t("toolbox.cleanCompatTitle"),
      msg,
      t("toolbox.cleanOne"),
      t("common.cancel"),
      () => { void clean([STORAGE_CLEAN_TARGETS.orphanedCompatdata], undefined, [item]); },
    );
  };
  if (loading && !overview) return <SteamSpinner style={{ width: 36, height: 36, margin: "28px auto" }} />;
  const ratio = diskUsedRatio(overview?.disk_total_bytes, overview?.disk_free_bytes);
  const volumes = overview?.volumes ?? [];
  const orphans = overview?.orphaned_compatdata ?? [];
  const orphanShaders = overview?.orphaned_shadercache ?? [];
  const offlineLibs = overview?.offline_libraries ?? [];
  const quarantineItems = overview?.quarantine_items ?? [];
  const protons = overview?.protons ?? [];
  return <div>
    {error && <div role="alert" className="nfd-message is-error">{error}<ActionButton onClick={() => void load(true)}>{t("common.retry")}</ActionButton></div>}
    {offlineLibs.length > 0 && <div role="status" className="nfd-message">{t("toolbox.offlineLibraries")}</div>}
    <Section title={t("toolbox.tab.storage")}>
      {volumes.length > 0 ? (
        <div className="nfd-toolbox-list">
          {volumes.map(vol => {
            const vRatio = diskUsedRatio(vol.disk_total_bytes, vol.disk_free_bytes);
            const reclaimable = Number(vol.orphaned_shadercache_bytes || 0) + Number(vol.orphaned_compatdata_bytes || 0);
            return <div key={vol.volume_id} style={{ padding: "8px 10px", background: "#152231", border: "1px solid #314353", borderRadius: 6 }}>
              <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                <strong>{vol.label}</strong>
                <span className="nfd-muted">{t("toolbox.disk", { free: formatBytes(vol.disk_free_bytes), total: formatBytes(vol.disk_total_bytes) })} · {t("toolbox.used", { percent: Math.round(vRatio * 100) })}</span>
              </div>
              <div className="nfd-storage-bar" style={{ margin: "6px 0" }} role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(vRatio * 100)}><span style={{ width: `${Math.round(vRatio * 100)}%` }} /></div>
              <div className="nfd-muted">
                {t("toolbox.volumeShader", { size: formatBytes(vol.steam_shadercache_bytes) })} · {t("toolbox.volumeCompat", { size: formatBytes(vol.steam_compatdata_bytes) })} · {t("toolbox.volumeReclaimable", { size: formatBytes(reclaimable) })}
              </div>
              <div className="nfd-path">{vol.mount_path}</div>
            </div>;
          })}
        </div>
      ) : (
        <>
          <div className="nfd-storage-bar" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(ratio * 100)}><span style={{ width: `${Math.round(ratio * 100)}%` }} /></div>
          <div className="nfd-muted">{t("toolbox.disk", { free: formatBytes(overview?.disk_free_bytes || 0), total: formatBytes(overview?.disk_total_bytes || 0) })} · {t("toolbox.used", { percent: Math.round(ratio * 100) })}</div>
        </>
      )}
      <SizeRow label={t("toolbox.cache")} bytes={overview?.deckharbor_cache_bytes} />
      <SizeRow label={t("toolbox.downloads")} bytes={overview?.deckharbor_downloads_bytes} />
      <SizeRow label={t("toolbox.snapshots")} bytes={overview?.deckharbor_snapshots_bytes} />
      <SizeRow label={t("toolbox.logs")} bytes={overview?.deckharbor_logs_bytes} />
      <SizeRow label={t("toolbox.shader")} bytes={overview?.steam_shadercache_bytes} />
      <SizeRow label={t("toolbox.compat")} bytes={overview?.steam_compatdata_bytes} />
      <ActionGrid>
        <ActionButton disabled={!!busy} onClick={() => void load(true)}>{t("toolbox.refreshStorage")}</ActionButton>
        <ActionButton disabled={!!busy} onClick={() => void repairCovers()}>{busy === "covers" ? t("toolbox.working") : t("toolbox.repairCovers")}</ActionButton>
        <ActionButton disabled={!!busy} onClick={() => void clean([STORAGE_CLEAN_TARGETS.coverCache])}>{t("toolbox.cleanCache")}</ActionButton>
        <ActionButton disabled={!!busy} onClick={() => void clean([STORAGE_CLEAN_TARGETS.logs])}>{t("toolbox.cleanLogs")}</ActionButton>
        <ActionButton disabled={!!busy || !orphanShaders.length} onClick={() => void clean([STORAGE_CLEAN_TARGETS.orphanedShadercache], undefined, orphanShaders, "delete")}>{t("toolbox.cleanShader")}{orphanShaders.length ? ` (${orphanShaders.length})` : ""}</ActionButton>
      </ActionGrid>
    </Section>
    <Section title={t("toolbox.orphans")}>
      {!orphans.length && <p className="nfd-muted">{t("toolbox.noOrphans")}</p>}
      <div className="nfd-toolbox-list">
        {orphans.map(item => {
          const st = orphanSaveStatus(item);
          const badgeClass = st === "empty_prefix" ? "nfd-badge" : "nfd-badge is-warn";
          const badgeText = st === "has_saves"
            ? t("toolbox.hasSaves")
            : st === "unidentified_saves" ? t("toolbox.unidentifiedSaves") : t("toolbox.noSaves");
          return <div key={String(item.appid) + (item.canonical_path || item.path)} className="nfd-toolbox-item">
            <div className="nfd-grow">
              <strong>App {item.appid}</strong>
              <span className={badgeClass}>{badgeText}</span>
              <div className="nfd-muted">{formatBytes(item.size_bytes)}{item.volume_label ? ` · ${item.volume_label}` : ""}</div>
              <div className="nfd-path">{item.canonical_path || item.path}</div>
            </div>
            <ActionButton className="is-danger" disabled={!!busy} onClick={() => cleanOrphan(item)}>{t("toolbox.cleanOne")}</ActionButton>
          </div>;
        })}
      </div>
    </Section>
    {quarantineItems.length > 0 && <Section title={t("toolbox.quarantineSection")}>
      <div className="nfd-toolbox-list">
        {quarantineItems.map(q => <div key={q.quarantine_id} className="nfd-toolbox-item">
          <div className="nfd-grow">
            <strong>App {q.appid || q.quarantine_id}</strong>
            <div className="nfd-muted">{formatBytes(q.size_bytes)}</div>
            <div className="nfd-path">{q.original_path}</div>
          </div>
          <ActionButton disabled={!!busy} onClick={() => void restoreQuarantine(q.quarantine_id)}>{t("toolbox.quarantineRestore")}</ActionButton>
        </div>)}
      </div>
    </Section>}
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
  const [batchItems, setBatchItems] = useState<BatchImportItem<DiscoveredRom>[]>([]);
  const [batchProgress, setBatchProgress] = useState<{ current: number; total: number; title: string } | null>(null);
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
      setBatchItems([]);
      setBatchProgress(null);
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
  const runBatchImport = async (overridePaths?: string[]) => {
    const paths = overridePaths ?? selected;
    const frozen = freezeBatchImportItems(unimportedRoms(roms || []), paths);
    if (!frozen.length || busy) return;
    setBusy("import");
    let queueState = frozen;
    setBatchItems(queueState);
    const results: { ok: boolean }[] = [];
    const importedPaths = new Set<string>();
    for (let idx = 0; idx < frozen.length; idx++) {
      const rom = frozen[idx].rom;
      setBatchProgress({ current: idx + 1, total: frozen.length, title: rom.title || rom.path });
      queueState = updateBatchItemResult(queueState, rom.path, "importing");
      setBatchItems(queueState);
      try {
        await importRomToSteam(rom.platform, rom.path);
        results.push({ ok: true });
        importedPaths.add(rom.path);
        queueState = updateBatchItemResult(queueState, rom.path, "ok");
      } catch (err: unknown) {
        results.push({ ok: false });
        const reason = err instanceof Error ? err.message : t("toolbox.loadFailed");
        queueState = updateBatchItemResult(queueState, rom.path, "failed", reason);
      }
      setBatchItems(queueState);
    }
    const failedPaths = retriableBatchPaths(queueState);
    const summary = summarizeImports(results);
    setMessage(t("toolbox.importDone", summary));
    setRoms(current => (current || []).map(rom => importedPaths.has(rom.path) ? { ...rom, already_imported: true } : rom));
    setSelected(failedPaths);
    setBatchProgress(null);
    setBusy("");
  };
  const fresh = unimportedRoms(roms || []);
  const failedBatchPaths = retriableBatchPaths(batchItems);
  const importing = busy === "import";
  const itemStatusMap = new Map(batchItems.map(item => [item.rom.path, item]));
  return <div>
    {message && <div role="status" className="nfd-message">{message}</div>}
    {batchProgress && (
      <div role="status" className="nfd-message">
        {t("toolbox.importBatchLock", { current: batchProgress.current, total: batchProgress.total, title: batchProgress.title })}
      </div>
    )}
    <Section title={t("toolbox.tab.radar")}>
      <ActionGrid>
        <ActionButton className="is-primary" disabled={!!busy} onClick={() => void scanEmulators()}>{busy === "emus" ? t("toolbox.scanning") : t("toolbox.scanEmus")}</ActionButton>
        <ActionButton disabled={!!busy} onClick={() => void scanRoms()}>{busy === "roms" ? t("toolbox.scanning") : t("toolbox.scanRoms")}</ActionButton>
      </ActionGrid>
    </Section>
    {emulators && <Section title={t("toolbox.scanEmus")}>
      {!emulators.length && <p className="nfd-muted">{t("toolbox.noEmus")}</p>}
      <Focusable className="nfd-toolbox-list" flow-children="column">
        {emulators.map(emu => <div key={`${emu.platform}:${emu.executable}`} className="nfd-toolbox-item">
          <div className="nfd-grow">
            <strong>{emu.name || emu.platform}</strong> <span className="nfd-badge">{emu.source}</span>
            {emu.readiness_label ? <span className="nfd-badge">{emu.readiness_label}</span> : emu.already_configured ? <span className="nfd-badge">{t("toolbox.configured")}</span> : null}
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
      <ActionGrid>
        <ActionButton disabled={importing || !fresh.length} onClick={() => setSelected(fresh.map(rom => rom.path))}>{t("toolbox.selectAll")}</ActionButton>
        <ActionButton disabled={importing || !selected.length} onClick={() => setSelected([])}>{t("toolbox.clearSelection")}</ActionButton>
        <ActionButton className="is-primary" disabled={importing || !selected.length || !!busy} onClick={() => void runBatchImport()}>{importing ? t("toolbox.importing") : t("toolbox.importSelected", { count: selected.length })}</ActionButton>
        {!importing && failedBatchPaths.length > 0 && (
          <ActionButton disabled={!!busy} onClick={() => void runBatchImport(failedBatchPaths)}>{t("toolbox.importRetryFailed", { count: failedBatchPaths.length })}</ActionButton>
        )}
      </ActionGrid>
      <Focusable className="nfd-toolbox-list" flow-children="column">
        {roms.map(rom => {
          const bState = itemStatusMap.get(rom.path);
          return <div key={rom.path} className="nfd-toolbox-item">
            <div className="nfd-grow">
              <ActionButton className={selected.includes(rom.path) ? "is-active" : ""} disabled={rom.already_imported || !!busy} onClick={() => setSelected(current => toggleSelected(current, rom.path))}>{rom.title || rom.path}</ActionButton>
              <div className="nfd-muted">{rom.platform.toUpperCase()} · {rom.ext} · {formatBytes(rom.size_bytes)}{rom.already_imported ? ` · ${t("toolbox.imported")}` : ""}</div>
              {bState && (
                <div className={bState.status === "failed" ? "nfd-message is-error" : "nfd-muted"} style={bState.status === "failed" ? { margin: "4px 0", padding: "4px 8px" } : undefined}>
                  {bState.status === "importing"
                    ? t("toolbox.importItemRunning")
                    : bState.status === "ok"
                      ? t("toolbox.importItemOk")
                      : bState.status === "failed"
                        ? t("toolbox.importItemFail", { reason: bState.error || "" })
                        : t("toolbox.importItemPending")}
                </div>
              )}
              <div className="nfd-path">{rom.path}</div>
            </div>
          </div>;
        })}
      </Focusable>
    </Section>}
  </div>;
}

function SnapshotTab({ locale }: { locale: string }) {
  const { t } = useI18n();
  const [games, setGames] = useState<SaveSnapshotGame[] | null>(null);
  const [query, setQuery] = useState("");
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [openPaths, setOpenPaths] = useState<Record<string, boolean>>({});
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
      const label = (labels[gameId] || "").trim();
      const snap = requireData(await toolboxSaveSnapshotCreate({ game_id: gameId, ...(label ? { label } : {}) }));
      setLabels(prev => ({ ...prev, [gameId]: "" }));
      toaster.toast({ title: t("toolbox.title"), body: t("toolbox.created", { size: formatBytes(snap.size_bytes) }) });
      await load();
    } catch (e: unknown) { toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") }); }
    finally { setBusy(""); }
  };
  const restore = async (game: SaveSnapshotGame, snapshotId: string, label: string) => {
    if (busy) return;
    setBusy(`preview:${snapshotId}`);
    try {
      const preview = requireData(await toolboxSaveSnapshotPreview({ game_id: game.game_id, snapshot_id: snapshotId }));
      const scopeLabel = preview.scope === "platform" ? t("toolbox.restoreScopePlatform") : t("toolbox.restoreScopeGame");
      const summaryText = t("toolbox.restorePreview", {
        label: preview.label || label || snapshotId,
        count: preview.file_count,
        scope: scopeLabel,
        games: (preview.affected_games || [game.title || game.game_id]).join("、"),
      });
      const files = preview.files || [];
      const modal = showModal(<ConfirmModal
        strTitle={t("toolbox.restoreTitle")}
        strOKButtonText={t("toolbox.restore")}
        strCancelButtonText={t("common.cancel")}
        onCancel={() => modal.Close()}
        onOK={() => {
          modal.Close();
          void (async () => {
            setBusy(snapshotId);
            try {
              const payload = buildSnapshotRestorePayload(game.game_id, snapshotId, preview);
              const result = requireData(await toolboxSaveSnapshotRestore(payload));
              toaster.toast({ title: t("toolbox.title"), body: t("toolbox.restored", { count: result.restored_files }) });
              await load();
            } catch (e: unknown) { toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") }); }
            finally { setBusy(""); }
          })();
        }}
        strDescription={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div>{summaryText}</div>
            {files.length > 0 && (
              <>
                <div className="nfd-muted">{t("toolbox.snapshotFilesList", { count: files.length })}</div>
                <div style={{ maxHeight: 160, overflowY: "auto", padding: 8, background: "#121c27", borderRadius: 6, border: "1px solid #314353" }}>
                  {files.map(fp => <div key={fp} className="nfd-path">{fp}</div>)}
                </div>
              </>
            )}
          </div>
        }
      />);
    } catch (e: unknown) {
      toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") });
    } finally {
      setBusy("");
    }
  };
  const togglePin = async (game: SaveSnapshotGame, snap: SaveSnapshot) => {
    if (busy) return;
    setBusy(`pin:${snap.snapshot_id}`);
    try {
      requireData(await toolboxSaveSnapshotPin({ game_id: game.game_id, snapshot_id: snap.snapshot_id, pinned: !snap.pinned }));
      await load();
    } catch (e: unknown) { toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") }); }
    finally { setBusy(""); }
  };
  const exportSnap = async (game: SaveSnapshotGame, snap: SaveSnapshot) => {
    if (busy) return;
    setBusy(`exp:${snap.snapshot_id}`);
    try {
      const res = requireData(await toolboxSaveSnapshotExport({ game_id: game.game_id, snapshot_id: snap.snapshot_id }));
      toaster.toast({ title: t("toolbox.snapshotExport"), body: t("toolbox.snapshotExported", { path: res.archive_path }) });
    } catch (e: unknown) { toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") }); }
    finally { setBusy(""); }
  };
  const rebindGame = (sourceGame: SaveSnapshotGame, activeGames: SaveSnapshotGame[]) => {
    if (!activeGames.length) return;
    const modal = showModal(<ConfirmModal
      strTitle={t("toolbox.snapshotRebindTitle")}
      strOKButtonText={t("common.back")}
      strCancelButtonText={t("common.cancel")}
      onOK={() => modal.Close()}
      onCancel={() => modal.Close()}
      strDescription={
        <Focusable flow-children="column" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <div className="nfd-muted">{t("toolbox.snapshotRebindBody", { source: sourceGame.title || sourceGame.game_id, count: sourceGame.snapshots.length })}</div>
          {activeGames.map(target => (
            <ActionButton key={target.game_id} onClick={() => {
              modal.Close();
              void (async () => {
                setBusy(`rebind:${sourceGame.game_id}`);
                try {
                  const res = requireData(await toolboxSaveSnapshotRebind({
                    source_game_id: sourceGame.game_id,
                    target_game_id: target.game_id,
                    confirm: true,
                  }));
                  toaster.toast({ title: t("toolbox.snapshotRebind"), body: t("toolbox.snapshotRebindDone", { count: res.moved_count, target: target.title || target.game_id }) });
                  await load();
                } catch (e: unknown) {
                  toaster.toast({ title: t("toolbox.title"), body: e instanceof Error ? e.message : t("toolbox.loadFailed") });
                } finally { setBusy(""); }
              })();
            }}>
              {`${target.title || target.game_id} (${(target.platform || "").toUpperCase()})`}
            </ActionButton>
          ))}
        </Focusable>
      }
    />);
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
  const allGames = games || [];
  const activeTargets = allGames.filter(g => !g.orphaned);
  const q = query.trim().toLowerCase();
  const filteredGames = !q
    ? allGames
    : allGames.filter(g =>
        (g.title || "").toLowerCase().includes(q)
        || (g.platform || "").toLowerCase().includes(q)
        || (g.snapshots || []).some(s => (s.label || "").toLowerCase().includes(q))
      );

  return <div>
    <CloudSyncWorkspace onSynced={() => void load()} />
    {error && <div role="alert" className="nfd-message is-error">{error}<ActionButton onClick={() => void load()}>{t("common.retry")}</ActionButton></div>}
    <p className="nfd-muted">{t("toolbox.snapshotHint")}</p>
    <div className="nfd-search" style={{ marginBottom: 12 }}>
      <TextField label={t("toolbox.snapshotSearch")} value={query} onChange={e => setQuery(e.target.value)} />
    </div>
    {!filteredGames.length && <div className="nfd-empty">{t("toolbox.noGames")}</div>}
    {filteredGames.map(game => {
      const showPathDrawer = !!openPaths[game.game_id];
      const savePaths = game.save_paths || [];
      return <Section key={game.game_id} title={game.title || game.game_id}>
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
          <span className="nfd-muted">{(game.platform || "").toUpperCase()}</span>
          {game.orphaned && <span className="nfd-badge is-warn">{t("toolbox.snapshotOrphaned")}</span>}
          {typeof game.manual_remaining === "number" && (
            <span className="nfd-muted">
              {t("toolbox.snapshotSlots", {
                manualRem: game.manual_remaining,
                manualLim: game.manual_limit ?? 5,
                autoRem: game.auto_remaining ?? 0,
                autoLim: game.auto_limit ?? 5,
              })}
            </span>
          )}
        </div>
        {savePaths.length > 0 && (
          <div>
            <ActionButton onClick={() => setOpenPaths(prev => ({ ...prev, [game.game_id]: !prev[game.game_id] }))}>
              {showPathDrawer ? t("toolbox.snapshotHidePaths") : t("toolbox.snapshotShowPaths", { count: savePaths.length })}
            </ActionButton>
            {showPathDrawer && (
              <div style={{ marginTop: 6 }}>
                <div className="nfd-muted">{t("toolbox.savePaths")}</div>
                {savePaths.map(path => <div key={path} className="nfd-path">{path}</div>)}
              </div>
            )}
          </div>
        )}
        {!game.orphaned ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <TextField
              label={t("toolbox.snapshotLabelInput")}
              value={labels[game.game_id] || ""}
              onChange={e => setLabels(prev => ({ ...prev, [game.game_id]: e.target.value }))}
            />
            <ActionButton className="is-primary" disabled={!!busy} onClick={() => void create(game.game_id)}>{busy === game.game_id ? t("toolbox.working") : t("toolbox.create")}</ActionButton>
          </div>
        ) : (
          activeTargets.length > 0 && (
            <ActionButton disabled={!!busy} onClick={() => rebindGame(game, activeTargets)}>{t("toolbox.snapshotRebind")}</ActionButton>
          )
        )}
        {!game.snapshots?.length && <p className="nfd-muted">{t("toolbox.noSnaps")}</p>}
        <div className="nfd-toolbox-list">
          {(game.snapshots || []).map(snap => <div key={snap.snapshot_id} className="nfd-toolbox-item" style={{ flexWrap: "wrap" }}>
            <div className="nfd-grow">
              <strong>{snap.label || snap.snapshot_id}</strong>
              <span className="nfd-badge">{snap.kind === "auto" ? t("toolbox.snapshotAutoTag") : t("toolbox.snapshotManualTag")}</span>
              {snap.pinned && <span className="nfd-badge">{t("toolbox.snapshotPinnedTag")}</span>}
              <div className="nfd-muted">{formatWhen(snap.created_at, locale)} · {formatBytes(snap.size_bytes)} · {t("toolbox.files", { count: snap.file_count })}</div>
            </div>
            <ActionButton disabled={!!busy || !!game.orphaned} onClick={() => void restore(game, snap.snapshot_id, snap.label)}>{t("toolbox.restore")}</ActionButton>
            <ActionButton disabled={!!busy} onClick={() => void togglePin(game, snap)}>{snap.pinned ? t("toolbox.snapshotUnpin") : t("toolbox.snapshotPin")}</ActionButton>
            <ActionButton disabled={!!busy} onClick={() => void exportSnap(game, snap)}>{t("toolbox.snapshotExport")}</ActionButton>
            <ActionButton className="is-danger" disabled={!!busy} onClick={() => remove(game, snap.snapshot_id, snap.label)}>{t("toolbox.delete")}</ActionButton>
          </div>)}
        </div>
      </Section>;
    })}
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
  const [buildInfo, setBuildInfo] = useState<BuildInfo | null>(null);
  const [backups, setBackups] = useState<EmulatorBackupEntry[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const loadBackups = useCallback(() => {
    void toolboxBackupsList()
      .then(res => { if (res?.status === "success" && res.data) setBackups(res.data.backups || []); })
      .catch(() => {});
  }, []);
  useEffect(() => {
    void getBuildInfo({ frontend_version: APP_VERSION, frontend_build_id: FRONTEND_BUILD_ID })
      .then(res => { if (res?.status === "success" && res.data) setBuildInfo(res.data); })
      .catch(() => {});
    loadBackups();
  }, [loadBackups]);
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
          loadBackups();
        } catch (e: unknown) { setError(e instanceof Error ? e.message : t("toolbox.loadFailed")); }
        finally { setBusy(""); }
      })();
    });
  };
  const removeBackup = (entry: EmulatorBackupEntry) => {
    confirmChoice(t("toolbox.backupDelete"), `${entry.backup_id}\n${entry.retention_policy || ""}`, t("toolbox.backupDelete"), t("common.cancel"), () => {
      void (async () => {
        setBusy(`del:${entry.backup_id}`);
        try {
          const res = requireData(await toolboxBackupDelete({ kind: entry.kind, backup_id: entry.backup_id, platform: entry.platform }));
          toaster.toast({ title: t("toolbox.title"), body: t("toolbox.backupDeleted", { size: formatBytes(res.freed_bytes) }) });
          loadBackups();
        } catch (e: unknown) { setError(e instanceof Error ? e.message : t("toolbox.loadFailed")); }
        finally { setBusy(""); }
      })();
    });
  };
  return <>
    <Section title={t("toolbox.tab.updates")}>
      <h2>{t("toolbox.version", { version: APP_VERSION })}</h2>
      {buildInfo && <>
        <div className="nfd-muted">{t("about.frontendBuild", { version: buildInfo.frontend_version || APP_VERSION, build: buildInfo.frontend_build_id || FRONTEND_BUILD_ID })}</div>
        <div className="nfd-muted">{t("about.backendBuild", { version: buildInfo.backend_version || "-", build: buildInfo.backend_build_id || "-" })}</div>
        {buildInfo.mixed_build
          ? <div role="alert" className="nfd-message is-error">{t("about.mixedWarning", { reasons: (buildInfo.mismatch_reasons || []).join(", ") || "version_mismatch" })}</div>
          : <div className="nfd-muted">{t("about.buildConsistent")}</div>}
      </>}
      <ActionButton className="is-primary" disabled={!!busy} onClick={() => void check()}>{busy === "check" ? t("toolbox.checking") : t("toolbox.check")}</ActionButton>
      {error && <div role="alert" className="nfd-message is-error">{error}</div>}
      {info && <>
        <p>{info.has_update ? t("toolbox.available", { version: info.latest_version }) : t("toolbox.uptodate")}</p>
        {!!info.release_name && <p className="nfd-muted">{info.release_name}{info.asset_size ? ` · ${formatBytes(info.asset_size)}` : ""}</p>}
        <div className="nfd-muted">{t("toolbox.notes")}</div>
        <div className="nfd-notes">{info.release_notes || t("toolbox.noNotes")}</div>
        {updateReady(info) && <ActionButton className="is-primary" disabled={!!busy} onClick={apply}>{busy === "apply" ? t("toolbox.working") : t("toolbox.download")}</ActionButton>}
      </>}
    </Section>
    <Section title={t("toolbox.backups")}>
      {!backups.length && <p className="nfd-muted">{t("toolbox.noBackups")}</p>}
      <div className="nfd-toolbox-list">
        {backups.map(b => (
          <div key={`${b.kind}:${b.platform || ""}:${b.backup_id}`} className="nfd-toolbox-item">
            <div className="nfd-grow">
              <strong>{b.platform ? `${b.platform.toUpperCase()} · ${b.kind}` : b.kind}</strong>
              <div className="nfd-muted">{formatBytes(b.size_bytes)}{b.created_at ? ` · ${b.created_at}` : ""}{b.retention_policy ? ` · ${b.retention_policy}` : ""}</div>
              <div className="nfd-path">{b.path}</div>
            </div>
            <ActionButton className="is-danger" disabled={!!busy} onClick={() => removeBackup(b)}>{t("toolbox.backupDelete")}</ActionButton>
          </div>
        ))}
      </div>
    </Section>
  </>;
}
