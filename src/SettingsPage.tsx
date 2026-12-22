import { Navigation, TextField } from "@decky/ui";
import { MY_LIBRARY_ROUTE, TOOLBOX_ROUTE } from "./routes";
import { ActionButton as ButtonItem, Section as PanelSection, Row as PanelSectionRow, SettingToggle as ToggleField, PageShell, PageHeader, SelectField } from "./ui";
import { useI18n } from "./i18n";
import { useLibraryTabMergeHealth } from "./libraryTabs";
import { EmulatorWorkspace } from "./EmuManagerPage";
/* ═══════════════════════════════════════════
   NewFreedeck — 设置页
   ═══════════════════════════════════════════ */

import {
  Focusable,
  DialogButton,
} from "@decky/ui";
import { toaster, openFilePicker, FileSelectionType } from "@decky/api";
import { useState, useEffect, useCallback, useRef } from "react";
import type { ReactNode, CSSProperties, ComponentType } from "react";
import { IoMdRefresh } from "react-icons/io";
import {
  getSettings, setSettings as saveSettingsApi,
  getBuildInfo,
  listMediaMounts, clearLogin,
  emulatorList, emulatorDownload, emulatorLaunchAppimage,
  uninstallEmulator,
  downloadPoll,
  cloudSaveHistory,
  baiduGetAuthUrl, baiduExchangeCode, baiduCheckLogin, baiduClearLogin,
  cloudProviderStatus, cloudSaveCredential, cloudClearCredential,
} from "./api";
import type { EmulatorInfo, DownloadTask, LoginState, CloudSaveRecord, CloudProviderCredentialStatus, BuildInfo } from "./api";
import { APP_VERSION, FRONTEND_BUILD_ID, pickRemovableMount } from "./toolboxModel";
import { upsertDownload } from "./downloadStore";
import { getDownloadPoller } from "./downloadPoller";
import type { SettingsData, StorageMount } from "./api";
import { setLoginState, useLoginState } from "./loginState";
import CloudSyncWorkspace from "./CloudSyncWorkspace";
import { readLog } from "./api";

/* ── 工具函数 ────────────────────────── */

async function pickFolder(startPath: string): Promise<string> {
  const base = String(startPath || "/home/deck").trim() || "/home/deck";
  const result = await openFilePicker(FileSelectionType.FOLDER, base, false, true);
  return String(result?.realpath || result?.path || "").trim();
}

function formatFree(bytes: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = bytes;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(i > 0 ? 1 : 0)} ${units[i]}`;
}

function PageView({ title, description, titleItem, children }: {
  title: ReactNode; description?: ReactNode; titleItem?: ReactNode; fullPage?: boolean; children: ReactNode;
}) {
  return <div className="nfd-settings-section">
    <div className="nfd-settings-section-header"><div><h2>{title}</h2>{description && <p className="nfd-muted">{description}</p>}</div>{titleItem}</div>
    {children}
  </div>;
}

function IconButton({ icon: Icon, onOKActionDescription, disabled, onClick }: {
  icon: ComponentType<{ style?: CSSProperties }>;
  onOKActionDescription: string;
  disabled?: boolean;
  onClick: () => void;
}) {
  return (
    <ButtonItem
      disabled={disabled}
      onOKActionDescription={onOKActionDescription}
      onClick={onClick}
      style={{ height: "28px", width: "28px", minWidth: 0, padding: "10px 6px" }}
    >
      <Icon style={{ marginTop: "-4px", display: "block" }} />
    </ButtonItem>
  );
}

/* ── 默认值 ──────────────────────────── */

const EMPTY_SETTINGS: SettingsData = {
  download_path: "",
  install_path: "",
  auto_delete_after_install: false,
  auto_suspend_on_download: false,
  emulator_crt_enabled: true,
  lsfg_enabled: true,
  show_playtime_widget: true,
  show_freedeck_library_entry: true,
  screen_off_auto_suspend: false,
  cloud_save_auto_upload: true,
  cloud_save_sync_on_launch: true,
  cloud_save_auto_restore_on_install: false,
  cloud_save_provider: "",
  ui_language: "auto",
  library_tab_merge: true,
  sgdb_api_key: "",
};

function coalesceSettings(data: Partial<SettingsData> | undefined, base: SettingsData = EMPTY_SETTINGS): SettingsData {
  const language = data?.ui_language ?? base.ui_language;
  const ui_language = language === "zh-CN" || language === "en" || language === "auto" ? language : "auto";
  const library_tab_merge = data && "library_tab_merge" in data && typeof data.library_tab_merge === "boolean" ? data.library_tab_merge : base.library_tab_merge;
  const sgdb_api_key = typeof data?.sgdb_api_key === "string" ? data.sgdb_api_key : base.sgdb_api_key;
  return { ...base, ...data, ui_language, library_tab_merge, sgdb_api_key };
}

/* ── 基础页 ────────────────────────────── */

function BasicSettings({ settings, saving, mounts: _mounts, checkingMediaMounts,
  onPickDownloadDir, onUseDownloadDirFromMedia,
  onPickInstallDir, onUseInstallDirFromMedia,
  savePatch,
}: {
  settings: SettingsData;
  saving: boolean;
  mounts: StorageMount[];
  checkingMediaMounts: boolean;
  onPickDownloadDir: () => void;
  onUseDownloadDirFromMedia: () => void;
  onPickInstallDir: () => void;
  onUseInstallDirFromMedia: () => void;
  savePatch: (patch: Partial<SettingsData>, toast?: string) => Promise<boolean | void>;
}) {
  const { t } = useI18n();
  return (
    <PageView title={t("settings.basic")} fullPage={false}>
      <PanelSection title={t("settings.downloadDir")}>
        <PanelSectionRow>
          <div style={{ fontSize: 12, lineHeight: 1.5 }}>{settings.download_path || t("settings.unset")}</div>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={onPickDownloadDir} disabled={saving}>
            {t("settings.pickDownload")}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem onClick={onUseDownloadDirFromMedia} disabled={saving || checkingMediaMounts}>
            {checkingMediaMounts ? t("settings.checkingMedia") : t("settings.sdcard")}
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title={t("settings.installDir")}>
        <PanelSectionRow>
          <div style={{ fontSize: 12, lineHeight: 1.5 }}>{settings.install_path || t("settings.unset")}</div>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={onPickInstallDir} disabled={saving}>
            {t("settings.pickInstall")}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem onClick={onUseInstallDirFromMedia} disabled={saving || checkingMediaMounts}>
            {checkingMediaMounts ? t("settings.checkingMedia") : t("settings.sdcard")}
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title={t("settings.installBehavior")}>
        <PanelSectionRow>
          <ToggleField
            label={t("settings.autoDelete")}
            description={t("settings.autoDeleteHint")}
            checked={Boolean(settings.auto_delete_after_install)}
            onChange={(v: boolean) => savePatch({ auto_delete_after_install: v })}
            disabled={saving}
          />
        </PanelSectionRow>
      </PanelSection>
    </PageView>
  );
}

/* ── 运行页 ────────────────────────────── */

function RuntimeSettings({ settings, saving, savePatch }: {
  settings: SettingsData;
  saving: boolean;
  savePatch: (patch: Partial<SettingsData>, toast?: string) => Promise<boolean | void>;
}) {
  const { t } = useI18n();
  return (
    <PageView title={t("settings.runtime")} fullPage={false}>
      <PanelSection title={t("settings.libraryHome")}>
        <PanelSectionRow>
          <ToggleField
            label={t("settings.showPlaytime")}
            description={t("settings.showPlaytimeHint")}
            checked={Boolean(settings.show_playtime_widget)}
            onChange={v => savePatch({ show_playtime_widget: v })}
            disabled={saving}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label={t("settings.showEntry")}
            description={t("settings.showEntryHint")}
            checked={Boolean(settings.show_freedeck_library_entry)}
            onChange={v => savePatch({ show_freedeck_library_entry: v })}
            disabled={saving}
          />
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title={t("settings.launchers")}>
        <PanelSectionRow>
          <ToggleField
            label={t("settings.crt")}
            description={t("settings.crtHint")}
            checked={Boolean(settings.emulator_crt_enabled)}
            onChange={(v: boolean) => savePatch({ emulator_crt_enabled: v })}
            disabled={saving}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label={t("settings.lsfg")}
            description={t("settings.lsfgHint")}
            checked={Boolean(settings.lsfg_enabled)}
            onChange={(v: boolean) =>
              savePatch({ lsfg_enabled: v }, v ? t("settings.lsfgOn") : t("settings.lsfgOff"))
            }
            disabled={saving}
          />
        </PanelSectionRow>
      </PanelSection>
    </PageView>
  );
}

/* ── 账号页 ────────────────────────────── */

function AccountSettings({ login, loginLoading, clearingLogin, onClearLogin, saving }: {
  login: LoginState | null;
  loginLoading: boolean;
  clearingLogin: boolean;
  onClearLogin: () => void;
  saving: boolean;
}) {
  const { t } = useI18n();
  const [baiduLogin, setBaiduLogin] = useState<LoginState | null>(null);
  const [baiduLoading, setBaiduLoading] = useState(false);
  const [baiduClearing, setBaiduClearing] = useState(false);
  const [providerStatuses, setProviderStatuses] = useState<Record<string, CloudProviderCredentialStatus>>({});
  const [providersLoading, setProvidersLoading] = useState(false);
  const [quarkCookieInput, setQuarkCookieInput] = useState("");
  const [quarkBusy, setQuarkBusy] = useState(false);
  const [alistUrlInput, setAlistUrlInput] = useState("");
  const [alistTokenInput, setAlistTokenInput] = useState("");
  const [directBusy, setDirectBusy] = useState(false);

  const loadProviderStatuses = useCallback(async () => {
    setProvidersLoading(true);
    try {
      const r = await cloudProviderStatus();
      const map = r?.data?.providers;
      if (map && typeof map === "object") {
        setProviderStatuses(map);
        if (map.direct?.alist_url) setAlistUrlInput(prev => prev || String(map.direct?.alist_url || ""));
      }
    } catch {} finally {
      setProvidersLoading(false);
    }
  }, []);

  const checkBaidu = useCallback(async () => {
    setBaiduLoading(true);
    try {
      const r = await baiduCheckLogin();
      setBaiduLogin(r?.data ?? null);
    } catch {} finally {
      setBaiduLoading(false);
    }
  }, []);

  useEffect(() => {
    checkBaidu();
    loadProviderStatuses();
  }, [checkBaidu, loadProviderStatuses]);

  const onSaveQuark = async () => {
    const cookie = quarkCookieInput.trim();
    if (!cookie) {
      toaster.toast({ title: t("settings.quark"), body: t("settings.quarkMissingCookie"), duration: 2500 });
      return;
    }
    setQuarkBusy(true);
    try {
      const r = await cloudSaveCredential({ provider: "quark", cookie });
      if (r?.status !== "success" || !r.data) throw new Error(r?.message || t("settings.unknownError"));
      setProviderStatuses(prev => ({ ...prev, quark: r.data! }));
      setQuarkCookieInput("");
      toaster.toast({ title: t("settings.quark"), body: t("settings.quarkSaved"), duration: 3000 });
    } catch (e: any) {
      toaster.toast({ title: t("settings.quark"), body: t("settings.providerOpFail", { message: e?.message || t("settings.unknownError") }), duration: 3500 });
    } finally {
      setQuarkBusy(false);
    }
  };

  const onClearQuark = async () => {
    setQuarkBusy(true);
    try {
      const r = await cloudClearCredential({ provider: "quark" });
      if (r?.status !== "success" || !r.data) throw new Error(r?.message || t("settings.unknownError"));
      setProviderStatuses(prev => ({ ...prev, quark: r.data! }));
      setQuarkCookieInput("");
      toaster.toast({ title: t("settings.quark"), body: t("settings.quarkCleared"), duration: 2500 });
    } catch (e: any) {
      toaster.toast({ title: t("settings.quark"), body: t("settings.providerOpFail", { message: e?.message || t("settings.unknownError") }), duration: 3000 });
    } finally {
      setQuarkBusy(false);
    }
  };

  const onSaveDirect = async () => {
    const alistUrl = alistUrlInput.trim();
    if (!alistUrl) {
      toaster.toast({ title: t("settings.directAlist"), body: t("settings.directMissingUrl"), duration: 2500 });
      return;
    }
    setDirectBusy(true);
    try {
      const r = await cloudSaveCredential({
        provider: "direct",
        alist_url: alistUrl,
        access_token: alistTokenInput.trim() || undefined,
      });
      if (r?.status !== "success" || !r.data) throw new Error(r?.message || t("settings.unknownError"));
      setProviderStatuses(prev => ({ ...prev, direct: r.data! }));
      setAlistTokenInput("");
      toaster.toast({ title: t("settings.directAlist"), body: t("settings.directSaved"), duration: 3000 });
    } catch (e: any) {
      toaster.toast({ title: t("settings.directAlist"), body: t("settings.providerOpFail", { message: e?.message || t("settings.unknownError") }), duration: 3500 });
    } finally {
      setDirectBusy(false);
    }
  };

  const onClearDirect = async () => {
    setDirectBusy(true);
    try {
      const r = await cloudClearCredential({ provider: "direct" });
      if (r?.status !== "success" || !r.data) throw new Error(r?.message || t("settings.unknownError"));
      setProviderStatuses(prev => ({ ...prev, direct: r.data! }));
      setAlistUrlInput("");
      setAlistTokenInput("");
      toaster.toast({ title: t("settings.directAlist"), body: t("settings.directCleared"), duration: 2500 });
    } catch (e: any) {
      toaster.toast({ title: t("settings.directAlist"), body: t("settings.providerOpFail", { message: e?.message || t("settings.unknownError") }), duration: 3000 });
    } finally {
      setDirectBusy(false);
    }
  };

  const onBaiduAuth = async () => {
    try {
      const r = await baiduGetAuthUrl();
      const url = r?.data?.url;
      if (url) {
        // 用 Steam 内置浏览器打开授权页，回调页面会自动换 token
        (window as any).SteamClient?.Browser?.OpenURL?.(url) || window.open(url, "_blank");
        toaster.toast({ title: t("settings.baidu"), body: t("settings.baiduToast"), duration: 3000 });
      }
    } catch (e: any) {
      toaster.toast({ title: t("settings.baidu"), body: t("settings.baiduFail", { message: e?.message || t("settings.unknownError") }), duration: 3000 });
    }
  };

  const onBaiduClear = async () => {
    setBaiduClearing(true);
    try {
      await baiduClearLogin();
      setBaiduLogin(null);
    } catch {} finally {
      setBaiduClearing(false);
    }
  };

  return (
    <PageView title={t("settings.account")} fullPage={false}>
      <PanelSection title={t("settings.tianyi")}>
        <PanelSectionRow>
          <div style={{ fontSize: 12, lineHeight: 1.5 }}>
            {loginLoading
              ? t("settings.checkingLogin")
              : login?.logged_in
                ? t("settings.currentLogin", { name: login.account_name || t("settings.unknownAccount") })
                : t("settings.notSignedIn")}
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={onClearLogin} disabled={clearingLogin || saving || !login?.logged_in}>
            {clearingLogin ? t("settings.clearing") : t("settings.signOutTianyi")}
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title={t("settings.baidu")}>
        <PanelSectionRow>
          <div style={{ fontSize: 12, lineHeight: 1.5 }}>
            {baiduLoading
              ? t("settings.checkingAuth")
              : baiduLogin?.logged_in
                ? t("settings.baiduAuthed", { name: baiduLogin.account_name || t("settings.baiduUser") })
                : t("settings.baiduNone")}
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <div style={{ display: "flex", gap: 8 }}>
            <div style={{ flex: 1 }}>
              <ButtonItem layout="below" onClick={onBaiduAuth} disabled={baiduLoading || baiduLogin?.logged_in}>
                {baiduLoading ? t("settings.checkingAuth") : t("settings.baiduAuth")}
              </ButtonItem>
            </div>
            <div style={{ flex: 1 }}>
              <ButtonItem layout="below" onClick={checkBaidu} disabled={baiduLoading}>
                {t("settings.baiduRefresh")}
              </ButtonItem>
            </div>
          </div>
        </PanelSectionRow>
        {baiduLogin?.logged_in && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={onBaiduClear} disabled={baiduClearing}>
              {baiduClearing ? t("settings.clearing") : t("settings.baiduSignOut")}
            </ButtonItem>
          </PanelSectionRow>
        )}
      </PanelSection>

      <PanelSection title={t("settings.quark")}>
        <PanelSectionRow>
          <div style={{ fontSize: 12, lineHeight: 1.5 }}>
            {providersLoading
              ? t("settings.checkingAuth")
              : providerStatuses.quark?.logged_in
                ? t("settings.quarkAuthed", { name: providerStatuses.quark.account_name || t("settings.quarkUser") })
                : t("settings.quarkNone")}
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <TextField
            label={t("settings.quarkCookieLabel")}
            description={t("settings.quarkCookieHint")}
            bIsPassword
            value={quarkCookieInput}
            disabled={quarkBusy}
            onChange={e => setQuarkCookieInput(e.target.value)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <div style={{ display: "flex", gap: 8 }}>
            <div style={{ flex: 1 }}>
              <ButtonItem layout="below" onClick={onSaveQuark} disabled={quarkBusy}>
                {t("settings.quarkSave")}
              </ButtonItem>
            </div>
            {(providerStatuses.quark?.has_cookie || providerStatuses.quark?.logged_in) && (
              <div style={{ flex: 1 }}>
                <ButtonItem layout="below" onClick={onClearQuark} disabled={quarkBusy}>
                  {t("settings.quarkClear")}
                </ButtonItem>
              </div>
            )}
          </div>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title={t("settings.directAlist")}>
        <PanelSectionRow>
          <div style={{ fontSize: 12, lineHeight: 1.5 }}>
            {providerStatuses.direct?.alist_url
              ? t("settings.directConfigured", { url: providerStatuses.direct.alist_url })
              : t("settings.directPublicOnly")}
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <TextField
            label={t("settings.directUrlLabel")}
            description={t("settings.directUrlHint")}
            value={alistUrlInput}
            disabled={directBusy}
            onChange={e => setAlistUrlInput(e.target.value)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <TextField
            label={t("settings.directTokenLabel")}
            description={t("settings.directTokenHint")}
            bIsPassword
            value={alistTokenInput}
            disabled={directBusy}
            onChange={e => setAlistTokenInput(e.target.value)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <div style={{ display: "flex", gap: 8 }}>
            <div style={{ flex: 1 }}>
              <ButtonItem layout="below" onClick={onSaveDirect} disabled={directBusy}>
                {t("settings.directSave")}
              </ButtonItem>
            </div>
            {providerStatuses.direct?.alist_url && (
              <div style={{ flex: 1 }}>
                <ButtonItem layout="below" onClick={onClearDirect} disabled={directBusy}>
                  {t("settings.directClear")}
                </ButtonItem>
              </div>
            )}
          </div>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title={t("settings.publicProviders")}>
        <PanelSectionRow>
          <div style={{ fontSize: 12, lineHeight: 1.5 }} className="nfd-muted">
            {t("settings.publicProvidersHint")}
          </div>
        </PanelSectionRow>
      </PanelSection>
    </PageView>
  );
}

/* ═══════════════════════════════════════════
   [测试] 下载列表 UI 测试面板 — 用完即删
   删除时可以整个 TestDownloadPanel 函数连同
   SidebarNavigation 里对应的 page 条目一起删
   ═══════════════════════════════════════════ */

function LogViewer() {
  const { t } = useI18n();
  const [log, setLog] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [autoRefresh, setAutoRefresh] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const fetchLog = useCallback(async (silent?: boolean) => {
    if (!silent) setLoading(true); else setRefreshing(true);
    setError("");
    try {
      const r = await readLog({ lines: 300 });
      if (r?.data?.log != null) setLog(r.data.log);
      else setError(r?.message || t("settings.logUnavailable"));
    } catch {
      setError(t("settings.logFail"));
    }
    setLoading(false); setRefreshing(false);
  }, []);

  useEffect(() => { fetchLog(); }, [fetchLog]);

  // 自动刷新
  useEffect(() => {
    if (autoRefresh) {
      timerRef.current = setInterval(() => fetchLog(true), 5000);
    } else {
      if (timerRef.current) { clearInterval(timerRef.current); timerRef.current = null; }
    }
    return () => { if (timerRef.current) clearInterval(timerRef.current); };
  }, [autoRefresh, fetchLog]);

  // 滚动到底部
  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [log]);

  return (
    <PageView title={t("settings.logs")} fullPage={false}
      titleItem={
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          <ToggleField
            label=""
            checked={autoRefresh}
            onChange={(v: boolean) => setAutoRefresh(v)}
            description={autoRefresh ? t("settings.logAuto") : t("settings.logManual")}
          />
          <IconButton icon={IoMdRefresh} onOKActionDescription={t("settings.logRefresh")}
            disabled={refreshing} onClick={() => fetchLog(true)} />
        </div>
      }>
      <PanelSection>
        <PanelSectionRow>
          <div ref={scrollRef} style={{
            maxHeight: "420px", overflowY: "auto",
            background: "rgba(0,0,0,0.3)", borderRadius: 0, padding: 12,
            fontFamily: "monospace", fontSize: 11, lineHeight: 1.5,
            color: "#8b929a", whiteSpace: "pre-wrap", wordBreak: "break-all",
          }}>
            {loading ? t("common.loading") : error ? <span style={{ color: "#e74a2f" }}>{error}</span> : log || t("settings.logEmpty")}
          </div>
        </PanelSectionRow>
      </PanelSection>
    </PageView>
  );
}

function InterfaceSettings({ settings, saving, savePatch }: {
  settings: SettingsData;
  saving: boolean;
  savePatch: (patch: Partial<SettingsData>, toast?: string) => Promise<boolean | void>;
}) {
  const { t } = useI18n();
  const health = useLibraryTabMergeHealth();
  const [apiKey, setApiKey] = useState(settings.sgdb_api_key || "");
  useEffect(() => { setApiKey(settings.sgdb_api_key || ""); }, [settings.sgdb_api_key]);
  const mergeOn = settings.library_tab_merge !== false && !health.tripped;
  const status = health.tripped
    ? t("settings.mergeTripped", { reason: health.reason || health.detail || "patch-error" })
    : mergeOn ? t("settings.mergeOk") : t("settings.mergeOff");
  return (
    <PageView title={t("settings.interface")}>
      <PanelSection title={t("settings.language")}>
        <PanelSectionRow>
          <SelectField
            label={t("settings.languageSelect")}
            selectedOption={settings.ui_language || "auto"}
            rgOptions={[
              { data: "auto", label: t("lang.auto") },
              { data: "zh-CN", label: t("lang.zh") },
              { data: "en", label: t("lang.en") },
            ]}
            onChange={option => { void savePatch({ ui_language: option.data as SettingsData["ui_language"] }); }}
            disabled={saving}
          />
        </PanelSectionRow>
        <PanelSectionRow><div className="nfd-muted">{t("settings.languageHint")}</div></PanelSectionRow>
      </PanelSection>
      <PanelSection title={t("settings.merge")}>
        <PanelSectionRow>
          <ToggleField
            label={t("settings.mergeLabel")}
            description={health.tripped ? status : t("settings.mergeHint")}
            checked={mergeOn}
            onChange={value => { void savePatch({ library_tab_merge: value }); }}
            disabled={saving}
          />
        </PanelSectionRow>
        <PanelSectionRow><div className="nfd-muted">{status}</div></PanelSectionRow>
      </PanelSection>
      <PanelSection title={t("settings.sgdb")}>
        <PanelSectionRow>
          <TextField label={t("settings.sgdbInputLabel")} description={t("settings.sgdbHint")} bIsPassword value={apiKey} disabled={saving} onChange={event => setApiKey(event.target.value)} />
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem disabled={saving} onClick={() => { void savePatch({ sgdb_api_key: apiKey.trim() }, t("settings.saved")); }}>{t("settings.sgdbSave")}</ButtonItem>
        </PanelSectionRow>
      </PanelSection>
      <PanelSection title={t("toolbox.title")}>
        <PanelSectionRow>
          <ButtonItem className="is-primary" onClick={() => Navigation.Navigate(TOOLBOX_ROUTE)}>{t("settings.openToolbox")}</ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    </PageView>
  );
}

export default function SettingsPage() {
  const { t } = useI18n();
  const [activePage, setActivePage] = useState("basic");
  const contentRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (contentRef.current) contentRef.current.scrollTop = 0; }, [activePage]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [settings, setSettings] = useState<SettingsData>(EMPTY_SETTINGS);
  const [mounts, setMounts] = useState<StorageMount[]>([]);
  const [checkingMediaMounts, setCheckingMediaMounts] = useState(false);
  const [buildInfo, setBuildInfo] = useState<BuildInfo | null>(null);

  // 登录态
  const { login, loading: loginLoading } = useLoginState({ validateOnMount: true });
  const [clearingLogin, setClearingLogin] = useState(false);

  // ── 加载设置 ──
  const loadSettings = useCallback(async () => {
    setLoading(true); setLoadError("");
    try {
      const r = await getSettings();
      if (r?.status !== "success" || !r.data) throw new Error(r?.message || "设置加载失败");
      setSettings(current => {
        const next = coalesceSettings(r.data, current);
        import("./syncQueue").then(({ syncTaskQueue }) => syncTaskQueue.syncFromSettings(next)).catch(() => {});
        return next;
      });
    } catch (error) {
      setLoadError(String((error as Error)?.message || error));
    } finally { setLoading(false); }
  }, []);

  // ── 加载挂载点 ──
  const loadMounts = useCallback(async () => {
    setCheckingMediaMounts(true);
    try {
      const r = await listMediaMounts();
      setMounts(r?.data?.mounts ?? []);
    } catch {} finally {
      setCheckingMediaMounts(false);
    }
  }, []);

  const loadBuildInfo = useCallback(async () => {
    try {
      const r = await getBuildInfo({ frontend_version: APP_VERSION, frontend_build_id: FRONTEND_BUILD_ID });
      if (r?.status === "success" && r.data) setBuildInfo(r.data);
    } catch {}
  }, []);

  useEffect(() => { loadSettings(); loadMounts(); void loadBuildInfo(); }, []);

  // ── 保存 ──
  const savePatch = useCallback(async (patch: Partial<SettingsData>, toast?: string): Promise<boolean> => {
    setSaving(true);
    try {
      const r = await saveSettingsApi(patch);
      if (r?.status !== "success" || !r.data) throw new Error(r?.message || "设置保存失败");
      setSettings(current => {
        const next = coalesceSettings({ ...current, ...r.data, ...patch }, current);
        import("./syncQueue").then(({ syncTaskQueue }) => syncTaskQueue.syncFromSettings(next)).catch(() => {});
        return next;
      });
      window.dispatchEvent(new CustomEvent("newfreedeck-settings-changed", { detail: patch }));
      if (toast) toaster.toast({ title: t("settings.saved"), body: toast, duration: 2000 });
      return true;
    } catch (e) {
      console.error("[NewFreedeck] saveSettings failed:", e);
      toaster.toast({ title: t("settings.saveFailed"), body: String((e as Error)?.message || e || t("settings.unknownError")), duration: 3000 });
      return false;
    } finally {
      setSaving(false);
    }
  }, []);

  // ── 内存卡挂载 ──
  const fetchMediaMounts = useCallback(async (): Promise<StorageMount[] | null> => {
    if (checkingMediaMounts) return null;
    setCheckingMediaMounts(true);
    try {
      const r = await listMediaMounts();
      const mounts: StorageMount[] = Array.isArray(r?.data?.mounts) ? r.data.mounts : [];
      return mounts
        .map(m => ({ ...m, path: String(m.path || "").trim() }))
        .filter(m => Boolean(m.path));
    } finally {
      setCheckingMediaMounts(false);
    }
  }, [checkingMediaMounts]);

  const onPickDownloadDir = useCallback(async () => {
    try {
      const selected = await pickFolder(settings.download_path || "/home/deck");
      if (!selected) return;
      await savePatch({ download_path: selected }, t("settings.downloadUpdated", { path: selected }));
    } catch (error) {
      toaster.toast({ title: "DeckHarbor", body: t("settings.pickDownloadFail", { error: String(error) }) });
    }
  }, [savePatch, settings.download_path]);

  const onPickInstallDir = useCallback(async () => {
    try {
      const selected = await pickFolder(settings.install_path || settings.download_path || "/home/deck");
      if (!selected) return;
      await savePatch({ install_path: selected }, t("settings.installUpdated", { path: selected }));
    } catch (error) {
      toaster.toast({ title: "DeckHarbor", body: t("settings.pickInstallFail", { error: String(error) }) });
    }
  }, [savePatch, settings.download_path, settings.install_path]);

  const onUseDownloadDirFromMedia = useCallback(async () => {
    try {
      const mounts = await fetchMediaMounts();
      if (!mounts) return;
      const m = pickRemovableMount(mounts);
      if (!m) {
        toaster.toast({ title: "DeckHarbor", body: t("settings.mediaMissing") });
        return;
      }
      const target = `${String(m.path || "").trim()}/Game`;
      await savePatch({ download_path: target }, t("settings.downloadUpdated", { path: target }));
    } catch (error) {
      toaster.toast({ title: "DeckHarbor", body: t("settings.mediaFail", { error: String(error) }) });
    }
  }, [fetchMediaMounts, savePatch]);

  const onUseInstallDirFromMedia = useCallback(async () => {
    try {
      const mounts = await fetchMediaMounts();
      if (!mounts) return;
      const m = pickRemovableMount(mounts);
      if (!m) {
        toaster.toast({ title: "DeckHarbor", body: t("settings.mediaMissing") });
        return;
      }
      const target = `${String(m.path || "").trim()}/Game`;
      await savePatch({ install_path: target }, t("settings.installUpdated", { path: target }));
    } catch (error) {
      toaster.toast({ title: "DeckHarbor", body: t("settings.mediaFail", { error: String(error) }) });
    }
  }, [fetchMediaMounts, savePatch]);

  // ── 清除登录态 ──
  const onClearLogin = useCallback(async () => {
    setClearingLogin(true);
    try {
      const r = await clearLogin();
      if (r?.data) setLoginState(r.data);
    } catch {} finally {
      setClearingLogin(false);
    }
  }, []);

  // ── 模拟器刷新 key ──
  const [emuRefreshKey, setEmuRefreshKey] = useState(0);

  if (loading || loadError) {
    return <PageShell><PageHeader title={t("settings.title")} /><div className="nfd-content">
      <div role={loadError ? "alert" : "status"} className={loadError ? "nfd-message is-error" : "nfd-message"}>{loadError || t("settings.loading")}</div>
      {loadError && <ButtonItem onClick={() => void loadSettings()}>{t("settings.reload")}</ButtonItem>}
    </div></PageShell>;
  }

  const s = settings;

  const pages = [
    { id: "basic", title: t("settings.basic"), content: <BasicSettings settings={s} saving={saving} mounts={mounts} checkingMediaMounts={checkingMediaMounts}
        onPickDownloadDir={onPickDownloadDir} onUseDownloadDirFromMedia={onUseDownloadDirFromMedia}
        onPickInstallDir={onPickInstallDir} onUseInstallDirFromMedia={onUseInstallDirFromMedia} savePatch={savePatch} /> },
    { id: "interface", title: t("settings.interface"), content: <InterfaceSettings settings={s} saving={saving} savePatch={savePatch} /> },
    { id: "runtime", title: t("settings.runtime"), content: <RuntimeSettings settings={s} saving={saving} savePatch={savePatch} /> },
    { id: "emulators", title: t("settings.emulators"), content: <EmulatorWorkspace /> },
    { id: "account", title: t("settings.account"), content: <AccountSettings login={login} loginLoading={loginLoading} clearingLogin={clearingLogin} onClearLogin={onClearLogin} saving={saving} /> },
    { id: "cloud", title: t("settings.cloud"), content: <CloudSaveSettings settings={s} saving={saving} savePatch={savePatch} /> },
    { id: "logs", title: t("settings.logs"), content: <LogViewer /> },
    { id: "about", title: t("settings.about"), content: <AboutBuildSettings buildInfo={buildInfo} onRefresh={loadBuildInfo} /> },
  ];
  return <PageShell>
    <PageHeader title={t("settings.title")} subtitle={t("settings.subtitle")} actions={<ButtonItem onClick={() => Navigation.Navigate(MY_LIBRARY_ROUTE)}>{t("settings.myGames")}</ButtonItem>} />
    {buildInfo?.mixed_build && (
      <div role="alert" className="nfd-message is-error" style={{ margin: "0 0 12px" }}>
        {t("about.mixedWarning", { reasons: (buildInfo.mismatch_reasons || []).join("; ") || "version mismatch" })}
      </div>
    )}
    <div className="nfd-settings-body">
      <Focusable flow-children="column" role="navigation" className="nfd-settings-nav" aria-label={t("settings.nav")}>{pages.map(page => <ButtonItem key={page.id} className={activePage === page.id ? "is-active" : ""} onClick={() => setActivePage(page.id)}>{page.title}</ButtonItem>)}</Focusable>
      <div ref={contentRef} className="nfd-settings-content" role="region" aria-label={pages.find(page => page.id === activePage)?.title}>{pages.find(page => page.id === activePage)?.content}</div>
    </div>
  </PageShell>;
}

/* ── 云存档组件 ─────────────────────── */

function formatDate(ts: string): string {
  if (!ts) return "";
  try {
    const d = new Date(ts);
    if (isNaN(d.getTime())) return ts.slice(0, 16);
    return d.toLocaleString();
  } catch {
    return ts.slice(0, 16);
  }
}

function CloudSaveSettings({ settings, saving, savePatch }: {
  settings: SettingsData;
  saving: boolean;
  savePatch: (patch: Partial<SettingsData>, toast?: string) => Promise<boolean>;
}) {
  const { t } = useI18n();
  const [history, setHistory] = useState<CloudSaveRecord[]>([]);
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const [autoUpload, setAutoUpload] = useState(Boolean(settings.cloud_save_auto_upload));
  const [launchCheck, setLaunchCheck] = useState(settings.cloud_save_sync_on_launch !== false);
  const [installRestore, setInstallRestore] = useState(Boolean(settings.cloud_save_auto_restore_on_install));

  useEffect(() => {
    setAutoUpload(Boolean(settings.cloud_save_auto_upload));
    setLaunchCheck(settings.cloud_save_sync_on_launch !== false);
    setInstallRestore(Boolean(settings.cloud_save_auto_restore_on_install));
    import("./syncQueue").then(({ syncTaskQueue }) => {
      syncTaskQueue.syncFromSettings(settings);
    }).catch(() => {});
  }, [
    settings.cloud_save_auto_upload,
    settings.cloud_save_sync_on_launch,
    settings.cloud_save_auto_restore_on_install,
  ]);

  const loadHistory = useCallback(async () => {
    try {
      const r = await cloudSaveHistory();
      setHistory(r?.data?.records ?? []);
    } catch {} finally {
      setHistoryLoaded(true);
    }
  }, []);

  useEffect(() => { loadHistory(); }, [loadHistory]);

  const onToggleCloudFlag = async (
    key: "cloud_save_auto_upload" | "cloud_save_sync_on_launch" | "cloud_save_auto_restore_on_install",
    nextVal: boolean,
    prevVal: boolean,
    setter: (v: boolean) => void,
  ) => {
    setter(nextVal);
    const ok = await savePatch({ [key]: nextVal } as Partial<SettingsData>);
    if (!ok) {
      setter(prevVal);
      return;
    }
    toaster.toast({
      title: t("settings.cloud"),
      body: nextVal ? t("settings.cloudOn") : t("settings.cloudOff"),
      duration: 2000,
    });
  };

  return (
    <PageView title={t("settings.cloud")} fullPage={false}>
      <PanelSection title={t("settings.cloudAutoSection")}>
        <PanelSectionRow>
          <ToggleField
            label={t("settings.cloudAuto")}
            description={t("settings.cloudAutoHint")}
            checked={autoUpload}
            onChange={v => void onToggleCloudFlag("cloud_save_auto_upload", v, autoUpload, setAutoUpload)}
            disabled={saving}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label={t("settings.cloudLaunchCheck")}
            description={t("settings.cloudLaunchCheckHint")}
            checked={launchCheck}
            onChange={v => void onToggleCloudFlag("cloud_save_sync_on_launch", v, launchCheck, setLaunchCheck)}
            disabled={saving}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label={t("settings.cloudInstallRestore")}
            description={t("settings.cloudInstallRestoreHint")}
            checked={installRestore}
            onChange={v => void onToggleCloudFlag("cloud_save_auto_restore_on_install", v, installRestore, setInstallRestore)}
            disabled={saving}
          />
        </PanelSectionRow>
      </PanelSection>

      <CloudSyncWorkspace onSynced={() => void loadHistory()} />

      <PanelSection title={t("settings.cloudHistory")}>
        {!historyLoaded ? (
          <PanelSectionRow>
            <div style={{ color: "#8b929a", fontSize: 12 }}>{t("settings.historyLoading")}</div>
          </PanelSectionRow>
        ) : history.length === 0 ? (
          <PanelSectionRow>
            <div style={{ color: "#8b929a", fontSize: 12 }}>{t("settings.noHistory")}</div>
          </PanelSectionRow>
        ) : (
          history.map(record => (
            <PanelSectionRow key={record.id}>
              <div style={{ display: "flex", justifyContent: "space-between", width: "100%", alignItems: "center" }}>
                <span style={{ fontSize: 12, flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {record.file_name}
                </span>
                <span style={{
                  fontSize: 11,
                  color: record.direction === "upload" ? "#6fb7ff" : "#5a5",
                  margin: "0 12px",
                  whiteSpace: "nowrap",
                }}>
                  {record.direction === "upload" ? t("settings.uploadArrow") : t("settings.downloadArrow")}
                </span>
                <span style={{ fontSize: 11, color: "#8b929a", whiteSpace: "nowrap" }}>
                  {formatDate(record.timestamp)}
                </span>
              </div>
            </PanelSectionRow>
          ))
        )}
      </PanelSection>
    </PageView>
  );
}

function AboutBuildSettings({ buildInfo, onRefresh }: { buildInfo: BuildInfo | null; onRefresh: () => Promise<void> }) {
  const { t } = useI18n();
  return (
    <PageView title={t("settings.about")} fullPage={false}>
      <PanelSection title="DeckHarbor">
        <PanelSectionRow>
          <div style={{ fontSize: 13, lineHeight: 1.7 }}>
            <div>{t("about.frontendBuild", { version: buildInfo?.frontend_version || APP_VERSION, build: buildInfo?.frontend_build_id || FRONTEND_BUILD_ID })}</div>
            <div>{t("about.backendBuild", { version: buildInfo?.backend_version || APP_VERSION, build: buildInfo?.backend_build_id || "-" })}</div>
            {!!buildInfo?.git_commit && <div>{t("about.gitCommit", { commit: buildInfo.git_commit })}</div>}
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <div className={buildInfo?.mixed_build ? "nfd-message is-error" : "nfd-muted"}>
            {buildInfo?.mixed_build
              ? t("about.mixedWarning", { reasons: (buildInfo.mismatch_reasons || []).join("; ") || "version mismatch" })
              : t("about.buildConsistent")}
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem onClick={() => void onRefresh()}>{t("common.refresh")}</ButtonItem>
        </PanelSectionRow>
      </PanelSection>
    </PageView>
  );
}
