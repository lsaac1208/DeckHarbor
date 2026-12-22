import { ActionButton as ButtonItem, ActionGrid, SelectField as DropdownItem, PageShell, PageHeader, Section, UIStyles, ConfirmModal } from "./ui";
import { SteamSpinner, Navigation, showModal } from "@decky/ui";
import { openFilePicker, FileSelectionType, toaster } from "@decky/api";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  emulatorConfigure,
  emulatorDownload,
  emulatorImpactPreview,
  emulatorImportFirmware,
  emulatorInventory,
  emulatorMarkVerified,
  emulatorPrepareShortcut,
  emulatorRegisterLocal,
  emulatorRemove,
  emulatorRepairShortcuts,
  emulatorRestoreConfig,
} from "./api";
import type { EmulatorDetail, DownloadTask } from "./api";
import { ensureShortcut, importRomToSteam, requireData, runShortcut, announceLibraryChange } from "./steamLaunch";
import { useI18n } from "./i18n";
import { getDownloadQueue, onDownloadChange, upsertDownload } from "./downloadStore";
import { getDownloadPoller } from "./downloadPoller";
import { downloadFailed, downloadSucceeded } from "./downloadState";
import { platformLibraryRoute, MY_LIBRARY_ROUTE } from "./routes";

export function EmulatorWorkspace() {
  const { t } = useI18n();
  const [emulators, setEmulators] = useState<EmulatorDetail[]>([]);
  const [platform, setPlatform] = useState("ps1");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [queue, setQueue] = useState(getDownloadQueue);
  const working = useRef(false);
  const alive = useRef(true);
  const loadingRef = useRef(false);
  const load = useCallback(async () => {
    if (loadingRef.current) return;
    loadingRef.current = true;
    try { const data = requireData(await emulatorInventory()); if (alive.current) { setEmulators(data.emulators); setError(""); } }
    catch (e: any) { if (alive.current) setError(e?.message || t("emu.loadFailed")); }
    finally { loadingRef.current = false; if (alive.current) setLoading(false); }
  }, []);
  useEffect(() => {
    alive.current = true; void load(); void getDownloadPoller().resumeAll();
    const off = onDownloadChange(next => {
      setQueue(prev => {
        const finished = next.some(task => downloadSucceeded(task) && !prev.some(item => item.task_id === task.task_id && downloadSucceeded(item)));
        if (finished) queueMicrotask(() => { if (alive.current) void load(); });
        return next;
      });
    });
    const refresh = () => { if (document.visibilityState === "visible") void load(); };
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("newfreedeck-installed-changed", refresh);
    window.addEventListener("newfreedeck-settings-changed", refresh);
    return () => {
      alive.current = false; off();
      document.removeEventListener("visibilitychange", refresh);
      window.removeEventListener("newfreedeck-installed-changed", refresh);
      window.removeEventListener("newfreedeck-settings-changed", refresh);
    };
  }, [load]);
  const emu = emulators.find(e => e.platform === platform);
  const task = queue.find(item => item.game_id === `${platform}_emulator`);
  const installing = !!task && !downloadFailed(task) && !downloadSucceeded(task);
  const taskText = (task: DownloadTask) => downloadFailed(task) ? (task.import_error || task.extract_error || task.error || t("emu.installFailed"))
    : downloadSucceeded(task) ? t("emu.installDone") : task.extract_status === "running" ? t("emu.extracting", { percent: Math.round(task.extract_progress || 0) })
    : task.import_status ? t("emu.deploying") : task.status === "paused" ? `${t("emu.paused")} ${Math.round(task.progress || 0)}%` : t("emu.downloading", { percent: Math.round(task.progress || 0) });
  const act = async (operation: () => Promise<string | void>) => {
    if (working.current) return;
    working.current = true; setBusy(true); setMessage("");
    try { const msg = await operation(); if (alive.current) setMessage(msg || t("emu.done")); await load(); }
    catch (e: any) { if (alive.current) setMessage(e?.message || t("emu.failed")); }
    finally { working.current = false; if (alive.current) setBusy(false); }
  };
  const pick = async () => {
    const result = await openFilePicker(FileSelectionType.FILE, "/home/deck", true, true);
    return String(result?.realpath || result?.path || "").trim();
  };
  const importRom = () => act(async () => {
    const path = await pick(); if (!path) return t("emu.cancelled");
    const prepared = await importRomToSteam(platform, path);
    return t("emu.imported", { title: prepared.title });
  });
  const open = () => act(async () => {
    const prepared = requireData(await emulatorPrepareShortcut({ platform }));
    await runShortcut(await ensureShortcut(prepared));
    try { await emulatorMarkVerified({ platform }); } catch {}
    return t("emu.launched");
  });
  const previewAndRepairGames = async (targetPlatform: string) => {
    const preview = requireData(await emulatorImpactPreview({ platform: targetPlatform }));
    const autoList = preview.affected_games.filter(g => g.can_auto_repair);
    if (!preview.affected_games.length) {
      toaster.toast({ title: t("emu.repairGames"), body: t("emu.repairNone") });
      return;
    }
    const modal = showModal(<ConfirmModal
      strTitle={t("emu.repairImpactTitle")}
      strOKButtonText={t("emu.repairGames")}
      strCancelButtonText={t("common.cancel")}
      onCancel={() => modal.Close()}
      onOK={() => {
        modal.Close();
        void act(async () => {
          const res = requireData(await emulatorRepairShortcuts({
            platform: targetPlatform,
            game_ids: autoList.map(g => g.game_id),
            confirm: true,
          }));
          announceLibraryChange();
          return t("emu.repairDone", { count: res.updated_count, skipped: res.skipped.length });
        });
      }}
      strDescription={
        <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 260, overflowY: "auto" }}>
          <div>{t("emu.repairImpactBody", { count: autoList.length, platform: targetPlatform.toUpperCase(), exe: preview.current_executable })}</div>
          {preview.affected_games.map(g => (
            <div key={g.game_id} style={{ padding: "6px 8px", background: "#152231", borderRadius: 6 }}>
              <div><strong>{g.title}</strong> {!g.can_auto_repair && <span className="nfd-badge is-warn">{g.reason}</span>}</div>
              <div className="nfd-path">{g.rom_path || g.steam_exe}</div>
            </div>
          ))}
        </div>
      }
    />);
  };
  const confirm = (title: string, description: string, operation: () => Promise<string | void>) => {
    const modal = showModal(<ConfirmModal strTitle={title} strDescription={description} strOKButtonText={t("emu.continue")} strCancelButtonText={t("common.cancel")}
      onCancel={() => modal.Close()} onOK={() => { modal.Close(); void act(operation); }} />);
  };
  return <div className="nfd-ui nfd-emulator"><UIStyles />
    <PageHeader title={t("emu.title")} subtitle={t("emu.subtitle")} actions={<><ButtonItem onClick={() => Navigation.Navigate(MY_LIBRARY_ROUTE)}>{t("emu.myGames")}</ButtonItem><ButtonItem disabled={busy} onClick={() => void load()}>{t("emu.refresh")}</ButtonItem></>} />
    {error && <div role="alert">{error}<ButtonItem onClick={() => void load()}>{t("common.retry")}</ButtonItem></div>}
    {loading ? <SteamSpinner style={{ width: 36, height: 36 }} /> : <>
      <DropdownItem label={t("emu.platform")} selectedOption={platform} rgOptions={emulators.map(e => ({ data: e.platform, label: `${e.name} · ${e.adapter}${e.readiness_label ? ` · ${e.readiness_label}` : e.installed ? ` · ${t("emu.ready")}` : ""}` }))} onChange={o => { setPlatform(String(o.data)); setMessage(""); }} disabled={busy} />
      {emu && <>
        <div className="nfd-emulator-summary">
          <img src={`http://127.0.0.1:20065/emulator_icons/${emu.icon}`} alt="" style={{ width: 72, height: 64, objectFit: "contain" }} />
          <div><strong style={{ fontSize: 20 }}>{emu.name} / {emu.adapter}</strong><div>{emu.readiness_label || (emu.installed ? (emu.external ? t("emu.linked") : t("emu.installed")) : t("emu.missing"))}</div>{!!emu.next_step && <div className="nfd-muted">{emu.next_step}</div>}<div style={{ fontSize: 12, color: "#9fb2c5", overflowWrap: "anywhere" }}>{emu.executable || emu.install_dir}</div></div>
        </div>
        <div className="nfd-emulator-columns"><div><Section title={t("emu.manage")}><ActionGrid>
          <ButtonItem disabled={busy || installing || emu.installed} onClick={() => void act(async () => {
            const result = requireData(await emulatorDownload({ platform }));
            upsertDownload(result as unknown as DownloadTask); getDownloadPoller().addTask(result.task_id);
            return t("emu.downloadQueued");
          })}>{installing ? t("emu.installing") : t("emu.download")}</ButtonItem>
          <ButtonItem disabled={busy || installing} onClick={() => void act(async () => {
            const path = await pick(); if (!path) return t("emu.cancelled");
            requireData(await emulatorRegisterLocal({ platform, path }));
            void previewAndRepairGames(platform);
            return t("emu.linkedOk");
          })}>{t("emu.linkLocal")}</ButtonItem>
          <ButtonItem disabled={busy || !emu.installed || installing} onClick={() => void open()}>{t("emu.launch")}</ButtonItem>
          <ButtonItem disabled={busy || !emu.installed || installing} onClick={() => void importRom()}>{t("emu.importRom")}</ButtonItem>
          <ButtonItem disabled={busy || !emu.installed || installing} onClick={() => confirm(t("emu.configTitle"), t("emu.configBody"), async () => {
            const result = requireData(await emulatorConfigure({ platform }));
            if (!result.ok) throw new Error(result.messages.join("；"));
            return result.messages.join("；") + ` · ${result.backup}`;
          })}>{t("emu.applyConfig")}</ButtonItem>
          <ButtonItem disabled={busy || !emu.installed || installing} onClick={() => void previewAndRepairGames(platform)}>{t("emu.repairGames")}</ButtonItem>
          {emu.readiness_stage === "needs_launch_verify" && (
            <ButtonItem disabled={busy || installing} onClick={() => void act(async () => {
              requireData(await emulatorMarkVerified({ platform }));
              return t("emu.verifiedDone");
            })}>{t("emu.markVerified")}</ButtonItem>
          )}
          <ButtonItem disabled={busy || !emu.installed || !emu.latest_backup || installing} onClick={() => confirm(t("emu.restoreTitle"), t("emu.restoreBody", { backup: emu.latest_backup }), async () => {
            const result = requireData(await emulatorRestoreConfig({ platform, backup: emu.latest_backup })); return result.messages.join("；");
          })}>{t("emu.restoreConfig")}</ButtonItem>
          <ButtonItem disabled={busy || installing || !emu.installed} onClick={() => confirm(emu.external ? t("emu.unlinkTitle") : t("emu.removeTitle"), emu.external ? t("emu.unlinkBody") : t("emu.removeBody"), async () => {
            const result = requireData(await emulatorRemove({ platform }));
            for (const id of result.appids) {
              try {
                const apps = (window as any).SteamClient?.Apps;
                if (!apps?.RemoveShortcut) throw new Error("Steam API unavailable");
                await apps.RemoveShortcut(id);
              }
              catch { toaster.toast({ title: t("emu.removedToast"), body: t("emu.shortcutLeft") }); }
            }
            announceLibraryChange(); return result.message + (result.backup ? `：${result.backup}` : "");
          })}>{emu.external ? t("emu.unlink") : t("emu.remove")}</ButtonItem>
          <ButtonItem onClick={() => Navigation.Navigate(platformLibraryRoute(platform))}>{t("emu.browse")}</ButtonItem>
        </ActionGrid>
        </Section>
        {task && <div role="status" style={{ padding: 12, background: "#17283a", marginTop: 12 }}>{taskText(task)}</div>}
        {message && <div role="status" style={{ padding: 12, background: "#243143", marginTop: 12, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{message}</div>}
        </div><div><Section title={t("emu.checks")}>
        {emu.checks.map(check => <div key={check.label + check.path} className="nfd-check">
          <span style={{ color: check.ok ? "#8acb99" : "#e9ba79" }}>{check.ok ? "✓" : "○"} {check.label}：{check.ok ? t("emu.found") : t("emu.notReady")}</span>
          <div style={{ color: "#9fb2c5", fontSize: 12, overflowWrap: "anywhere" }}>{check.path}</div>
        </div>)}
        </Section><Section title={t("emu.firmware")}>
        {["ps1", "ps2", "nds", "switch"].includes(platform) && <ButtonItem disabled={busy || installing || !emu.installed} onClick={() => void act(async () => {
          const path = await pick(); if (!path) return t("emu.cancelled");
          return requireData(await emulatorImportFirmware({ platform, path })).message;
        })}>{t("emu.importBios")}</ButtonItem>}
        <p style={{ lineHeight: 1.7 }}>{emu.guidance}</p>
        <p style={{ color: "#9fb2c5", fontSize: 12 }}>{t("emu.firmwareNote", { count: emu.firmware_files.length, backups: emu.backup_count })}</p>
        {emu.firmware_files.map(path => <div key={path} className="nfd-path">{path}</div>)}
        </Section></div></div>
      </>}
    </>}
  </div>;
}

export default function EmuManagerPage() {
  return <PageShell><div className="nfd-content"><EmulatorWorkspace /></div></PageShell>;
}
