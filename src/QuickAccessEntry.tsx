import { useEffect, useState } from "react";
import { Focusable, Navigation } from "@decky/ui";
import { ActionButton, ActionGrid, UIStyles, PageHeader } from "./ui";
import { MY_LIBRARY_ROUTE, LIBRARY_ROUTE, EMU_MANAGER_ROUTE, SETTINGS_ROUTE, TOOLBOX_ROUTE } from "./routes";
import { DownloadStack } from "./library/DownloadStack";
import { getDownloadQueue, getRecentInstalled, onDownloadChange, onRecentInstalledChange } from "./downloadStore";
import { deriveHomePanelPriority } from "./downloadState";
import { useI18n } from "./i18n";

const MERGE_STORAGE_KEY = "deckharbor.libraryTabMerge.v1";

function readMergeReason(): string {
  try {
    const parsed = JSON.parse(localStorage.getItem(MERGE_STORAGE_KEY) || "") as { tripped?: boolean; reason?: string; detail?: string };
    return parsed?.tripped ? String(parsed.reason || parsed.detail || "splice-bail") : "";
  } catch { return ""; }
}

function useMergeNotice(): string {
  const [reason, setReason] = useState(readMergeReason);
  useEffect(() => {
    const sync = (event: Event) => {
      const detail = (event as CustomEvent<{ tripped?: boolean; reason?: string; detail?: string }>).detail;
      if (detail) setReason(detail.tripped ? String(detail.reason || detail.detail || "splice-bail") : "");
      else setReason(readMergeReason());
    };
    window.addEventListener("newfreedeck-library-tabs-health", sync);
    window.addEventListener("newfreedeck-settings-changed", sync);
    return () => {
      window.removeEventListener("newfreedeck-library-tabs-health", sync);
      window.removeEventListener("newfreedeck-settings-changed", sync);
    };
  }, []);
  return reason;
}

export default function QuickAccessEntry() {
  const { t } = useI18n();
  const mergeReason = useMergeNotice();
  const [queue, setQueue] = useState(getDownloadQueue);
  const [recentInstalled, setRecentInstalled] = useState(getRecentInstalled);
  useEffect(() => onDownloadChange(setQueue), []);
  useEffect(() => onRecentInstalledChange(setRecentInstalled), []);
  const priority = deriveHomePanelPriority(queue, recentInstalled.length);
  const actions = (
    <ActionGrid>
      <ActionButton className="is-primary" onClick={() => Navigation.Navigate(MY_LIBRARY_ROUTE)}>{t("quick.myGames")}</ActionButton>
      <ActionButton className="is-primary" onClick={() => Navigation.Navigate(LIBRARY_ROUTE)}>{t("quick.discover")}</ActionButton>
      <ActionButton onClick={() => Navigation.Navigate(TOOLBOX_ROUTE)}>{t("quick.toolbox")}</ActionButton>
      <ActionButton onClick={() => Navigation.Navigate(EMU_MANAGER_ROUTE)}>{t("quick.emulators")}</ActionButton>
      <ActionButton onClick={() => Navigation.Navigate(SETTINGS_ROUTE)}>{t("quick.settings")}</ActionButton>
    </ActionGrid>
  );
  return <Focusable className="nfd-ui" flow-children="column" style={{ padding: 24 }}><UIStyles /><PageHeader title="DeckHarbor" subtitle={t("quick.subtitle")} />
    {mergeReason && <div role="status" className="nfd-message">{t("qam.mergeTripped", { reason: mergeReason })}</div>}
    {priority.showQueueFirst ? <><DownloadStack tasks={queue} />{actions}</> : <>{actions}<DownloadStack tasks={queue} /></>}
  </Focusable>;
}
