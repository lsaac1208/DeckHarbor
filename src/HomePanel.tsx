import { useState, useEffect } from "react";
import { Navigation, Router } from "@decky/ui";
import { ActionButton, PageTabs, Section, UIStyles } from "./ui";
import { MY_LIBRARY_ROUTE, EMU_MANAGER_ROUTE, LOGIN_ROUTE, LIBRARY_ROUTE, SETTINGS_ROUTE, TOOLBOX_ROUTE } from "./routes";
import { DownloadStack } from "./library/DownloadStack";
import { onDownloadChange, getDownloadQueue } from "./downloadStore";
import { getDownloadPoller } from "./downloadPoller";
import { useLoginState } from "./loginState";
import LibraryDashboard from "./LibraryDashboard";
import { useI18n } from "./i18n";
import { APP_VERSION } from "./toolboxModel";
import { useLibraryTabMergeHealth } from "./libraryTabs";

function navigate(path: string) {
  Router.CloseSideMenus?.();
  Navigation.Navigate(path);
}

export default function HomePanel() {
  const { t } = useI18n();
  const health = useLibraryTabMergeHealth();
  const [tab, setTab] = useState("home");
  const { login, loading } = useLoginState({ validateOnMount: true, refreshOnVisible: true });
  const [queue, setQueue] = useState(getDownloadQueue);
  useEffect(() => onDownloadChange(setQueue), []);
  useEffect(() => {
    const poller = getDownloadPoller();
    void poller.resumeAll();
    return () => { poller.stopIfIdle(); };
  }, []);
  const account = loading ? t("home.checking") : login?.logged_in ? t("home.signedIn", { name: login.account_name || t("settings.unknownAccount") }) : t("home.signedOut");
  return <div className="nfd-ui nfd-qam"><UIStyles />
    <PageTabs activeTab={tab} onShowTab={setTab} tabs={[
      { id: "home", title: t("home.tab"), content: <>
        <Section title="DeckHarbor"><p className="nfd-muted">{account}</p>
          {health.tripped && <div role="status" className="nfd-message">{t("qam.mergeTripped", { reason: health.reason || health.detail })}</div>}
          <div className="nfd-actions">
            <ActionButton className="is-primary" onClick={() => navigate(MY_LIBRARY_ROUTE)}>{t("home.myGames")}</ActionButton>
            <ActionButton className="is-primary" onClick={() => navigate(TOOLBOX_ROUTE)}>{t("home.toolbox")}</ActionButton>
            <ActionButton onClick={() => navigate(EMU_MANAGER_ROUTE)}>{t("home.emulators")}</ActionButton>
            <ActionButton onClick={() => navigate(LIBRARY_ROUTE)}>{t("home.discover")}</ActionButton>
            <ActionButton onClick={() => navigate(SETTINGS_ROUTE)}>{t("home.settings")}</ActionButton>
            {!loading && !login?.logged_in && <ActionButton onClick={() => navigate(LOGIN_ROUTE)}>{t("home.login")}</ActionButton>}
          </div>
        </Section>
        <DownloadStack tasks={queue} />
        {!queue.length && <p className="nfd-muted">{t("home.noDownloads")}</p>}
      </> },
      { id: "library", title: t("home.library"), content: <LibraryDashboard compact /> },
      { id: "about", title: t("home.about"), content: <Section title="DeckHarbor"><p>{t("about.tagline")}</p><p className="nfd-muted">{t("about.version", { version: APP_VERSION })}</p><p className="nfd-muted">{t("about.body1")}</p><p className="nfd-muted">{t("about.body2")}</p><p className="nfd-muted">{t("about.body3")}</p><ActionButton onClick={() => navigate(SETTINGS_ROUTE)}>{t("home.openSettings")}</ActionButton></Section> },
    ]} />
  </div>;
}
