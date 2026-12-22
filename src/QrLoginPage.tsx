import { ActionButton as ButtonItem, Section as PanelSection, Row as PanelSectionRow, PageShell, PageHeader } from "./ui";
/* ═══════════════════════════════════════════
   NewFreedeck — QR 登录页面 (串行轮询 + 失败上限 + 卸载清理) (U14)
   ═══════════════════════════════════════════ */

import {
  Navigation,
  Router,
  SteamSpinner,
} from "@decky/ui";
import { useReducer, useEffect, useRef, useCallback } from "react";
import { qrStart, qrStatus, qrStop } from "./api";
import { setLoginState } from "./loginState";
import { HOME_ROUTE } from "./routes";
import { useI18n } from "./i18n";

export const QR_POLL_INTERVAL_MS = 1600;
export const QR_MAX_CONSECUTIVE_ERRORS = 4;

// ── 状态机 ──────────────────────────────

type QrStage = "init" | "running" | "completed" | "failed";

type QrState = {
  stage: QrStage;
  message: string;
  qrDataUrl: string;
  sessionId: string;
  mounted: boolean;
};

type QrAction =
  | { type: "RESET" }
  | { type: "RUNNING"; sessionId: string; message: string; qrDataUrl: string }
  | { type: "POLL_MSG"; message: string }
  | { type: "COMPLETED"; message: string }
  | { type: "FAILED"; message: string }
  | { type: "UNMOUNT" };

function qrReducer(state: QrState, action: QrAction): QrState {
  switch (action.type) {
    case "RESET":
      return { stage: "init", message: "", qrDataUrl: "", sessionId: "", mounted: true };
    case "RUNNING":
      return { ...state, stage: "running", sessionId: action.sessionId, message: action.message, qrDataUrl: action.qrDataUrl };
    case "POLL_MSG":
      return { ...state, message: action.message };
    case "COMPLETED":
      return { ...state, stage: "completed", message: action.message };
    case "FAILED":
      return { ...state, stage: "failed", message: action.message };
    case "UNMOUNT":
      return { ...state, mounted: false };
    default:
      return state;
  }
}

export interface QrPollerDependencies {
  qrStart: typeof qrStart;
  qrStatus: typeof qrStatus;
  qrStop: typeof qrStop;
  onLoginSuccess: (account: string, message: string) => void;
  onNavigateHome: () => void;
}

/** 可测试的串行 QR 登录轮询控制器：无并发重叠、连续错误收敛重试、卸载彻底中止计时器与跳转 */
export function createQrLoginController(
  dispatch: (action: QrAction) => void,
  deps: QrPollerDependencies,
) {
  let pollTimer: ReturnType<typeof setTimeout> | null = null;
  let navTimer: ReturnType<typeof setTimeout> | null = null;
  let sessionId = "";
  let nonce = 0;
  let unmounted = false;
  let inFlight = false;
  let consecutiveErrors = 0;

  const clearTimers = () => {
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
    if (navTimer !== null) {
      clearTimeout(navTimer);
      navTimer = null;
    }
  };

  const schedulePoll = (expectedNonce: number, delayMs: number) => {
    if (unmounted || expectedNonce !== nonce || !sessionId) return;
    if (pollTimer !== null) clearTimeout(pollTimer);
    pollTimer = setTimeout(() => {
      pollTimer = null;
      void pollOnce(expectedNonce);
    }, delayMs);
  };

  const pollOnce = async (expectedNonce: number) => {
    if (unmounted || expectedNonce !== nonce || !sessionId || inFlight) return;
    inFlight = true;
    try {
      const r = await deps.qrStatus(sessionId);
      if (unmounted || expectedNonce !== nonce) return;
      if (r?.status === "error" || !r?.data) {
        consecutiveErrors += 1;
        if (consecutiveErrors >= QR_MAX_CONSECUTIVE_ERRORS) {
          dispatch({ type: "FAILED", message: r?.message || "状态查询连续失败，请点击重试" });
          return;
        }
        schedulePoll(expectedNonce, QR_POLL_INTERVAL_MS);
        return;
      }
      consecutiveErrors = 0;
      const d = r.data;
      if (d.stage === "completed") {
        deps.onLoginSuccess(d.user_account || "", d.message || "ok");
        dispatch({ type: "COMPLETED", message: d.message || "" });
        navTimer = setTimeout(() => {
          navTimer = null;
          if (!unmounted && expectedNonce === nonce) deps.onNavigateHome();
        }, 1200);
        return;
      }
      if (d.stage === "failed" || d.stage === "stopped") {
        dispatch({ type: "FAILED", message: d.message || "登录失败" });
        return;
      }
      dispatch({ type: "POLL_MSG", message: d.message || "" });
      schedulePoll(expectedNonce, QR_POLL_INTERVAL_MS);
    } catch (e: any) {
      if (unmounted || expectedNonce !== nonce) return;
      consecutiveErrors += 1;
      if (consecutiveErrors >= QR_MAX_CONSECUTIVE_ERRORS) {
        dispatch({ type: "FAILED", message: e?.message ? `网络异常：${String(e.message)}` : "轮询连续失败，请点击重试" });
        return;
      }
      schedulePoll(expectedNonce, QR_POLL_INTERVAL_MS);
    } finally {
      inFlight = false;
    }
  };

  const start = async () => {
    const prevSid = sessionId;
    const myNonce = ++nonce;
    clearTimers();
    sessionId = "";
    consecutiveErrors = 0;
    inFlight = false;
    if (prevSid) {
      void deps.qrStop(prevSid).catch(() => {});
    }
    dispatch({ type: "RESET" });
    try {
      const r = await deps.qrStart();
      if (unmounted || myNonce !== nonce) return;
      if (r?.status !== "success" || !r.data) {
        dispatch({ type: "FAILED", message: r?.message || "启动失败" });
        return;
      }
      if (r.data.stage === "completed") {
        deps.onLoginSuccess(r.data.user_account || "", r.data.message || "ok");
        dispatch({ type: "COMPLETED", message: r.data.message || "已登录" });
        navTimer = setTimeout(() => {
          navTimer = null;
          if (!unmounted && myNonce === nonce) deps.onNavigateHome();
        }, 1200);
        return;
      }
      if (!r.data.session_id) {
        dispatch({ type: "FAILED", message: r?.message || r.data.message || "启动失败" });
        return;
      }
      sessionId = r.data.session_id;
      dispatch({
        type: "RUNNING",
        sessionId,
        message: r.data.message || "",
        qrDataUrl: r.data.qr_data_url || "",
      });
      schedulePoll(myNonce, 200);
    } catch (e: any) {
      if (!unmounted && myNonce === nonce) {
        dispatch({ type: "FAILED", message: String(e?.message || e) });
      }
    }
  };

  const destroy = () => {
    unmounted = true;
    nonce += 1;
    clearTimers();
    if (sessionId) {
      const sid = sessionId;
      sessionId = "";
      void deps.qrStop(sid).catch(() => {});
    }
    dispatch({ type: "UNMOUNT" });
  };

  return { start, destroy };
}

// ── 组件 ────────────────────────────────

export default function QrLoginPage() {
  const { t } = useI18n();
  return <PageShell><PageHeader title={t("qr.title")} /><div className="nfd-content"><QrLoginContent /></div></PageShell>;
}

function QrLoginContent() {
  const { t } = useI18n();
  const [state, dispatch] = useReducer(qrReducer, {
    stage: "init", message: "", qrDataUrl: "", sessionId: "", mounted: true,
  });
  const controllerRef = useRef<ReturnType<typeof createQrLoginController> | null>(null);

  if (!controllerRef.current) {
    controllerRef.current = createQrLoginController(dispatch, {
      qrStart,
      qrStatus,
      qrStop,
      onLoginSuccess: (account, message) => {
        setLoginState({ logged_in: true, account_name: account, message });
      },
      onNavigateHome: () => {
        try { Navigation.Navigate(HOME_ROUTE); } catch {}
      },
    });
  }

  const doStart = useCallback(() => {
    void controllerRef.current?.start();
  }, []);

  useEffect(() => {
    try { Router.CloseSideMenus?.(); } catch {}
    const ctrl = controllerRef.current!;
    void ctrl.start();
    return () => {
      ctrl.destroy();
    };
  }, []);

  // ── 渲染 ──────────────────────────────

  if (state.stage === "failed") return (
    <div style={{ paddingTop: 40 }}>
      <PanelSection title={t("qr.failTitle")}>
        <PanelSectionRow><div role="alert" style={{ color: "#ff9e9e", fontSize: 13, padding: "10px 0" }}>{state.message}</div></PanelSectionRow>
        <PanelSectionRow><ButtonItem onClick={doStart}>{t("common.retry")}</ButtonItem></PanelSectionRow>
      </PanelSection>
    </div>
  );

  if (state.stage === "completed") return (
    <div style={{ paddingTop: 40 }}>
      <PanelSection title={t("qr.successTitle")}>
        <PanelSectionRow><div role="status" style={{ color: "#59bf40", fontSize: 14, padding: "10px 0" }}>{t("qr.successRedirect")}</div></PanelSectionRow>
      </PanelSection>
    </div>
  );

  if (state.stage === "init") return (
    <div style={{ height: "100%", display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", paddingTop: 40 }}>
      <SteamSpinner style={{ width: 40, height: 40 }} />
      <div style={{ color: "#8b929a", fontSize: 13, marginTop: 12 }}>{t("qr.connecting")}</div>
    </div>
  );

  return (
    <div style={{ height: "100%", display: "flex", flexDirection: "column", paddingTop: 40 }}>
      <div style={{ flex: 1, display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "center", gap: 24, padding: 16 }}>
        <div style={{ flex: "0 0 auto" }}>
          {state.qrDataUrl
            ? <img src={state.qrDataUrl} alt="QR" style={{ width: "min(56vw, 260px)", aspectRatio: "1", borderRadius: 16, background: "#fff" }} />
            : <SteamSpinner style={{ width: 40, height: 40 }} />}
        </div>
        <div style={{ flex: "1 1 200px", maxWidth: 320 }}>
          <div style={{ fontSize: 22, fontWeight: 500, marginBottom: 6, color: "#fff" }}>{t("qr.scanTitle")}</div>
          <div style={{ fontSize: 13, color: "#8b929a", marginBottom: 6 }}>{t("qr.scanHint")}</div>
          <div style={{ fontSize: 15, color: state.message ? "#f6c26b" : "transparent", marginBottom: 8, minHeight: 20 }}>{state.message || "\u00A0"}</div>
          <ButtonItem onClick={doStart}>{t("common.refresh")}</ButtonItem>
        </div>
      </div>
    </div>
  );
}
