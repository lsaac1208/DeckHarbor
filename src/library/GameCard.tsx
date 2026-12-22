/* ═══════════════════════════════════════════
   NewFreedeck — 游戏卡片 (任务徽标联动 + 比例适配构图 + 国际化)
   ═══════════════════════════════════════════ */

import { Focusable, gamepadDialogClasses } from "@decky/ui";
import { useState, useCallback, memo, useEffect, useRef } from "react";
import type { CatalogItem } from "../api";
import type { MutableRefObject } from "react";
import { resolveGameTaskAction } from "../downloadState";
import {
  getDownloadQueue,
  getInstalledGamesSnapshot,
  onDownloadChange,
  onInstalledGamesSnapshotChange,
} from "../downloadStore";
import { useI18n } from "../i18n";

export function getLibraryFocusClassName(): string {
  const c = gamepadDialogClasses as Record<string, string> | undefined;
  const bg = c?.["ItemFocusAnim-darkGrey"] || c?.["ItemFocusAnim-darkerGrey"] || "";
  const anim = c?.focusAnimation || "";
  return [bg, anim, "freedeck-library-grid-card-focus-state"].filter(Boolean).join(" ");
}

/** 封面比例分类：竖版海报 cover 裁剪，横图与方图 contain 居中避免关键元素裁切 (V06) */
export function classifyCoverFraming(naturalWidth: number, naturalHeight: number): "portrait" | "contain" {
  if (!naturalWidth || !naturalHeight || naturalHeight <= 0) return "portrait";
  const ratio = naturalWidth / naturalHeight;
  return ratio < 0.85 ? "portrait" : "contain";
}

function useGameCardStatusBadge(item: CatalogItem) {
  const compute = useCallback(() => {
    const res = resolveGameTaskAction(item, getDownloadQueue(), getInstalledGamesSnapshot());
    return { state: res.state, badgeText: res.badgeText };
  }, [item]);
  const [badge, setBadge] = useState(compute);
  useEffect(() => {
    const sync = () => {
      const next = compute();
      setBadge((prev) => (prev.state === next.state && prev.badgeText === next.badgeText ? prev : next));
    };
    sync();
    const offQueue = onDownloadChange(sync);
    const offInstalled = onInstalledGamesSnapshotChange(sync);
    return () => {
      offQueue();
      offInstalled();
    };
  }, [compute]);
  return badge;
}

export const GameCard = memo(function GameCard(props: {
  item: CatalogItem;
  gridIndex: number;
  columns: number;
  priority: boolean;
  onNavigate: (idx: number, button: number) => boolean;
  onOpen: (item: CatalogItem) => void;
  cardRefs: MutableRefObject<Map<number, HTMLDivElement>>;
  onFocusIndex?: (idx: number) => void;
  onButtonDown?: ((idx: number, button: number) => boolean) | null;
}) {
  const { item, gridIndex, columns, priority, onNavigate, onOpen, cardRefs, onFocusIndex, onButtonDown } = props;
  const { t } = useI18n();
  const [sideLeft, setSideLeft] = useState(false);
  const [imgErr, setImgErr] = useState(false);
  const [coverFit, setCoverFit] = useState<"portrait" | "contain">("portrait");
  const rootRef = useRef<HTMLDivElement>(null);
  const taskBadge = useGameCardStatusBadge(item);

  const cover = !imgErr ? (item.cover_url || "") : "";
  const title = item.title_zh || item.title || "";
  const subtitle = title !== item.title_en && item.title_en ? item.title_en : "";
  const size = item.size_text || "";

  useEffect(() => {
    setImgErr(false);
    setCoverFit("portrait");
  }, [item.cover_url]);

  const onFocus = useCallback(() => {
    setSideLeft(gridIndex % columns === columns - 1);
    onFocusIndex?.(gridIndex);
  }, [columns, gridIndex, onFocusIndex]);

  useEffect(() => {
    if (rootRef.current) cardRefs.current.set(gridIndex, rootRef.current);
    return () => { cardRefs.current.delete(gridIndex); };
  }, [gridIndex, cardRefs]);

  return (
    <div
      ref={rootRef}
      className="freedeck-library-grid-card"
      data-game-id={item.game_id || ""}
      onFocusCapture={onFocus}
      onMouseEnter={onFocus}
      style={{ position: "relative" }}
    >
      <Focusable
        className="freedeck-library-grid-card-button"
        focusClassName={getLibraryFocusClassName() || undefined}
        onFocus={() => { onFocus(); }}
        onBlur={() => {}}
        onOKButton={() => onOpen(item)}
        onClick={() => onOpen(item)}
        onOKActionDescription={t("card.select")}
        onGamepadDirection={(e: CustomEvent) => {
          const btn = Number(e?.detail?.button ?? -1);
          if (btn >= 0 && onNavigate(gridIndex, btn)) {
            e.preventDefault?.();
            e.stopPropagation?.();
          }
        }}
        onButtonDown={(e: CustomEvent) => {
          const btn = Number(e?.detail?.button ?? -1);
          if (btn >= 0 && onButtonDown?.(gridIndex, btn)) {
            e.preventDefault?.();
            e.stopPropagation?.();
          }
        }}
        style={{
          width: "100%", height: "200px", minHeight: "200px", maxHeight: "200px",
          padding: "0", overflow: "visible", borderRadius: "0", border: "none",
          background: "transparent", boxShadow: "none", display: "block",
          cursor: "pointer", textAlign: "left",
          transition: "background 210ms ease",
        } as any}
      >
        <div className="freedeck-library-grid-card-frame">
          {/* 封面 */}
          <div className={`freedeck-library-grid-card-cover-wrap${coverFit === "contain" ? " is-contain" : ""}`}>
            {cover ? (
              <img
                className={`freedeck-library-grid-card-cover${coverFit === "contain" ? " is-contain" : ""}`}
                src={cover}
                alt={title}
                loading={priority ? "eager" : "lazy"}
                decoding="async"
                referrerPolicy="no-referrer"
                onLoad={(e) => {
                  const img = e.currentTarget;
                  setCoverFit(classifyCoverFraming(img.naturalWidth, img.naturalHeight));
                }}
                onError={() => setImgErr(true)}
              />
            ) : (
              <CoverFallback title={title} />
            )}
            {taskBadge.badgeText && (
              <div className={`nfd-card-task-badge is-${taskBadge.state}`}>
                {taskBadge.badgeText}
              </div>
            )}
          </div>

          {/* 侧边信息 */}
          <div className={`freedeck-library-grid-card-sideinfo${sideLeft ? " is-sideinfo-left" : ""}`}>
            <div className="freedeck-library-grid-card-sideinfo-title">{title || "-"}</div>
            {subtitle && <div className="freedeck-library-grid-card-sideinfo-subtitle">{subtitle}</div>}
            {size && <div className="freedeck-library-grid-card-sideinfo-size">{`${t("card.storage")} ${size}`}</div>}
            {(item as any).multi_disc && (
              <div style={{ fontSize: 11, color: "rgba(236,242,247,.72)", marginTop: 2 }}>
                {t("card.discs", { count: (item as any).disc_count })}
              </div>
            )}
            {(item as any).grouped && !(item as any).multi_disc && (
              <div style={{ fontSize: 11, color: "rgba(236,242,247,.72)", marginTop: 2 }}>
                {t("card.variants", { count: (item as any).variant_count })}
              </div>
            )}
          </div>
        </div>
      </Focusable>
    </div>
  );
});

export function CoverFallback({ title }: { title: string }) {
  const cleanTitle = title.trim();
  const letter = Array.from(cleanTitle)[0] || "?";
  const hue = ((letter.codePointAt(0) || 210) * 17) % 36 + 196;
  return (
    <div
      className="freedeck-library-grid-card-fallback"
      aria-hidden="true"
      style={{ background: `linear-gradient(165deg, hsl(${hue} 42% 36%), #152433)` }}
    >
      <span className="freedeck-fallback-glyph">{letter}</span>
      {cleanTitle && <span className="freedeck-fallback-title">{cleanTitle}</span>}
    </div>
  );
}

export const LoadMoreCard = memo(function LoadMoreCard(props: {
  loading: boolean;
  onOpen: () => void;
}) {
  const { t } = useI18n();
  const focusClass = getLibraryFocusClassName();
  return (
    <div className="freedeck-library-grid-card freedeck-library-load-more-card" style={{ position: "relative" }}>
      <Focusable
        className="freedeck-library-grid-card-button"
        focusClassName={focusClass || undefined}
        onOKButton={props.onOpen}
        onOKActionDescription={t("card.loadMore")}
        style={{
          width: "100%", height: "200px", minHeight: "200px", maxHeight: "200px",
          padding: "0", overflow: "visible", borderRadius: "0",
          background: "transparent", display: "block",
          pointerEvents: props.loading ? "none" : "auto",
          opacity: props.loading ? 0.92 : 1,
        } as any}
      >
        <div className="freedeck-library-grid-card-frame freedeck-library-load-more-card-frame">
          <div className="freedeck-library-load-more-card-inner">
            <div className="freedeck-library-load-more-card-title">
              {props.loading ? t("card.loading") : t("card.loadMore")}
            </div>
            <div className="freedeck-library-load-more-card-subtitle">
              {t("card.loadMoreSub")}
            </div>
          </div>
        </div>
      </Focusable>
    </div>
  );
});
