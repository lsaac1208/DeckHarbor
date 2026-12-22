import {
  deriveTaskPhase,
  deriveTaskProgress,
  downloadFailed,
  downloadSucceeded,
  getConnectionHealth,
  getEngineHealthState,
  taskStatusSummary,
} from "../downloadState";
/* ═══════════════════════════════════════════
   NewFreedeck — 下载进度条（首页置顶）
   ═══════════════════════════════════════════ */

import { ConfirmModal, Focusable, showModal } from "@decky/ui";
import type { DownloadTask } from "../api";
import { getDownloadPoller } from "../downloadPoller";
import { ActionButton } from "../ui";

interface DownloadBarProps {
  task: DownloadTask;
  coverUrl: string;
  onCancel: () => void;
  onFocus: () => void;
  onPrimary?: () => void;
}

export function DownloadBar({ task, coverUrl, onCancel, onFocus, onPrimary }: DownloadBarProps) {
  const phase = deriveTaskPhase(task);
  const isExtracting = phase === "extracting" || task.extract_status === "running";
  const isVerifying = phase === "verifying";
  const isImporting =
    phase === "importing"
    || phase === "awaiting_steam_sync"
    || phase === "awaiting_verification";
  const isConfigFailed = task.import_status === "config_failed";
  const isPaused = phase === "paused";
  const isDone = downloadSucceeded(task);
  const isFailed = downloadFailed(task);
  const progressInfo = deriveTaskProgress(task);
  const pct = Math.min(100, Math.max(0, progressInfo.percent));
  const connHealth = getConnectionHealth();
  const engineHealth = getEngineHealthState();
  const name = task.game_title || task.file_name || "";
  const ringColor = isFailed || isConfigFailed
    ? "#c44"
    : isDone
      ? "#5a5"
      : isExtracting || isVerifying || isPaused
        ? "#f5a623"
        : isImporting
          ? "#67c1f5"
          : "#fff";
  const radius = 21;
  const circumference = 2 * Math.PI * radius;
  const baseSummary = taskStatusSummary(task, formatSpeed);
  const healthSuffix = connHealth.status === "connection_lost"
    ? " · 连接中断待对账"
    : engineHealth.status === "disconnected"
      ? " · 引擎重连中"
      : "";

  const poller = getDownloadPoller();
  const primaryLabel = isPaused
    ? "继续"
    : isFailed
      ? "重试"
      : phase === "downloading"
        ? "暂停"
        : "";
  const handlePrimary = () => {
    if (onPrimary) {
      onPrimary();
      return;
    }
    if (isPaused || task.extract_status === "failed" || task.import_status === "failed") {
      void poller.resumeTask(task.task_id);
    } else if (isFailed) {
      void poller.retryTask(task.task_id);
    } else if (phase === "downloading") {
      void poller.pauseTask(task.task_id);
    }
  };
  const handleConfirmCancel = () => {
    if (isDone || isFailed) {
      onCancel();
      return;
    }
    const close = showModal(
      <ConfirmModal
        strTitle="取消下载"
        strDescription={`确定取消「${name}」的任务吗？已下载分片与本地缓存不会误删。`}
        strOKButtonText="确认取消"
        strCancelButtonText="继续保留"
        onOK={() => {
          onCancel();
          close.Close();
        }}
        onCancel={() => close.Close()}
      />,
    );
  };

  return (
    <div style={{ padding: "8px 16px 4px", overflow: "visible" }}>
      <style>{CSS}</style>
      <div className="nf-dlbar-shell">
        <Focusable
          className="nf-dlbar-focus"
          onFocus={onFocus}
          onOKButton={primaryLabel ? handlePrimary : undefined}
          onOKActionDescription={primaryLabel || undefined}
          onSecondaryButton={handleConfirmCancel}
          onSecondaryActionDescription={isDone || isFailed ? "移除" : "取消任务"}
          style={{
            display: "flex", alignItems: "center", gap: 14,
            padding: "10px 12px", borderRadius: 0,
            background: "rgba(54,159,244,0.12)",
            border: "1px solid rgba(54,159,244,0.3)", cursor: "pointer",
            width: "100%", boxSizing: "border-box",
          } as any}
        >
          {/* 左侧：封面 + 与阶段百分比同步的环形进度条 */}
          <div className="nf-dlbar-cover-wrap">
            {coverUrl ? (
              <img src={coverUrl} className="nf-dlbar-cover-img" alt="" />
            ) : (
              <div className="nf-dlbar-cover-fb">{name.charAt(0) || "?"}</div>
            )}
            <svg className="nf-dlbar-ring" viewBox="0 0 48 48">
              <circle cx="24" cy="24" r={radius} fill="none"
                stroke="rgba(255,255,255,0.15)" strokeWidth="3" />
              <circle cx="24" cy="24" r={radius} fill="none"
                stroke={ringColor} strokeWidth="3" strokeLinecap="round"
                strokeDasharray={`${pct * circumference / 100} ${circumference}`}
                transform="rotate(-90 24 24)"
                style={{ transition: "stroke-dasharray 300ms ease" }}
              />
            </svg>
          </div>

          {/* 右侧上：名称，右下：阶段进度与速度 */}
          <div style={{ flex: 1, minWidth: 0 }}>
            <div className="nf-dlbar-name">{name || "下载中..."}</div>
            <div className="nf-dlbar-info">
              {`${baseSummary}${healthSuffix}`}
            </div>
          </div>
        </Focusable>
        <div className="nf-dlbar-actions">
          {primaryLabel && (
            <ActionButton onClick={handlePrimary}>
              {`A · ${primaryLabel}`}
            </ActionButton>
          )}
          <ActionButton onClick={handleConfirmCancel}>
            {isDone || isFailed ? "X · 移除" : "X · 取消"}
          </ActionButton>
        </div>
      </div>
    </div>
  );
}

function formatSpeed(bps: number): string {
  if (bps < 1024) return `${bps} B/s`;
  if (bps < 1048576) return `${(bps / 1024).toFixed(1)} KB/s`;
  return `${(bps / 1048576).toFixed(1)} MB/s`;
}

const CSS = `
.nf-dlbar-shell{display:flex;flex-direction:column;gap:6px}
.nf-dlbar-actions{display:flex;gap:8px}
.nf-dlbar-cover-wrap{position:relative;width:48px;height:48px;flex-shrink:0;border-radius:0;overflow:hidden;background:rgba(255,255,255,0.05)}
.nf-dlbar-cover-img{width:100%;height:100%;object-fit:cover}
.nf-dlbar-cover-fb{width:100%;height:100%;display:flex;align-items:center;justify-content:center;font-size:20px;color:rgba(255,255,255,0.25)}
.nf-dlbar-ring{position:absolute;inset:-4px;width:56px;height:56px;pointer-events:none}
.nf-dlbar-name{font-size:14px;font-weight:600;color:#f4f8fc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.nf-dlbar-info{font-size:12px;color:#8b929a;margin-top:2px}
`;
