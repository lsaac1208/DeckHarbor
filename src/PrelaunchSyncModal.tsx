import { ConfirmModal, Focusable, showModal } from "@decky/ui";
import { toaster } from "@decky/api";
import { cloudSaveResolveConflict } from "./api";
import type { SyncLaunchResult } from "./api";
import { t } from "./i18n";
import { ActionButton } from "./ui";

export function askPrelaunchOfflineContinue(syncResult: SyncLaunchResult): Promise<boolean> {
  return new Promise(resolve => {
    let settled = false;
    const finish = (ok: boolean) => {
      if (settled) return;
      settled = true;
      resolve(ok);
    };
    const modal = showModal(
      <ConfirmModal
        strTitle={t("preflight.offline")}
        strOKButtonText={t("preflight.continue")}
        strCancelButtonText={t("preflight.cancel")}
        strDescription={t("preflight.summary")}
        onOK={() => {
          modal.Close();
          finish(true);
        }}
        onCancel={() => {
          modal.Close();
          finish(false);
        }}
      />,
    );
  });
}

export function askPrelaunchConflictResolution(gameId: string, syncResult: SyncLaunchResult): Promise<boolean> {
  return new Promise(resolve => {
    let settled = false;
    const finish = (ok: boolean) => {
      if (settled) return;
      settled = true;
      resolve(ok);
    };
    const runChoice = async (choice: "keep_both" | "use_cloud" | "keep_local") => {
      const targetId = syncResult.cloud_id || gameId;
      try {
        const res = await cloudSaveResolveConflict({ game_id: targetId, choice });
        if (res?.status !== "success" || !res.data?.resolved) {
          toaster.toast({ title: "DeckHarbor", body: t("preflight.error") });
          finish(false);
          return;
        }
        toaster.toast({ title: "DeckHarbor", body: t("preflight.done") });
        finish(true);
      } catch (e: any) {
        toaster.toast({ title: "DeckHarbor", body: t("preflight.error") });
        finish(false);
      }
    };

    const cloudTime = syncResult.cloud_timestamp || "-";
    const localTime = syncResult.local_timestamp || "-";
    const dev = syncResult.cloud_device ? ` · ${syncResult.cloud_device}` : "";
    const modal = showModal(
      <ConfirmModal
        strTitle={t("preflight.conflict")}
        strOKButtonText={t("preflight.both")}
        strCancelButtonText={t("preflight.stop")}
        strDescription={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div>{t("preflight.choose", { game: syncResult.title || gameId })}</div>
            <div style={{ fontSize: 12, color: "#9eb2c4" }}>
              {t("preflight.localTime")} · {syncResult.local_summary || "-"} ({localTime})
              <br />
              {t("preflight.cloudTime")} · {syncResult.cloud_summary || "-"}{dev} ({cloudTime})
            </div>
            <Focusable flow-children="row" style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 4 }}>
              <ActionButton
                onClick={() => {
                  modal.Close();
                  void runChoice("keep_local");
                }}
              >
                {t("preflight.local")}
              </ActionButton>
              <ActionButton
                onClick={() => {
                  modal.Close();
                  void runChoice("use_cloud");
                }}
              >
                {t("preflight.cloud")}
              </ActionButton>
            </Focusable>
          </div>
        }
        onOK={() => {
          modal.Close();
          void runChoice("keep_both");
        }}
        onCancel={() => {
          modal.Close();
          finish(false);
        }}
      />,
    );
  });
}
