import { ActionButton, ActionGrid } from "../ui";
import {
  deriveTaskPhase,
  deriveTaskProgress,
  downloadFailed,
  downloadSucceeded,
  getConnectionHealth,
  getEngineHealthState,
  sortTasksByPriority,
  summarizeDownloadQueue,
  taskStatusSummary,
} from "../downloadState";
/* ═══════════════════════════════════════════
   NewFreedeck — 下载堆叠组件（优先级排序 + 触控/手柄并重 + 最近已安装）
   ═══════════════════════════════════════════ */

import { Focusable, showModal, ConfirmModal, TextField } from "@decky/ui";
import { useEffect, useState } from "react";
import type { DownloadTask } from "../api";
import { formatDownloadErrorMessage } from "../api";
import { getDownloadPoller } from "../downloadPoller";
import {
  dismissRecentInstalled,
  getRecentInstalled,
  onRecentInstalledChange,
  type RecentInstalledItem,
} from "../downloadStore";
import { formatByteSize } from "../installPreflight";
import { useI18n } from "../i18n";

interface DownloadStackProps {
  tasks: DownloadTask[];
}

const RECT_W = 60, RECT_H = 90, STROKE_W = 2.5, GAP = 4;
const RING_W = RECT_W + GAP * 2, RING_H = RECT_H + GAP * 2;
const PERIMETER = 2 * (RING_W + RING_H);
const SVG_W = RING_W + STROKE_W * 2, SVG_H = RING_H + STROKE_W * 2;

export function DownloadStack({ tasks }: DownloadStackProps) {
  const { locale } = useI18n();
  const isEn = locale === "en";
  const [expanded, setExpanded] = useState(false);
  const [recentInstalled, setRecentInstalled] = useState<RecentInstalledItem[]>(getRecentInstalled);
  useEffect(() => onRecentInstalledChange(setRecentInstalled), []);

  const connHealth = getConnectionHealth();
  const engineHealth = getEngineHealthState();
  const hasTasks = tasks.length > 0;
  const hasHealthIssue = connHealth.status === "connection_lost" || engineHealth.status === "disconnected";
  if (!hasTasks && !hasHealthIssue && !recentInstalled.length) return null;

  const sorted = sortTasksByPriority(tasks);
  const summary = summarizeDownloadQueue(sorted);
  const visible = expanded ? sorted : sorted.slice(0, 1);
  const summaryParts: string[] = [];
  if (summary.needsActionCount > 0) {
    summaryParts.push(isEn ? `${summary.needsActionCount} need attention` : `${summary.needsActionCount} 项异常/待处理`);
  }
  if (summary.activeCount > 0) {
    const speedPart = summary.totalSpeedBps > 0 ? ` · ${formatSpeed(summary.totalSpeedBps)}` : "";
    summaryParts.push(isEn ? `${summary.activeCount} active${speedPart}` : `${summary.activeCount} 项进行中${speedPart}`);
  }
  if (summary.pausedCount > 0) {
    summaryParts.push(isEn ? `${summary.pausedCount} paused` : `${summary.pausedCount} 项已暂停`);
  }

  return <div className="nfd-downloads">
    <style>{CSS}</style>
    {(hasTasks || hasHealthIssue) && (
      <>
        <h3>{isEn ? "Download & Install Tasks" : "下载与安装任务"}</h3>
        {connHealth.status === "connection_lost" && (
          <div className="nf-health-banner nf-health-warn" role="status">
            {isEn
              ? "Connection lost: background tasks remain queued and will reconcile automatically."
              : "连接中断：后台任务状态待确认，正在限速重连（不会将后台任务误标为失败）"}
          </div>
        )}
        {engineHealth.status === "disconnected" && (
          <div className="nf-health-banner nf-health-warn" role="status">
            {engineHealth.last_error || (isEn ? "Download engine reconnecting..." : "下载引擎健康异常：正在重试连接 aria2 引擎")}
          </div>
        )}
        {!expanded && sorted.length > 1 && (
          <div className="nf-queue-summary" role="status">
            <span>{summaryParts.join(" · ") || (isEn ? `${sorted.length} tasks` : `共 ${sorted.length} 个任务`)}</span>
            <span className="nfd-muted">{isEn ? "Urgent tasks shown first" : "优先显示最需处理任务"}</span>
          </div>
        )}
        {visible.map(task => <DownloadCard key={task.task_id} task={task} isEn={isEn} />)}
        {sorted.length > 1 && (
          <ActionButton onClick={() => setExpanded(value => !value)}>
            {expanded
              ? (isEn ? "Collapse task list" : "收起任务列表")
              : (isEn ? `Show all ${sorted.length} tasks` : `查看全部 ${sorted.length} 个任务`)}
          </ActionButton>
        )}
      </>
    )}

    {recentInstalled.length > 0 && (
      <div className="nf-recent-installed">
        <div className="nf-recent-header">
          <h4>{isEn ? "Recently Installed" : "最近已安装"}</h4>
          <span className="nfd-muted">{isEn ? "Dismissing only clears history" : "移除记录不会卸载游戏"}</span>
        </div>
        {recentInstalled.slice(0, 4).map(entry => {
          const entryKey = entry.task_id || entry.game_id;
          return (
            <div key={entryKey} className="nf-recent-row">
              <div className="nf-recent-info">
                <div className="nf-recent-title">{entry.game_title}</div>
                <div className="nf-recent-meta">
                  {entry.verified_playable === false
                    ? (isEn ? "Shortcut added · verify launch" : "快捷方式已建 · 待校验可玩性")
                    : (isEn ? "Added to Steam" : "已导入 Steam")}
                </div>
              </div>
              <ActionButton onClick={() => dismissRecentInstalled(entryKey)}>
                {isEn ? "Dismiss" : "移除记录"}
              </ActionButton>
            </div>
          );
        })}
      </div>
    )}
  </div>;
}

/* ── 单张下载卡片（含 Focusable + 触控按钮）─────────── */

function DownloadCard({ task, isEn }: { task: DownloadTask; isEn: boolean }) {
  const [showSwitchSource, setShowSwitchSource] = useState(false);
  const [newShareUrl, setNewShareUrl] = useState("");
  const [newAccessCode, setNewAccessCode] = useState("");
  const [busyAction, setBusyAction] = useState(false);

  const phase = deriveTaskPhase(task);
  const isExtracting = phase === "extracting" || task.extract_status === "running" || task.extract_status === "queued";
  const isVerifying = phase === "verifying";
  const isImporting = phase === "importing" || phase === "awaiting_steam_sync" || phase === "awaiting_verification";
  const isConfigFailed = task.import_status === "config_failed";
  const isImportDone = task.import_status === "complete";
  const isPaused = phase === "paused";
  const isFailed = downloadFailed(task);
  const canRetryInstall = isFailed && task.status === "complete" && (task.extract_status === "failed" || task.import_status === "failed");
  const isDone = downloadSucceeded(task);
  const isRunning = !isPaused && !isFailed && !isDone && phase !== "awaiting_verification";

  const progressInfo = deriveTaskProgress(task);
  const pct = Math.min(100, Math.max(0, progressInfo.percent));
  const name = task.game_title || task.file_name || "";
  const cover = (task as any).cover_url || "";
  const allowed = new Set(task.allowed_actions || []);
  const stagingBytes = Number(task.staging_bytes || 0);

  const borderColor = isFailed || isConfigFailed
    ? "#c44"
    : isDone
      ? "#5a5"
      : isPaused || isExtracting || isVerifying
        ? "#f5a623"
        : isImporting
          ? "#67c1f5"
          : "#369ff4";
  const dashOffset = PERIMETER * (1 - pct / 100);
  const poller = getDownloadPoller();

  const handleA = () => {
    if (isPaused || canRetryInstall || allowed.has("retry_extract")) {
      void poller.resumeTask(task.task_id);
    } else if (allowed.has("retry_download") || allowed.has("retry") || task.status === "failed") {
      void poller.retryTask(task.task_id);
    } else if (allowed.has("reconcile_steam") || allowed.has("retry_import")) {
      void poller.reconcileImport(task.task_id);
    } else if (isRunning && !isExtracting) {
      void poller.pauseTask(task.task_id);
    }
  };

  const handleX = () => {
    if (isDone || isFailed) {
      void poller.cancelTask(task.task_id);
    } else {
      const close = showModal(
        <ConfirmModal
          strTitle={isEn ? "Cancel Task" : "取消下载"}
          strDescription={isEn ? `Cancel task for "${name}"? Downloaded files are kept.` : `确定取消 "${name}" 的下载吗？\n已下载的文件会保留。`}
          strOKButtonText={isEn ? "Cancel Task" : "取消下载"}
          strCancelButtonText={isEn ? "Keep" : "继续下载"}
          onOK={() => {
            void poller.cancelTask(task.task_id);
            close.Close();
          }}
          onCancel={() => close.Close()}
        />,
      );
    }
  };

  const handleCleanupIncomplete = async () => {
    const preview = await poller.previewCleanupFiles(task.task_id);
    if (!preview) return;
    const files = preview.files || [];
    const skipped = preview.skipped_details || [];
    const totalBytes = Number(preview.total_bytes || 0);
    const sampleNames = files.slice(0, 4).map(f => f.path.split("/").pop() || f.path).join("、");
    const modal = showModal(
      <ConfirmModal
        strTitle={isEn ? "Clean Incomplete Files" : "清理未完成文件"}
        strDescription={
          files.length > 0
            ? (isEn
                ? `Delete ${files.length} exclusive incomplete file(s) (${formatByteSize(totalBytes)}) for "${name}"?\nShared or installed files (${skipped.length}) will NOT be deleted.`
                : `将仅删除「${name}」独占的 ${files.length} 个未完成/暂存文件（约 ${formatByteSize(totalBytes)}）：\n${sampleNames}${files.length > 4 ? " 等" : ""}\n${skipped.length ? `另有 ${skipped.length} 项共享或受保护文件已自动跳过。` : "不会删除其他任务或已安装游戏文件。"}`)
            : (isEn
                ? `No exclusive incomplete files found to delete.${skipped.length ? ` ${skipped.length} shared/protected file(s) kept safely.` : ""}`
                : `未发现可安全删除的独占未完成文件。${skipped.length ? `已跳过 ${skipped.length} 项共享或受保护文件。` : ""}`)
        }
        strOKButtonText={files.length > 0 ? (isEn ? "Delete Files" : "清理文件并移除记录") : (isEn ? "Remove Record Only" : "仅移除记录")}
        strCancelButtonText={isEn ? "Cancel" : "取消"}
        onOK={() => {
          modal.Close();
          if (files.length > 0) {
            void runAction(() => poller.cleanupTaskFiles(task.task_id, true));
          } else {
            void runAction(() => poller.cancelTask(task.task_id));
          }
        }}
        onCancel={() => modal.Close()}
      />,
    );
  };

  const aLabel = isPaused
    ? (isEn ? "Resume" : "继续")
    : canRetryInstall || allowed.has("retry_extract")
      ? (isEn ? "Retry Install" : "重试安装")
      : (allowed.has("retry_download") || allowed.has("retry") || task.status === "failed")
        ? (isEn ? "Retry Download" : "重试下载")
        : (allowed.has("reconcile_steam") || allowed.has("retry_import"))
          ? (isEn ? "Verify Steam" : "核对入库")
          : (isRunning && !isExtracting)
            ? (isEn ? "Pause" : "暂停")
            : "";
  const xLabel = isDone || isFailed
    ? (isEn ? "Remove record" : "移除记录")
    : (isRunning || isPaused || isExtracting)
      ? (isEn ? "Cancel" : "取消任务")
      : "";

  const statusLine = isFailed
    ? formatDownloadErrorMessage(task.import_error || task.extract_error || task.error || "失败，请查看异常详情并选择恢复操作")
    : isImportDone
      ? (task.game_id?.endsWith("_emulator") ? (isEn ? "Emulator deployed" : "模拟器已部署") : task.verified_playable === false ? (isEn ? "Shortcut created · verify launch" : "快捷方式已建，待校验可玩性") : (isEn ? "Added to Steam" : "已导入 Steam"))
      : taskStatusSummary(task, formatSpeed);

  const runAction = async (fn: () => Promise<any>) => {
    if (busyAction) return;
    setBusyAction(true);
    try { await fn(); } finally { setBusyAction(false); }
  };

  return (
    <div className="nf-dlcard-wrap">
      <Focusable
        className="nf-dlcard"
        style={{
          display: "flex", alignItems: "flex-start",
          padding: 12,
          width: "100%", boxSizing: "border-box",
        } as any}
        onOKButton={aLabel ? handleA : undefined}
        onOKActionDescription={aLabel || undefined}
        onSecondaryButton={xLabel ? handleX : undefined}
        onSecondaryActionDescription={xLabel || undefined}
      >
        {/* 封面 + 连续环形进度 */}
        <div style={{ flexShrink: 0, position: "relative", width: SVG_W, height: SVG_H }}>
          <div style={{
            position: "absolute", left: GAP + STROKE_W, top: GAP + STROKE_W,
            width: RECT_W, height: RECT_H, overflow: "hidden",
            background: "rgba(255,255,255,0.04)", borderRadius: 0,
          }}>
            {cover ? (
              <img src={cover} style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }} alt="" />
            ) : (
              <div style={{
                width: "100%", height: "100%", display: "flex", alignItems: "center", justifyContent: "center",
                fontSize: 20, color: "rgba(255,255,255,0.12)",
              }}>{name.charAt(0) || "?"}</div>
            )}
          </div>
          <svg style={{ position: "absolute", inset: 0, width: "100%", height: "100%", pointerEvents: "none" }}
            viewBox={`0 0 ${SVG_W} ${SVG_H}`} preserveAspectRatio="none">
            <rect x={STROKE_W / 2} y={STROKE_W / 2} width={RING_W + STROKE_W} height={RING_H + STROKE_W}
              fill="none" stroke="rgba(255,255,255,0.08)" strokeWidth={STROKE_W} />
            {isRunning && (
              <rect x={STROKE_W / 2} y={STROKE_W / 2} width={RING_W + STROKE_W} height={RING_H + STROKE_W}
                fill="none" stroke={borderColor} strokeWidth={STROKE_W}
                strokeDasharray={PERIMETER} strokeDashoffset={dashOffset}
                style={{ transition: "stroke-dashoffset 300ms ease" }} />
            )}
            {(isPaused || isDone || isFailed || isConfigFailed) && (
              <rect x={STROKE_W / 2} y={STROKE_W / 2} width={RING_W + STROKE_W} height={RING_H + STROKE_W}
                fill="none" stroke={borderColor} strokeWidth={STROKE_W} />
            )}
          </svg>
          {isPaused && (
            <div style={{
              position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center",
              background: "rgba(0,0,0,0.4)", borderRadius: 0,
            }}>
              <span style={{ fontSize: 14, fontWeight: 700, color: "#f5a623" }}>⏸</span>
            </div>
          )}
        </div>

        {/* 标题 + 状态 + 精确异常定位 */}
        <div style={{ flex: 1, minWidth: 0, paddingLeft: 12, paddingTop: 4 }}>
          <div style={{
            fontSize: 14, fontWeight: 600, color: "#f4f8fc",
            overflowWrap: "anywhere",
          }}>{name || (isEn ? "Downloading..." : "下载中...")}</div>
          <div style={{ fontSize: 12, color: isFailed || isConfigFailed ? "#ff9e9e" : "#8b929a", marginTop: 4, overflowWrap: "anywhere" }}>
            {statusLine}
          </div>
          {task.first_failed_file && (
            <div style={{ fontSize: 11, color: "#f5a623", marginTop: 4, overflowWrap: "anywhere" }}>
              {isEn ? `Failed file: ${task.first_failed_file}` : `异常文件：${task.first_failed_file}`}
            </div>
          )}
          {stagingBytes > 0 && (
            <div style={{ fontSize: 11, color: "#8b929a", marginTop: 3 }}>
              {isEn ? `Staging: ${formatByteSize(stagingBytes)}` : `暂存目录占用：${formatByteSize(stagingBytes)}`}
            </div>
          )}
        </div>
      </Focusable>

      {(aLabel || xLabel) && (
        <div style={{ padding: "0 12px 10px" }}>
          <ActionGrid>
            {aLabel && (
              <ActionButton className="is-primary" disabled={busyAction} onClick={handleA}>
                {`[A] ${aLabel}`}
              </ActionButton>
            )}
            {xLabel && (
              <ActionButton disabled={busyAction} onClick={handleX}>
                {`[X] ${xLabel}`}
              </ActionButton>
            )}
          </ActionGrid>
        </div>
      )}

      {/* B3/B5/B6/B7 恢复与对账动作栏 */}
      {(allowed.size > 0 || (task.shortcut_candidates && task.shortcut_candidates.length > 0)) && !isDone && (
        <div style={{ padding: "0 12px 10px" }}>
          <ActionGrid>
            {(allowed.has("retry_download") || allowed.has("retry") || task.status === "failed") && (
              <ActionButton disabled={busyAction} onClick={() => void runAction(() => poller.retryTask(task.task_id))}>
                重试下载
              </ActionButton>
            )}
            {(allowed.has("retry_extract") || canRetryInstall) && (
              <ActionButton disabled={busyAction} onClick={() => void runAction(() => poller.resumeTask(task.task_id))}>
                重试安装
              </ActionButton>
            )}
            {allowed.has("switch_source") && (
              <ActionButton disabled={busyAction} onClick={() => setShowSwitchSource((v) => !v)}>
                {showSwitchSource ? "收起换源" : "换源重试"}
              </ActionButton>
            )}
            {allowed.has("verify_archives") && (
              <ActionButton disabled={busyAction} onClick={() => void runAction(() => poller.verifyArchives(task.task_id))}>
                校验安装包
              </ActionButton>
            )}
            {allowed.has("replace_package") && (
              <Focusable flow-children="column">
                {task.failed_archive && <div>{isEn ? "Archive checked" : "校验入口包"} · {task.failed_archive}</div>}
                {(task.file_names || []).map(file => (
                  <ActionButton key={file} disabled={busyAction} onClick={() => void runAction(() => poller.replacePackage(task.task_id, file))}>
                    {isEn ? "Redownload" : "重新下载"} · {file}
                  </ActionButton>
                ))}
              </Focusable>
            )}
            {allowed.has("cancel_extract") && isExtracting && (
              <ActionButton disabled={busyAction} onClick={() => void runAction(() => poller.cancelExtract(task.task_id))}>
                中止解压
              </ActionButton>
            )}
            {allowed.has("cleanup_staging") && stagingBytes > 0 && (
              <ActionButton disabled={busyAction} onClick={() => void runAction(() => poller.cleanupStaging(task.task_id))}>
                清理暂存
              </ActionButton>
            )}
            {(allowed.has("reconcile_steam") || allowed.has("retry_import")) && !task.shortcut_candidates?.length && (
              <ActionButton disabled={busyAction} onClick={() => void runAction(() => poller.reconcileImport(task.task_id))}>
                {isConfigFailed ? "重试配置" : "核对 Steam 入库"}
              </ActionButton>
            )}
            {(isFailed || isPaused) && (
              <>
                <ActionButton disabled={busyAction} onClick={() => void runAction(() => poller.cancelTask(task.task_id))}>
                  {isEn ? "Remove Record" : "移除记录"}
                </ActionButton>
                <ActionButton disabled={busyAction} onClick={() => void runAction(handleCleanupIncomplete)}>
                  {isEn ? "Clean Incomplete Files" : "清理未完成文件"}
                </ActionButton>
              </>
            )}
          </ActionGrid>

          {task.shortcut_candidates && task.shortcut_candidates.length > 0 && (
            <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 6 }}>
              <div style={{ fontSize: 11, color: "#f5a623" }}>检测到多个匹配快捷方式，请选择要绑定的条目：</div>
              {task.shortcut_candidates.map((cand) => (
                <ActionButton
                  key={cand.appid}
                  disabled={busyAction}
                  onClick={() => void runAction(() => poller.reconcileImport(task.task_id, cand.appid))}
                >
                  {`绑定：${cand.app_name || name} (#${cand.appid})`}
                </ActionButton>
              ))}
            </div>
          )}

          {showSwitchSource && (
            <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 6 }}>
              <TextField
                label="新分享链接"
                value={newShareUrl}
                onChange={(e) => setNewShareUrl(e.target.value)}
              />
              <TextField
                label="提取码 / 解压密码（可选）"
                value={newAccessCode}
                onChange={(e) => setNewAccessCode(e.target.value)}
              />
              <ActionButton
                disabled={busyAction || !newShareUrl.trim()}
                onClick={() => void runAction(async () => {
                  const res = await poller.switchSource(task.task_id, newShareUrl.trim(), newAccessCode.trim());
                  if (res?.status === "success") setShowSwitchSource(false);
                })}
              >
                确认换源并核验分片
              </ActionButton>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function formatSpeed(bps: number): string {
  if (bps < 1024) return `${bps} B/s`;
  if (bps < 1048576) return `${(bps / 1024).toFixed(1)} KB/s`;
  return `${(bps / 1048576).toFixed(1)} MB/s`;
}

const CSS = `
.nfd-downloads{display:flex;flex-direction:column;gap:12px;min-width:0}
.nfd-downloads .nf-dlcard-wrap{display:flex;flex-direction:column;background:#192633;border:1px solid #314353;border-radius:6px}
.nfd-downloads .nf-dlcard{position:relative;min-width:0}
.nfd-downloads .nf-dlcard.gpfocus,.nfd-downloads .nf-dlcard:focus{outline:2px solid #83cfff;outline-offset:2px}
.nfd-downloads .nf-health-banner{font-size:12px;padding:8px 10px;border-radius:4px;overflow-wrap:anywhere}
.nfd-downloads .nf-health-warn{background:rgba(245,166,35,0.12);border:1px solid rgba(245,166,35,0.4);color:#ffd280}
.nfd-downloads .nf-queue-summary{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:8px 10px;background:rgba(255,255,255,0.04);border:1px solid rgba(255,255,255,0.08);border-radius:4px;font-size:12px}
.nfd-downloads .nf-recent-installed{display:flex;flex-direction:column;gap:8px;padding-top:4px}
.nfd-downloads .nf-recent-header{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.nfd-downloads .nf-recent-header h4{margin:0;font-size:13px;font-weight:700;color:#dce5ef}
.nfd-downloads .nf-recent-row{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:8px 10px;background:rgba(255,255,255,0.03);border:1px solid rgba(255,255,255,0.06);border-radius:4px}
.nfd-downloads .nf-recent-info{min-width:0;flex:1}
.nfd-downloads .nf-recent-title{font-size:13px;font-weight:600;color:#eef4fb;overflow-wrap:anywhere}
.nfd-downloads .nf-recent-meta{font-size:11px;color:#8b929a;margin-top:2px}
`;
