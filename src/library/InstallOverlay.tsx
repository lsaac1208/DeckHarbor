import { ExternalGameDetails } from "./ExternalGameDetails";
/* ═══════════════════════════════════════════
   NewFreedeck — 安装浮层 (C2 焦点/动效/变体联动 + U15/U16)
   ═══════════════════════════════════════════ */

import { SteamSpinner, DialogButton, DialogButtonPrimary, Focusable, DropdownItem } from "@decky/ui";
import { toaster } from "@decky/api";
import { useState, useEffect, useRef, useCallback, useMemo } from "react";
import type { CatalogItem, DownloadPreflight, DownloadTask, PlayLaterItem, SettingsData } from "../api";
import { downloadStart, downloadPoll, downloadCancel, downloadPreflight, getSettings, playLaterList, playLaterAdd, playLaterRemove, formatDownloadErrorMessage } from "../api";
import { deriveInstallTargets, deriveInstallPreflightView } from "../installPreflight";
import { resolveGameTaskAction, type InstalledGameRef } from "../downloadState";
import { getDownloadQueue, getInstalledGamesSnapshot, onDownloadChange, onInstalledGamesSnapshotChange } from "../downloadStore";
import { getDownloadPoller } from "../downloadPoller";
import { DIR_DOWN, DIR_LEFT, DIR_RIGHT, DIR_UP, focusNavigableElementWithRetry, prefersReducedMotion, shouldAcceptModalCallback, trapModalTabKey } from "./focus";
import { useI18n } from "../i18n";

// ── selectableVariants 辅助函数 ──────────────────

function hasDiscMarker(text: string): boolean {
  return /(disc|disk|cd|dvd|umd|[ABCD一二三四]盘)/i.test(text);
}

function stripDiscMarkers(raw: string): string {
  return raw
    .replace(/(disc|disk|cd|dvd|umd)[\s._-]*[0-9a-d]+/gi, "")
    .replace(/[abcd一二三四]盘/gi, "")
    .replace(/\s+/g, " ")
    .trim();
}

function normalizeFamilyToken(raw: string): string {
  return raw.trim().toLowerCase().replace(/\s+/g, " ").replace(/[/｜|]+/g, " ").trim();
}

function discOrder(v: CatalogItem): number {
  const sources = [
    v.title, v.title_zh, v.title_en, v.version || "",
    v.file_name || "", v.down_url || "",
  ];
  for (const raw of sources) {
    const t = String(raw || "").trim();
    if (!t) continue;
    let m = /(?:disc|disk|cd|dvd|umd)[\s._-]*(\d+)/i.exec(t);
    if (m) return parseInt(m[1], 10);
    m = /([ABCDabcd])盘/.exec(t);
    if (m) return m[1].toUpperCase().charCodeAt(0) - 64;
    const cn: Record<string, number> = { "一": 1, "二": 2, "三": 3, "四": 4 };
    m = /([一二三四])盘/.exec(t);
    if (m) return cn[m[1]] || 999;
  }
  return 999;
}

/** 为 PS1 构建 installFamilyKey（标题去盘符 + 版本标签归一化） */
function buildFamilyKey(v: CatalogItem, groupTitleZh: string, groupTitleEn: string): string {
  const versionLabel = String(v.version || "");
  const combined = [versionLabel, v.title_zh, v.title_en]
    .map((x) => String(x || ""))
    .find(x => x.trim()) || "";
  return [
    normalizeFamilyToken(stripDiscMarkers(groupTitleZh)),
    normalizeFamilyToken(stripDiscMarkers(groupTitleEn)),
    normalizeFamilyToken(stripDiscMarkers(v.title_zh)),
    normalizeFamilyToken(stripDiscMarkers(v.title_en)),
    normalizeFamilyToken(stripDiscMarkers(combined)),
  ].join("|");
}

/** 检查一组变体是否"似多光盘" */
function isDiscFamily(family: CatalogItem[]): boolean {
  if (family.length <= 1) return false;
  if (family.some(v => hasDiscMarker(
    [v.title, v.title_zh, v.title_en, v.version || "", v.file_name || ""].join(" ")
  ))) return true;
  // 归一化版本标签唯一 → 视为光盘组
  const labels = new Set(family.map(v =>
    normalizeFamilyToken(v.version || v.title_zh || v.title_en || "")
  ).filter(Boolean));
  return labels.size === 1;
}

// ── InstallOverlay ──────────────────────────────

interface InstallOverlayProps {
  game: CatalogItem;
  sourceRect: DOMRect;
  onClose: () => void;
  onStartDownload: (task: DownloadTask, coverUrl: string) => void;
}

function detectLanguageLabel(item: CatalogItem, fallback: CatalogItem): string {
  const joined = [item.version, item.title_zh, item.title, item.file_name, fallback.version]
    .map((s) => String(s || "").trim())
    .join(" ");
  if (/简中|繁中|中文|汉化|国语|中字|\bchs\b|\bcht\b|\bcn\b/i.test(joined)) return "中文";
  if (/多语言|multi/i.test(joined)) return "多语言";
  if (/\b(?:usa|en|eng)\b|英文/i.test(joined)) return "英文";
  if (/\b(?:jp|jpn)\b|日文|日版/i.test(joined)) return "日文";
  return "";
}

export function deriveVariantPresentation(
  game: CatalogItem,
  activeGame: CatalogItem,
  selectedVariant: CatalogItem,
  allVariants: CatalogItem[],
  installDiscCount: number,
) {
  const title = activeGame.title_zh || activeGame.title || game.title_zh || game.title || "";
  const titleEnCandidate = activeGame.title_en || game.title_en || "";
  const titleEn = titleEnCandidate && titleEnCandidate !== title ? titleEnCandidate : "";
  const server = activeGame.server || activeGame.source_name || game.server || game.source_name || "天翼云盘";
  const version = activeGame.version || selectedVariant.version || game.version || "";
  const validity = activeGame.validity || game.validity || "";
  const language = detectLanguageLabel(activeGame, game);
  const discNum = discOrder(selectedVariant);
  const discInfo = installDiscCount > 1
    ? `${installDiscCount} 盘合集`
    : (discNum < 999 ? `第 ${discNum} 盘` : "");

  const seen = new Set<string>();
  const coverCandidates: string[] = [];
  for (const candidate of [
    selectedVariant.cover_url,
    (selectedVariant as any).square_cover_url,
    activeGame.cover_url,
    game.cover_url,
    ...allVariants.map((v) => v.cover_url),
  ]) {
    const clean = String(candidate || "").trim();
    if (clean && !seen.has(clean)) {
      seen.add(clean);
      coverCandidates.push(clean);
    }
  }
  return { title, titleEn, server, version, validity, language, discInfo, coverCandidates };
}

export function playLaterMatchesCatalogItem(entry: PlayLaterItem, candidate: CatalogItem): boolean {
  const eSource = String(entry.source_id || entry.server || "").trim().toLowerCase();
  const cSource = String(candidate.source_id || candidate.server || "").trim().toLowerCase();
  const eGame = String(entry.game_id || "").trim();
  const cGame = String(candidate.game_id || "").trim();
  const eVer = String(entry.version || "").trim().toLowerCase();
  const cVer = String(candidate.version || "").trim().toLowerCase();
  const eFile = String(entry.file_name || "").trim().toLowerCase();
  const cFile = String(candidate.file_name || "").trim().toLowerCase();
  const eUrl = String(entry.down_url || entry.action_url || "").trim();
  const cUrl = String(candidate.down_url || candidate.action_url || "").trim();

  if (eGame && cGame) {
    if (eGame !== cGame) return false;
    if (eSource && cSource && eSource !== cSource) return false;
    if (eVer && cVer && eVer !== cVer) return false;
    if (eFile && cFile && eFile !== cFile) return false;
    if (eUrl && cUrl && eUrl !== cUrl) return false;
    return true;
  }
  return Boolean(eUrl && cUrl && eUrl === cUrl && (!eFile || !cFile || eFile === cFile));
}

export function InstallOverlay(props: InstallOverlayProps) {
  return props.game.acquisition === "external" ? <ExternalGameDetails game={props.game} onClose={props.onClose} /> : <CloudInstallOverlay {...props} />;
}
function CloudInstallOverlay({ game, sourceRect, onClose, onStartDownload }: InstallOverlayProps) {
  const { locale } = useI18n();
  const isEn = locale === "en";
  const reducedMotion = prefersReducedMotion();
  const [phase, setPhase] = useState<"enter" | "active" | "exit">(reducedMotion ? "active" : "enter");
  const [downloading, setDownloading] = useState(false);
  const [downloadTask, setDownloadTask] = useState<DownloadTask | null>(null);
  const [downloadError, setDownloadError] = useState("");
  const [queue, setQueue] = useState<DownloadTask[]>(getDownloadQueue);
  const [installedSnapshot, setInstalledSnapshot] = useState<InstalledGameRef[]>(getInstalledGamesSnapshot);
  const installInFlight = useRef(false);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const overlayRef = useRef<HTMLDivElement>(null);
  const installBtnRef = useRef<any>(null);
  const playLaterBtnRef = useRef<any>(null);
  const cancelBtnRef = useRef<any>(null);
  const dropdownRef = useRef<any>(null);
  const targetDropdownRef = useRef<any>(null);
  const closingRef = useRef(false);
  const unmountedRef = useRef(false);
  const instanceIdRef = useRef(0);
  const timersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());
  const activeRequestIdRef = useRef("");

  const scheduleModalTimer = useCallback((fn: () => void, ms: number) => {
    const t = setTimeout(() => {
      timersRef.current.delete(t);
      fn();
    }, ms);
    timersRef.current.add(t);
    return t;
  }, []);

  useEffect(() => {
    unmountedRef.current = false;
    instanceIdRef.current += 1;
    closingRef.current = false;
    setPhase(prefersReducedMotion() ? "active" : "enter");
    return () => {
      unmountedRef.current = true;
      for (const t of timersRef.current) clearTimeout(t);
      timersRef.current.clear();
      if (pollRef.current) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }
    };
  }, [game.game_id]);

  useEffect(() => onDownloadChange(setQueue), []);
  useEffect(() => onInstalledGamesSnapshotChange(setInstalledSnapshot), []);

  const [settings, setSettings] = useState<Partial<SettingsData> | null>(null);
  const [preflight, setPreflight] = useState<DownloadPreflight | null>(null);
  const [preflightLoading, setPreflightLoading] = useState(false);
  const [selectedTargetId, setSelectedTargetId] = useState("default");

  const [playLaterItemId, setPlayLaterItemId] = useState("");
  const [savingPlayLater, setSavingPlayLater] = useState(false);

  const allVariants: CatalogItem[] = (game.grouped && game.variants) ? game.variants : [game];
  const platform = (game.platform || "").toLowerCase();
  const installsAsDiscSet = !!(game.multi_disc && game.disc_count && game.disc_count > 1);

  // ── selectableVariants (Flutter 移植) ──
  const selectableVariants: CatalogItem[] = useMemo(() => {
    if (allVariants.length === 0) return [];
    if (installsAsDiscSet) return [allVariants[0]];

    const needsPs1Inference = platform === "ps1" && allVariants.length > 1;
    if (!needsPs1Inference) return allVariants;

    // PS1: 按 familyKey 分组 → 光盘家族只展示一个
    const families = new Map<string, CatalogItem[]>();
    const order: string[] = [];
    for (const v of allVariants) {
      const key = buildFamilyKey(v, game.title_zh, game.title_en);
      if (!families.has(key)) { families.set(key, []); order.push(key); }
      families.get(key)!.push(v);
    }
    const selectable: CatalogItem[] = [];
    for (const key of order) {
      const family = families.get(key)!;
      family.sort((a, b) => discOrder(a) - discOrder(b));
      if (isDiscFamily(family)) {
        selectable.push(family[0]);
      } else {
        selectable.push(...family);
      }
    }
    return selectable.length > 0 ? selectable : allVariants;
  }, [allVariants, installsAsDiscSet, platform, game.title_zh, game.title_en]);

  // ── installVariantsForSelection ──
  function installVariantsForSelection(selected: CatalogItem): CatalogItem[] {
    if (installsAsDiscSet) {
      return [...allVariants].sort((a, b) => discOrder(a) - discOrder(b));
    }
    const needsPs1Inference = platform === "ps1" && allVariants.length > 1;
    if (!needsPs1Inference) return [selected];

    const familyKey = buildFamilyKey(selected, game.title_zh, game.title_en);
    const family = allVariants.filter(v =>
      buildFamilyKey(v, game.title_zh, game.title_en) === familyKey
    );
    return isDiscFamily(family)
      ? family.sort((a, b) => discOrder(a) - discOrder(b))
      : [selected];
  }

  const [selectedIdx, setSelectedIdx] = useState(0);
  const [coverCandidateIdx, setCoverCandidateIdx] = useState(0);
  const selectedVariant = selectableVariants[selectedIdx] || allVariants[0];

  const installDiscCount = installVariantsForSelection(selectedVariant).length;
  const activeGame = installsAsDiscSet ? game :
    (installVariantsForSelection(selectedVariant)[0] || selectedVariant);

  const variantPresentation = useMemo(
    () => deriveVariantPresentation(game, activeGame, selectedVariant, allVariants, installDiscCount),
    [game, activeGame, selectedVariant, allVariants, installDiscCount],
  );
  const { title, titleEn, server, version, validity, language, discInfo, coverCandidates } = variantPresentation;
  const coverUrl = coverCandidates[coverCandidateIdx] || "";
  const effectiveCover = coverUrl;
  const size = activeGame.size_text || "-";
  const targetState = useMemo(() => deriveInstallTargets(settings, preflight), [settings, preflight]);
  const selectedTarget = useMemo(
    () => targetState.options.find((opt) => !opt.disabled && opt.id === selectedTargetId) || targetState.options[0],
    [targetState, selectedTargetId],
  );
  const preflightView = useMemo(() => deriveInstallPreflightView(activeGame, preflight), [activeGame, preflight]);
  const taskAction = useMemo(
    () => resolveGameTaskAction(activeGame, queue, installedSnapshot),
    [activeGame, queue, installedSnapshot],
  );

  useEffect(() => {
    setSelectedIdx(0);
    setCoverCandidateIdx(0);
  }, [game.game_id]);

  useEffect(() => {
    setCoverCandidateIdx(0);
  }, [selectedIdx]);

  useEffect(() => {
    let alive = true;
    void getSettings().then((res) => {
      if (alive && res?.status === "success" && res.data) {
        setSettings(res.data);
      }
    }).catch(() => {});
    return () => { alive = false; };
  }, []);

  useEffect(() => {
    let alive = true;
    const dlPath = selectedTarget && selectedTarget.id !== "default" ? selectedTarget.downloadPath : "";
    const instPath = selectedTarget && selectedTarget.id !== "default" ? selectedTarget.installPath : "";
    setPreflightLoading(true);
    void downloadPreflight({
      game_id: activeGame.game_id || game.game_id,
      file_name: activeGame.file_name || game.file_name || "",
      file_size: activeGame.size_bytes || game.size_bytes || 0,
      install_size_bytes: activeGame.install_size_bytes || game.install_size_bytes || 0,
      platform,
      download_path: dlPath || undefined,
      install_path: instPath || undefined,
    }).then((res) => {
      if (alive && res?.status === "success" && res.data) {
        setPreflight(res.data);
      }
    }).catch(() => {}).finally(() => {
      if (alive) setPreflightLoading(false);
    });
    return () => { alive = false; };
  }, [
    activeGame.game_id,
    activeGame.file_name,
    activeGame.size_bytes,
    activeGame.install_size_bytes,
    game.game_id,
    game.file_name,
    game.size_bytes,
    game.install_size_bytes,
    platform,
    selectedTargetId,
    settings,
  ]);

  // ── 稍后再玩：按组合身份匹配当前变体状态 (U01) ──
  const activeShareUrl = useMemo(
    () => (activeGame.down_url || game.down_url || "").trim(),
    [activeGame.down_url, game.down_url],
  );

  useEffect(() => {
    const myInstance = instanceIdRef.current;
    playLaterList()
      .then((r) => {
        if (!shouldAcceptModalCallback(myInstance, instanceIdRef.current, unmountedRef.current)) return;
        if (r?.status !== "success") return;
        const items = (r.data?.items || []) as PlayLaterItem[];
        const hit = items.find((it) => playLaterMatchesCatalogItem(it, activeGame));
        setPlayLaterItemId(hit?.play_later_id || "");
      })
      .catch(() => {});
  }, [activeGame]);

  const tags: { label: string; value: string }[] = [
    { label: isEn ? "Source" : "云盘", value: server },
    { label: isEn ? "Platform" : "平台", value: platform.toUpperCase() },
  ];
  if (validity) tags.push({ label: isEn ? "Playability" : "可玩性", value: validity });
  if (version) tags.push({ label: isEn ? "Version" : "版本", value: version });
  if (language) tags.push({ label: isEn ? "Language" : "语言", value: language });
  if (discInfo) tags.push({ label: isEn ? "Disc" : "分盘", value: discInfo });

  const cardW = sourceRect.width;
  const cardH = sourceRect.height;
  const targetLeft = `calc(25vw - ${cardW / 2}px)`;
  const targetTop = `calc(50vh - ${cardH / 2}px)`;

  const startStyle: React.CSSProperties = {
    position: "fixed", left: sourceRect.left, top: sourceRect.top,
    width: cardW, height: cardH, borderRadius: 0,
    zIndex: 999, transition: "none",
  };
  const targetStyle: React.CSSProperties = {
    position: "fixed", left: targetLeft, top: targetTop,
    width: cardW, height: cardH, borderRadius: 0, zIndex: 999,
    transition: reducedMotion ? "none" : "all 280ms cubic-bezier(0.16, 1, 0.3, 1)",
  };

  useEffect(() => {
    if (reducedMotion || phase !== "enter") return;
    const frame = requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        if (!unmountedRef.current) setPhase("active");
      });
    });
    return () => cancelAnimationFrame(frame);
  }, [phase, reducedMotion]);

  // 动画完成后立即聚焦安装按钮；减弱动态效果模式下无等待直聚焦 (V15)
  useEffect(() => {
    if (phase !== "active") return;
    const myInstance = instanceIdRef.current;
    const timer = scheduleModalTimer(() => {
      if (!shouldAcceptModalCallback(myInstance, instanceIdRef.current, unmountedRef.current) || closingRef.current) return;
      focusNavigableElementWithRetry(() => installBtnRef.current || cancelBtnRef.current);
    }, reducedMotion ? 0 : 120);
    return () => {
      timersRef.current.delete(timer);
      clearTimeout(timer);
    };
  }, [phase, reducedMotion, scheduleModalTimer]);

  const handleClose = useCallback((e?: CustomEvent | React.KeyboardEvent) => {
    e?.preventDefault?.();
    e?.stopPropagation?.();
    if (closingRef.current) return;
    if (pollRef.current) { clearInterval(pollRef.current); pollRef.current = null; }
    // D10: 关闭浮层一律保持后台继续，不把关闭当作取消
    if (installInFlight.current || downloading) {
      toaster.toast({ title: "后台继续安装", body: `${title} 将继续在后台处理，请在首页进度条查看`, duration: 2500 });
    }
    const myInstance = instanceIdRef.current;
    closingRef.current = true;
    if (prefersReducedMotion()) {
      if (shouldAcceptModalCallback(myInstance, instanceIdRef.current, unmountedRef.current)) onClose();
      return;
    }
    setPhase("exit");
    scheduleModalTimer(() => {
      if (shouldAcceptModalCallback(myInstance, instanceIdRef.current, unmountedRef.current)) {
        onClose();
      }
    }, 280);
  }, [onClose, downloading, title, scheduleModalTimer]);

  const handleInstall = useCallback(async () => {
    if (installInFlight.current || closingRef.current) return;
    if (!preflightView.canInstall) {
      const msg = preflightView.blockingReason || "可用空间不足，无法启动安装";
      setDownloadError(msg);
      toaster.toast({ title: "空间预检未通过", body: msg, duration: 3500 });
      return;
    }
    // variant 可能缺少 down_url/pwd，从 primary game 兜底
    const shareUrl = activeGame.down_url || game.down_url;
    const fileName = activeGame.file_name || game.file_name || "";
    const fileSize = activeGame.size_bytes || game.size_bytes || 0;
    const installSizeBytes = activeGame.install_size_bytes || game.install_size_bytes || 0;
    const gameId = activeGame.game_id || game.game_id;
    const pwd = activeGame.pwd || game.pwd || "";
    const reqId = `req_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    activeRequestIdRef.current = reqId;

    if (!shareUrl) {
      setDownloadError("缺少下载链接");
      toaster.toast({ title: "安装失败", body: "缺少下载链接", duration: 3000 });
      return;
    }
    installInFlight.current = true;
    setDownloading(true);
    setDownloadError("");
    toaster.toast({ title: "准备下载", body: title, duration: 2000 });
    try {
      const dlPath = selectedTarget && selectedTarget.id !== "default" ? selectedTarget.downloadPath : "";
      const instPath = selectedTarget && selectedTarget.id !== "default" ? selectedTarget.installPath : "";
      const r = await downloadStart({
        share_url: shareUrl,
        file_name: fileName,
        file_size: fileSize,
        install_size_bytes: installSizeBytes || undefined,
        game_id: gameId,
        game_title: title,
        access_code: pwd,
        openpath: String(activeGame.openpath || game.openpath || "").trim(),
        platform,
        request_id: reqId,
        download_path: dlPath || undefined,
        install_path: instPath || undefined,
      });
      if (r?.status === "success" && r.data) {
        const myInstance = instanceIdRef.current;
        onStartDownload(r.data, coverUrl);
        if (!closingRef.current && shouldAcceptModalCallback(myInstance, instanceIdRef.current, unmountedRef.current)) {
          closingRef.current = true;
          if (prefersReducedMotion()) {
            onClose();
          } else {
            setPhase("exit");
            scheduleModalTimer(() => {
              if (shouldAcceptModalCallback(myInstance, instanceIdRef.current, unmountedRef.current)) onClose();
            }, 280);
          }
        }
        return;
      } else {
        const err = formatDownloadErrorMessage(r?.message || "启动下载失败");
        if (!closingRef.current && !unmountedRef.current) {
          setDownloadError(err);
          setDownloading(false);
        }
        toaster.toast({ title: "启动失败", body: err, duration: 4000 });
      }
    } catch (e: any) {
      const err = formatDownloadErrorMessage(e?.message || String(e));
      if (!closingRef.current && !unmountedRef.current) {
        setDownloadError(err);
        setDownloading(false);
      }
      toaster.toast({ title: "错误", body: err, duration: 4000 });
    } finally {
      installInFlight.current = false;
    }
  }, [activeGame, game, title, coverUrl, platform, preflightView, selectedTarget, onStartDownload, onClose, scheduleModalTimer]);

  // ── 稍后再玩：完整快照 + 切换 (U01/U10) ──
  const buildPlayLaterSnapshot = useCallback((): Partial<PlayLaterItem> => {
    const pick = (item: CatalogItem): Partial<PlayLaterItem> => {
      const next: Record<string, any> = {};
      const strKeys = [
        "source_id", "source_name", "source_url", "source_item_id", "action_url",
        "acquisition", "acquisition_note", "summary", "license", "creator", "verified_at",
        "server", "genre", "game_id", "title", "title_zh", "title_en", "version",
        "file_name", "platform", "down_url", "pwd", "openpath", "size_text",
        "install_size_text", "cover_url",
      ];
      for (const k of strKeys) {
        const v = String((item as any)[k] || "").trim();
        if (v) next[k] = v;
      }
      const sizeBytes = Number(item.size_bytes || 0);
      if (Number.isFinite(sizeBytes) && sizeBytes > 0) next.size_bytes = sizeBytes;
      const instBytes = Number(item.install_size_bytes || 0);
      if (Number.isFinite(instBytes) && instBytes > 0) next.install_size_bytes = instBytes;
      return next as Partial<PlayLaterItem>;
    };
    return { ...pick(game), ...pick(activeGame) };
  }, [game, activeGame]);

  const handleTogglePlayLater = useCallback(async () => {
    if (savingPlayLater) return;
    const myInstance = instanceIdRef.current;
    setSavingPlayLater(true);
    try {
      if (playLaterItemId) {
        const r = await playLaterRemove({ item_id: playLaterItemId });
        if (!shouldAcceptModalCallback(myInstance, instanceIdRef.current, unmountedRef.current)) return;
        if (r?.status !== "success") throw new Error(r?.message || "移除稍后再玩失败");
        if (!r.data?.removed) throw new Error(r.data?.message || "稍后再玩条目不存在");
        setPlayLaterItemId("");
        toaster.toast({ title: "已从稍后再玩移除", body: title, duration: 2400 });
        return;
      }
      const snapshot = buildPlayLaterSnapshot();
      if (!snapshot.down_url && !snapshot.action_url) {
        toaster.toast({ title: "稍后再玩", body: "当前条目缺少分享链接，无法加入稍后再玩", duration: 3000 });
        return;
      }
      const r = await playLaterAdd({ item: snapshot });
      if (!shouldAcceptModalCallback(myInstance, instanceIdRef.current, unmountedRef.current)) return;
      if (r?.status !== "success") throw new Error(r?.message || "加入稍后再玩失败");
      const nextId = String(r.data?.item?.play_later_id || "").trim();
      if (nextId) setPlayLaterItemId(nextId);
      toaster.toast({ title: "已加入稍后再玩", body: title, duration: 2400 });
    } catch (e: any) {
      if (shouldAcceptModalCallback(myInstance, instanceIdRef.current, unmountedRef.current)) {
        toaster.toast({ title: "稍后再玩", body: String(e?.message || e), duration: 4000 });
      }
    } finally {
      if (shouldAcceptModalCallback(myInstance, instanceIdRef.current, unmountedRef.current)) {
        setSavingPlayLater(false);
      }
    }
  }, [savingPlayLater, playLaterItemId, buildPlayLaterSnapshot, title]);

  const handlePrimaryAction = useCallback(() => {
    const poller = getDownloadPoller();
    if (taskAction.actionKind === "resume_task" && taskAction.task) {
      void poller.resumeTask(taskAction.task.task_id);
      return;
    }
    if (taskAction.actionKind === "view_task" && taskAction.task) {
      if (taskAction.state === "failed" || taskAction.state === "needs_action") {
        if (taskAction.task.status === "failed") void poller.retryTask(taskAction.task.task_id);
        else void poller.resumeTask(taskAction.task.task_id);
      } else {
        toaster.toast({ title: "已在任务队列", body: `${title} · 请在 DeckHarbor 主页查看进度`, duration: 2500 });
      }
      return;
    }
    if (taskAction.actionKind === "launch_or_open") {
      toaster.toast({ title: "已安装", body: `${title} 已在游戏库中`, duration: 2400 });
      return;
    }
    void handleInstall();
  }, [taskAction, handleInstall, title]);

  const focusUpperFromButtons = useCallback(() => {
    if (targetDropdownRef.current?.focus) { targetDropdownRef.current.focus(); return true; }
    if (selectableVariants.length > 1 && dropdownRef.current?.focus) { dropdownRef.current.focus(); return true; }
    return false;
  }, [selectableVariants.length]);

  const onInstallNav = useCallback((e: CustomEvent) => {
    const btn = Number(e?.detail?.button ?? -1);
    if (btn === DIR_UP && focusUpperFromButtons()) { e.preventDefault?.(); return; }
    if (btn === DIR_RIGHT) { playLaterBtnRef.current?.focus(); e.preventDefault?.(); }
  }, [focusUpperFromButtons]);
  const onPlayLaterNav = useCallback((e: CustomEvent) => {
    const btn = Number(e?.detail?.button ?? -1);
    if (btn === DIR_UP && focusUpperFromButtons()) { e.preventDefault?.(); return; }
    if (btn === DIR_LEFT) { installBtnRef.current?.focus(); e.preventDefault?.(); }
    if (btn === DIR_RIGHT) { cancelBtnRef.current?.focus(); e.preventDefault?.(); }
  }, [focusUpperFromButtons]);
  const onCancelNav = useCallback((e: CustomEvent) => {
    const btn = Number(e?.detail?.button ?? -1);
    if (btn === DIR_UP && focusUpperFromButtons()) { e.preventDefault?.(); return; }
    if (btn === DIR_LEFT) { playLaterBtnRef.current?.focus(); e.preventDefault?.(); }
  }, [focusUpperFromButtons]);

  const isActive = phase === "active";

  return (
    <Focusable
      ref={overlayRef}
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onCancelButton={handleClose}
      onCancel={handleClose}
      onCancelActionDescription={isEn ? "Close" : "关闭"}
      onKeyDown={(e: React.KeyboardEvent<HTMLDivElement>) => {
        if (e.key === "Escape") {
          handleClose(e);
          return;
        }
        trapModalTabKey(overlayRef.current, e);
      }}
      style={{
        position: "fixed", inset: 0, zIndex: 998,
        background: "rgba(0,0,0,0)",
        transition: reducedMotion ? "none" : "background 280ms ease",
      }}
      className={isActive ? "nf-overlay-on" : ""}
    >
      <style>{OVERLAY_CSS}</style>

      {/* 卡片 — 封面随变体立即联动 */}
      <div style={phase === "exit" ? startStyle : phase === "enter" ? startStyle : targetStyle}>
        <div className="nf-install-card-inner" style={{ borderRadius: 0 }}>
          <div className="nf-install-card-cover">
            {effectiveCover ? (
              <img
                src={effectiveCover}
                alt={title}
                onError={() => setCoverCandidateIdx((i) => i + 1)}
                style={{ width: "100%", height: "100%", objectFit: "cover" }}
              />
            ) : (
              <div className="nf-install-cover-fb">{title.charAt(0) || "?"}</div>
            )}
          </div>
        </div>
        <div className="nf-install-backdrop" />
      </div>

      {/* 右侧面板：中间可滚动 + 底部操作栏固定 (V07/V08) */}
      <div className="nf-install-panel" style={{
        opacity: isActive ? 1 : 0,
        transform: isActive || reducedMotion ? "translateX(0)" : "translateX(24px)",
        transition: reducedMotion ? "none" : "opacity 240ms ease 100ms, transform 280ms ease 80ms",
      }}>
        <div className="nf-install-scroll">
          <div className="nf-install-header-row">
            <h2 className="nf-install-title">{title}</h2>
            {taskAction.badgeText && (
              <span className={`nf-install-status-badge is-${taskAction.state}`}>
                {taskAction.badgeText}
              </span>
            )}
          </div>
          {titleEn && <div className="nf-install-title-en">{titleEn}</div>}

          <div className="nf-install-tags">
            {tags.map((tag, i) => (
              <div key={i} className="nf-install-tag">
                <span className="nf-install-tag-label">{tag.label}</span>
                <span className="nf-install-tag-value">{tag.value}</span>
              </div>
            ))}
          </div>

          {selectableVariants.length > 1 && (
            <div style={{ marginBottom: 10 }}>
              <Focusable
                ref={dropdownRef}
                onGamepadDirection={(e: CustomEvent) => {
                  const btn = Number(e?.detail?.button ?? -1);
                  if (btn === DIR_DOWN) {
                    if (targetDropdownRef.current?.focus) targetDropdownRef.current.focus();
                    else installBtnRef.current?.focus();
                    e.preventDefault?.();
                  }
                }}
                style={{ display: "block" }}
              >
                <DropdownItem
                  label={isEn ? "Version" : "版本"}
                  rgOptions={selectableVariants.map((v: CatalogItem) => ({
                    data: v,
                    label: `${v.version || v.title_zh || v.title || ""}${v.size_text ? `  (${v.size_text})` : ""}`,
                  }))}
                  selectedOption={selectedVariant}
                  onChange={(opt: { data: CatalogItem }) => {
                    const idx = selectableVariants.findIndex(
                      (v) => v.game_id === opt.data.game_id && v.version === opt.data.version,
                    );
                    if (idx >= 0) setSelectedIdx(idx);
                  }}
                  strDefaultLabel={isEn ? "Select version" : "选择版本"}
                  focusable={false}
                />
              </Focusable>
            </div>
          )}

          <div style={{ marginBottom: 10 }}>
            <Focusable
              ref={targetDropdownRef}
              onGamepadDirection={(e: CustomEvent) => {
                const btn = Number(e?.detail?.button ?? -1);
                if (btn === DIR_UP && selectableVariants.length > 1) {
                  dropdownRef.current?.focus();
                  e.preventDefault?.();
                } else if (btn === DIR_DOWN) {
                  installBtnRef.current?.focus();
                  e.preventDefault?.();
                }
              }}
              style={{ display: "block" }}
            >
              <DropdownItem
                label={isEn ? "Install Target" : "安装位置"}
                rgOptions={targetState.options.map((opt) => ({
                  data: opt.id,
                  label: opt.label,
                }))}
                selectedOption={selectedTarget?.id || "default"}
                onChange={(opt: { data: string }) => {
                  const target = targetState.options.find((o) => o.id === opt.data);
                  if (!target || target.disabled) {
                    toaster.toast({
                      title: isEn ? "Removable card unavailable" : "外置存储卡不可用",
                      body: target?.notice || "未检测到可用外置存储卡，已保持默认路径",
                      duration: 3000,
                    });
                    return;
                  }
                  setSelectedTargetId(opt.data);
                }}
                strDefaultLabel={isEn ? "Choose install path" : "选择安装存储位置"}
                focusable={false}
              />
            </Focusable>
            {!targetState.hasRemovableCard && (
              <div style={{ fontSize: 12, color: "#8b929a", marginTop: 4 }}>
                {isEn ? "No external SD card detected" : "未检测到可用外置存储卡（T04 已禁用不可用选项）"}
              </div>
            )}
          </div>

          <div className="nf-install-size-block">
            <div className="nf-install-size-row">
              <span className="nf-install-size-label">{isEn ? "Download size" : "下载体积"}</span>
              <span className="nf-install-size-value">{preflightView.downloadSizeText || size}</span>
            </div>
            <div className="nf-install-size-row">
              <span className="nf-install-size-label">{isEn ? "Install size" : "安装体积"}</span>
              <span className="nf-install-size-value">{preflightView.installSizeText}</span>
            </div>
            {preflight && (
              <>
                <div className="nf-install-size-row">
                  <span className="nf-install-size-label">{isEn ? "Staging & peak" : "暂存与峰值"}</span>
                  <span className="nf-install-size-value">{preflightView.sameVolumePeakText}</span>
                </div>
                <div className="nf-install-size-row">
                  <span className="nf-install-size-label">{isEn ? "Free space" : "目标盘可用"}</span>
                  <span className="nf-install-size-value">
                    {preflight.same_volume
                      ? preflightView.installFreeText
                      : `下载 ${preflightView.downloadFreeText} / 安装 ${preflightView.installFreeText}`}
                  </span>
                </div>
              </>
            )}
            {preflightLoading && (
              <div style={{ fontSize: 12, color: "#8b929a", marginTop: 4 }}>正在核验目标卷可用空间…</div>
            )}
            {preflightView.unknownNotice && (
              <div style={{ fontSize: 12, color: "#f5a623", marginTop: 6 }}>{preflightView.unknownNotice}</div>
            )}
            {!preflightView.canInstall && preflightView.blockingReason && (
              <div style={{ fontSize: 13, color: "#ff9e9e", marginTop: 6 }}>{preflightView.blockingReason}</div>
            )}
          </div>

          {downloadError && (
            <div role="alert" style={{ fontSize: 14, color: "#ff9e9e", marginTop: 10, overflowWrap: "anywhere" }}>{downloadError}</div>
          )}
          {downloadTask && (
            <div style={{ marginTop: 12, padding: "12px 14px",
              background: "rgba(255,255,255,0.03)", borderRadius: 0,
              border: "1px solid rgba(255,255,255,0.05)" }}>
              <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }}>
                <span style={{ fontSize: 13, color: "#8b929a" }}>
                  {downloadTask.status === "complete" ? "下载完成" :
                    downloadTask.status === "failed" ? "下载失败" : "下载中"}
                </span>
                <span style={{ fontSize: 13, color: "#67c1f5", fontWeight: 600 }}>
                  {formatSpeed(downloadTask.speed)}
                </span>
              </div>
              <div style={{ height: 4, background: "rgba(255,255,255,0.06)", borderRadius: 0, overflow: "hidden" }}>
                <div style={{ height: "100%", width: `${downloadTask.progress}%`,
                  background: downloadTask.status === "failed" ? "#c44" :
                    downloadTask.status === "complete" ? "#5a5" : "#67c1f5",
                  borderRadius: 0, transition: reducedMotion ? "none" : "width 300ms ease" }} />
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", marginTop: 4 }}>
                <span style={{ fontSize: 12, color: "#8b929a" }}>
                  {downloadTask.file_name?.substring(0, 30)}
                </span>
                <span style={{ fontSize: 12, color: "#8b929a" }}>
                  {downloadTask.total > 0 ? `${formatBytes(downloadTask.completed)} / ${formatBytes(downloadTask.total)}` : `${downloadTask.progress}%`}
                </span>
              </div>
            </div>
          )}
        </div>

        {/* 底部固定操作栏：安装 + 稍后再玩 + 关闭（无禁用占位菜单） (U16/V08) */}
        <div className="nf-install-footer">
          <div style={{ flex: "1.2 1 0" }}>
            <DialogButtonPrimary
              ref={installBtnRef}
              onClick={handlePrimaryAction}
              onOKButton={handlePrimaryAction}
              onCancelButton={handleClose}
              onGamepadDirection={onInstallNav}
              disabled={downloading || (taskAction.actionKind === "install" && !preflightView.canInstall) || taskAction.disabledInstall}
              style={{ width: "100%" }}
            >
              {downloading
                ? "正在提交（可后台继续）…"
                : taskAction.actionKind !== "install"
                  ? taskAction.buttonLabel
                  : installDiscCount > 1
                    ? `安装全部 ${installDiscCount} 盘`
                    : (isEn ? "Install" : "安装")}
            </DialogButtonPrimary>
          </div>
          <div style={{ flex: "1 1 0" }}>
            <DialogButton
              ref={playLaterBtnRef}
              onClick={handleTogglePlayLater}
              onOKButton={handleTogglePlayLater}
              onCancelButton={handleClose}
              onGamepadDirection={onPlayLaterNav}
              disabled={savingPlayLater}
              style={{ width: "100%" }}
            >
              {savingPlayLater
                ? (isEn ? "Saving…" : "处理中…")
                : playLaterItemId
                  ? (isEn ? "Remove Play Later" : "取消稍后再玩")
                  : (isEn ? "Play Later" : "稍后再玩")}
            </DialogButton>
          </div>
          <div style={{ flex: "0.8 1 0" }}>
            <DialogButton
              ref={cancelBtnRef}
              onClick={() => handleClose()}
              onOKButton={handleClose}
              onCancelButton={handleClose}
              onGamepadDirection={onCancelNav}
              style={{ width: "100%" }}
            >
              {downloading ? "后台继续" : (isEn ? "Close" : "关闭")}
            </DialogButton>
          </div>
        </div>
      </div>
    </Focusable>
  );
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  let v = bytes;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(i > 0 ? 1 : 0)} ${units[i]}`;
}

function formatSpeed(bytesPerSec: number): string {
  if (!bytesPerSec || bytesPerSec <= 0) return "";
  return `${formatBytes(bytesPerSec)}/s`;
}

const OVERLAY_CSS = `
.nf-overlay-on{background:rgba(8,12,18,0.72)!important}
.nf-install-card-inner{position:relative;width:100%;height:100%;overflow:hidden;z-index:1}
.nf-install-card-cover{width:100%;height:100%}
.nf-install-cover-fb{width:100%;height:100%;display:flex;align-items:center;justify-content:center;font-size:48px;color:rgba(255,255,255,0.1);background:rgba(255,255,255,0.03)}
.nf-install-backdrop{position:absolute;inset:-14px;z-index:0;border-radius:0;background:radial-gradient(90% 70% at 30% 40%, rgba(90,150,190,.28), transparent 70%), linear-gradient(160deg, #1a2c3d 0%, #0e141b 72%)}
.nf-install-panel{position:fixed;top:0;left:50vw;right:3vw;bottom:0;display:flex;flex-direction:column;justify-content:center;padding:24px 0;z-index:999;pointer-events:none}
.nf-install-scroll{flex:1 1 auto;min-height:0;overflow-y:auto;padding-right:6px;pointer-events:auto;display:flex;flex-direction:column;justify-content:center}
.nf-install-footer{flex:0 0 auto;display:flex;gap:10px;padding-top:12px;pointer-events:auto;border-top:1px solid rgba(255,255,255,0.08)}
.nf-install-header-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.nf-install-status-badge{font-size:12px;font-weight:700;padding:3px 9px;border-radius:4px;border:1px solid rgba(131,207,255,0.45);background:rgba(26,159,255,0.16);color:#bfe6ff}
.nf-install-status-badge.is-failed,.nf-install-status-badge.is-needs_action{border-color:rgba(255,138,138,0.65);background:rgba(196,68,68,0.22);color:#ffd2d2}
.nf-install-status-badge.is-paused{border-color:rgba(245,166,35,0.65);background:rgba(245,166,35,0.18);color:#ffe0a3}
.nf-install-status-badge.is-installed{border-color:rgba(90,170,90,0.65);background:rgba(90,170,90,0.18);color:#c9f2c9}
.nf-install-title{font-size:24px;font-weight:700;color:#f4f8fc;margin:0 0 2px;letter-spacing:0.01em;line-height:1.25;max-height:60px;overflow:hidden}
.nf-install-title-en{font-size:14px;color:#9aa4b0;margin-bottom:12px;line-height:1.35}
.nf-install-tags{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px}
.nf-install-tag{display:flex;flex-direction:column;gap:2px;padding:6px 12px;background:rgba(255,255,255,0.04);border-radius:0;border:1px solid rgba(255,255,255,0.08);min-width:0}
.nf-install-tag-label{font-size:11px;color:#8b929a;text-transform:uppercase;letter-spacing:0.05em;line-height:1.1}
.nf-install-tag-value{font-size:14px;font-weight:600;color:#dce5ef;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.nf-install-size-block{padding:12px 14px;background:rgba(255,255,255,0.03);border-radius:0;border:1px solid rgba(255,255,255,0.06);margin-bottom:8px}
.nf-install-size-row{display:flex;align-items:center;justify-content:space-between;padding:4px 0}
.nf-install-size-row+.nf-install-size-row{border-top:1px solid rgba(255,255,255,0.05)}
.nf-install-size-label{font-size:14px;color:#9aa4b0}
.nf-install-size-value{font-size:15px;font-weight:600;color:#e4ebf2}
`;
