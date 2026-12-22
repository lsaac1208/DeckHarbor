import { Focusable, showModal } from "@decky/ui";
import { toaster } from "@decky/api";
import { useCallback, useEffect, useState } from "react";
import {
  cloudSaveBackupRestore,
  cloudSaveDownload,
  cloudSaveGetPending,
  cloudSavePreview,
  cloudSaveResolveConflict,
  cloudSaveUpload,
} from "./api";
import type {
  CloudSaveBackupEntry,
  CloudSavePendingEntry,
  CloudSavePendingUpload,
  CloudSaveScopePreview,
} from "./api";
import { useI18n } from "./i18n";
import { formatBytes } from "./toolboxModel";
import { ActionButton, ActionGrid, ConfirmModal, Section, SelectField } from "./ui";

export function selectDefaultConflictGame(
  pendingList: CloudSavePendingEntry[],
  currentSelection: string,
  defaultGameId: string,
): string {
  if (currentSelection && pendingList.some(item => item.game_id === currentSelection)) {
    return currentSelection;
  }
  if (defaultGameId && pendingList.some(item => item.game_id === defaultGameId)) {
    return defaultGameId;
  }
  return pendingList[0]?.game_id || "";
}

export function selectDefaultScopeGame(
  games: CloudSaveScopePreview[],
  currentSelection: string,
  defaultGameId: string,
): string {
  if (currentSelection && games.some(g => g.game_id === currentSelection)) {
    return currentSelection;
  }
  if (defaultGameId && games.some(g => g.game_id === defaultGameId)) {
    return defaultGameId;
  }
  return games[0]?.game_id || "";
}

export default function CloudSyncWorkspace({
  onSynced,
}: {
  onSynced?: () => void;
}) {
  const { t } = useI18n();
  const [pendingList, setPendingList] = useState<CloudSavePendingEntry[]>([]);
  const [pendingUploads, setPendingUploads] = useState<CloudSavePendingUpload[]>([]);
  const [backups, setBackups] = useState<CloudSaveBackupEntry[]>([]);
  const [selectedConflictId, setSelectedConflictId] = useState("");
  const [scopeGames, setScopeGames] = useState<CloudSaveScopePreview[]>([]);
  const [selectedScopeId, setSelectedScopeId] = useState("");
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");

  const loadWorkspace = useCallback(async () => {
    try {
      const [pendingRes, previewRes] = await Promise.all([
        cloudSaveGetPending(),
        cloudSavePreview(),
      ]);
      if (pendingRes?.status === "success" && pendingRes.data) {
        const list = pendingRes.data.pending_list || Object.values(pendingRes.data.pending || {});
        setPendingList(list);
        setPendingUploads(pendingRes.data.pending_uploads || []);
        setBackups(pendingRes.data.backups || []);
        setSelectedConflictId(prev =>
          selectDefaultConflictGame(list, prev, pendingRes.data?.default_game_id || ""),
        );
      }
      if (previewRes?.status === "success" && previewRes.data) {
        const games = previewRes.data.games || [];
        setScopeGames(games);
        setSelectedScopeId(prev =>
          selectDefaultScopeGame(games, prev, previewRes.data?.default_game_id || ""),
        );
      }
    } catch {
      // keep previous workspace state
    }
  }, []);

  useEffect(() => {
    void loadWorkspace();
    const onVisible = () => {
      if (document.visibilityState === "visible") void loadWorkspace();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [loadWorkspace]);

  const activeConflict =
    pendingList.find(item => item.game_id === selectedConflictId) || pendingList[0] || null;
  const activeScope =
    scopeGames.find(g => g.game_id === selectedScopeId) || scopeGames[0] || null;

  const resolveConflictChoice = async (
    item: CloudSavePendingEntry,
    choice: "keep_both" | "keep_local" | "use_cloud",
  ) => {
    if (busy) return;
    setBusy(`resolve:${item.game_id}`);
    setMessage("");
    try {
      const r = await cloudSaveResolveConflict({ game_id: item.game_id, choice });
      if (r?.status !== "success" || !r.data?.resolved) {
        const msg = r?.message || t("settings.unknownError");
        setMessage(msg);
        toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3500 });
        return;
      }
      const msg = r.data.message || t("settings.cloudOn");
      setMessage(msg);
      toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3000 });
      await loadWorkspace();
      onSynced?.();
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : t("settings.unknownError");
      setMessage(msg);
      toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3500 });
    } finally {
      setBusy("");
    }
  };

  const retryPendingUpload = async (gameId: string) => {
    if (busy) return;
    setBusy(`retry:${gameId}`);
    setMessage("");
    try {
      const r = await cloudSaveUpload({ game_id: gameId });
      if (r?.status !== "success" || !r.data) {
        const msg = r?.message || t("settings.uploadFail");
        setMessage(msg);
        toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3500 });
        return;
      }
      const msg = r.data.message || `${r.data.count} uploaded`;
      setMessage(msg);
      toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3000 });
      await loadWorkspace();
      onSynced?.();
    } finally {
      setBusy("");
    }
  };

  const restoreBackup = (backup: CloudSaveBackupEntry) => {
    if (busy) return;
    const modal = showModal(
      <ConfirmModal
        strTitle={t("settings.cloudBackupRestoreTitle")}
        strDescription={t("settings.cloudBackupRestoreBody", { count: backup.file_count })}
        strOKButtonText={t("settings.cloudBackupRestore")}
        strCancelButtonText={t("common.cancel")}
        onCancel={() => modal.Close()}
        onOK={() => {
          modal.Close();
          void (async () => {
            setBusy(`bak:${backup.backup_id}`);
            try {
              const r = await cloudSaveBackupRestore({ backup_path: backup.backup_path });
              if (r?.status !== "success" || !r.data) {
                const msg = r?.message || t("settings.downloadFail");
                setMessage(msg);
                toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3500 });
                return;
              }
              const msg = r.data.message || t("toolbox.restored", { count: r.data.restored_files });
              setMessage(msg);
              toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3000 });
              await loadWorkspace();
              onSynced?.();
            } finally {
              setBusy("");
            }
          })();
        }}
      />,
    );
  };

  const uploadSingleGame = async (game: CloudSaveScopePreview) => {
    if (busy) return;
    setBusy(`up:${game.game_id}`);
    setMessage("");
    try {
      const r = await cloudSaveUpload({ game_id: game.game_id });
      if (r?.status !== "success" || !r.data) {
        const msg = r?.message || t("settings.uploadFail");
        setMessage(msg);
        toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3500 });
        return;
      }
      const msg = r.data.message || "";
      setMessage(msg);
      toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3000 });
      await loadWorkspace();
      onSynced?.();
    } finally {
      setBusy("");
    }
  };

  const restoreSingleGame = (game: CloudSaveScopePreview) => {
    if (busy) return;
    const modal = showModal(
      <ConfirmModal
        strTitle={game.platform_token ? t("settings.platformRestore") : t("settings.cloudRestoreConfirmTitle")}
        strDescription={t("settings.cloudRestoreConfirmBody", {
          title: game.platform_token ? (game.affected_games || []).join(" · ") : game.title || game.game_id,
          paths: (game.paths || []).join(" · "),
        })}
        strOKButtonText={game.platform_token ? t("settings.platformRestore") : t("settings.cloudRestoreGame")}
        strCancelButtonText={t("common.cancel")}
        onCancel={() => modal.Close()}
        onOK={() => {
          modal.Close();
          void (async () => {
            setBusy(`dl:${game.game_id}`);
            setMessage("");
            try {
              const r = await cloudSaveDownload({ game_id: game.game_id, platform_token: game.platform_token });
              if (r?.status !== "success" || !r.data) {
                const msg = r?.message || t("settings.downloadFail");
                setMessage(msg);
                toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3500 });
                return;
              }
              const msg = r.data.message || "";
              setMessage(msg);
              toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3000 });
              await loadWorkspace();
              onSynced?.();
            } finally {
              setBusy("");
            }
          })();
        }}
      />,
    );
  };

  const restoreAllWithPreview = () => {
    if (busy || !scopeGames.length) return;
    const lines = scopeGames
      .filter(g => g.has_rule)
      .map(g => `• ${g.title || g.game_id} → ${(g.paths || [])[0] || ""}`);
    const modal = showModal(
      <ConfirmModal
        strTitle={t("settings.cloudBatchConfirmTitle")}
        strDescription={t("settings.cloudBatchConfirmBody", {
          count: lines.length,
          list: lines.join("\n"),
        })}
        strOKButtonText={t("settings.cloudBatchRestore")}
        strCancelButtonText={t("common.cancel")}
        onCancel={() => modal.Close()}
        onOK={() => {
          modal.Close();
          void (async () => {
            setBusy("batch-dl");
            setMessage("");
            try {
              const r = await cloudSaveDownload({ confirm_batch: true });
              if (r?.status !== "success" || !r.data) {
                const msg = r?.message || t("settings.downloadFail");
                setMessage(msg);
                toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3500 });
                return;
              }
              const msg = r.data.message || "";
              setMessage(msg);
              toaster.toast({ title: t("settings.cloud"), body: msg, duration: 3000 });
              await loadWorkspace();
              onSynced?.();
            } finally {
              setBusy("");
            }
          })();
        }}
      />,
    );
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <Section title={t("settings.cloudPendingTitle")}>
        {!pendingList.length ? (
          <p className="nfd-muted">{t("settings.cloudPendingEmpty")}</p>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {pendingList.length > 1 && (
              <SelectField
                label={t("settings.cloudPendingPick", {
                  title: activeConflict?.title || activeConflict?.game_id || "",
                })}
                rgOptions={pendingList.map(item => ({
                  data: item.game_id,
                  label: `${item.title || item.game_id} (${(item.platform || "pc").toUpperCase()})`,
                }))}
                selectedOption={activeConflict?.game_id}
                onChange={opt => setSelectedConflictId(String(opt.data || ""))}
              />
            )}
            {activeConflict && (
              <div className="nfd-toolbox-item" style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                  <strong>{activeConflict.title || activeConflict.game_id}</strong>
                  <span className="nfd-badge">{(activeConflict.platform || "pc").toUpperCase()}</span>
                </div>
                <div className="nfd-muted" style={{ lineHeight: 1.5 }}>
                  <div>
                    {t("settings.cloudLocalInfo", {
                      summary: activeConflict.local_summary || `${activeConflict.local_count || 0}`,
                      time: activeConflict.local_timestamp || activeConflict.created_at || "-",
                    })}
                  </div>
                  <div>
                    {t("settings.cloudRemoteInfo", {
                      summary: activeConflict.cloud_summary || `${activeConflict.cloud_count || 0}`,
                      device: activeConflict.cloud_device ? ` (${activeConflict.cloud_device})` : "",
                      time: activeConflict.cloud_timestamp || "-",
                    })}
                  </div>
                  {activeConflict.last_sync_at && (
                    <div>{t("settings.cloudLastSync", { time: activeConflict.last_sync_at })}</div>
                  )}
                </div>
                <ActionGrid>
                  <ActionButton
                    className="is-primary"
                    disabled={!!busy}
                    onClick={() => void resolveConflictChoice(activeConflict, "keep_both")}
                  >
                    {t("settings.cloudKeepBoth")}
                  </ActionButton>
                  <ActionButton
                    disabled={!!busy}
                    onClick={() => void resolveConflictChoice(activeConflict, "keep_local")}
                  >
                    {t("settings.cloudKeepLocal")}
                  </ActionButton>
                  <ActionButton
                    disabled={!!busy}
                    onClick={() => void resolveConflictChoice(activeConflict, "use_cloud")}
                  >
                    {t("settings.cloudUseCloud")}
                  </ActionButton>
                </ActionGrid>
              </div>
            )}
          </div>
        )}
      </Section>

      {pendingUploads.length > 0 && (
        <Section title={t("settings.cloudRetryTitle", { count: pendingUploads.length })}>
          <Focusable className="nfd-toolbox-list" flow-children="column">
            {pendingUploads.map(pu => (
              <div key={pu.game_id} className="nfd-toolbox-item">
                <div className="nfd-grow">
                  <strong>{pu.title || pu.game_id}</strong>
                  <div className="nfd-muted">
                    {[pu.last_error, pu.pending_since, pu.last_sync_at].filter(Boolean).join(" · ")}
                  </div>
                </div>
                <ActionButton disabled={!!busy} onClick={() => void retryPendingUpload(pu.game_id)}>
                  {t("settings.cloudRetryNow")}
                </ActionButton>
              </div>
            ))}
          </Focusable>
        </Section>
      )}

      {scopeGames.length > 0 && (
        <Section title={t("settings.cloudScopeTitle")}>
          <SelectField
            label={t("settings.cloudScopeSelect", {
              title: activeScope?.title || activeScope?.game_id || "",
            })}
            rgOptions={scopeGames.map(g => ({
              data: g.game_id,
              label: `${g.title || g.game_id} (${(g.platform || "pc").toUpperCase()})`,
            }))}
            selectedOption={activeScope?.game_id}
            onChange={opt => setSelectedScopeId(String(opt.data || ""))}
          />
          {activeScope && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {!activeScope.has_rule && !activeScope.platform_token ? (
                <div className="nfd-message is-error">{activeScope.reason || t("settings.cloudNoRule")}</div>
              ) : (
                <>
                  <div className="nfd-muted">
                    {t("settings.cloudScopeStats", {
                      rule: activeScope.rule_source || "-",
                      count: activeScope.file_count,
                      size: formatBytes(activeScope.total_bytes || 0),
                      skipped: activeScope.skipped_count || 0,
                    })}
                  </div>
                  {activeScope.platform_token && (
                    <div className="nfd-message" style={{ overflowWrap: "anywhere" }}>
                      {t("settings.platformRestore")} · {(activeScope.affected_games || []).join(" · ")}
                      <div style={{ maxHeight: 120, overflowY: "auto" }} tabIndex={0}>
                        {(activeScope.files || []).map(file => <div key={file}>{file}</div>)}
                        {activeScope.file_count > (activeScope.files || []).length && <div>…</div>}
                      </div>
                    </div>
                  )}
                  {(activeScope.paths || []).slice(0, 3).map(p => (
                    <div key={p} className="nfd-path">{p}</div>
                  ))}
                </>
              )}
              <ActionGrid>
                <ActionButton
                  className="is-primary"
                  disabled={!!busy || !activeScope.has_rule}
                  onClick={() => void uploadSingleGame(activeScope)}
                >
                  {t("settings.cloudUploadGame")}
                </ActionButton>
                <ActionButton
                  disabled={!!busy || (!activeScope.has_rule && !activeScope.platform_token)}
                  onClick={() => restoreSingleGame(activeScope)}
                >
                  {activeScope.platform_token ? t("settings.platformRestore") : t("settings.cloudRestoreGame")}
                </ActionButton>
                {scopeGames.length > 1 && (
                  <ActionButton disabled={!!busy} onClick={restoreAllWithPreview}>
                    {t("settings.cloudBatchRestore")}
                  </ActionButton>
                )}
              </ActionGrid>
            </div>
          )}
        </Section>
      )}

      {backups.length > 0 && (
        <Section title={t("settings.cloudBackupsTitle")}>
          <Focusable className="nfd-toolbox-list" flow-children="column">
            {backups.slice(0, 10).map(bak => (
              <div key={bak.backup_id} className="nfd-toolbox-item">
                <div className="nfd-grow">
                  <strong>{bak.backup_id}</strong>
                  <div className="nfd-muted">
                    {`${bak.created_at} · ${bak.file_count} files · ${formatBytes(bak.size_bytes)}`}
                  </div>
                  <div className="nfd-path">{bak.backup_path}</div>
                </div>
                <ActionButton disabled={!!busy} onClick={() => restoreBackup(bak)}>
                  {t("settings.cloudBackupRestore")}
                </ActionButton>
              </div>
            ))}
          </Focusable>
        </Section>
      )}

      {message && (
        <div style={{ fontSize: 12, color: "#9eb2c4", lineHeight: 1.5 }}>{message}</div>
      )}
    </div>
  );
}
