import { useCatalogRevision } from "./catalogUpdates";
import { useCardColumns, ActionButton as ButtonItem } from "./ui";
/* ═══════════════════════════════════════════
   NewFreedeck — 模拟器平台游戏网格
   ═══════════════════════════════════════════ */

import { SteamSpinner, Focusable } from "@decky/ui";
import { useState, useEffect, useMemo, useRef, useCallback } from "react";
import { getPlatformGames } from "./api";
import { GameCard, getLibraryFocusClassName } from "./library/GameCard";
import { DIR_UP, focusNavigableElementWithRetry, resolveGridNavigation } from "./library/focus";
import { computeCardWindow, computeLoadMoreFocusIndex, deriveCatalogViewPhase, getLibraryTabState, patchLibraryTabState, resolveFocusedCardIndex } from "./libraryState";
import type { CatalogItem } from "./api";

const GRID_CARD_W = 133;
const GRID_GAP = 24;
const PAGE_SIZE = 25;

export const EMU_PLATFORM_CSS = `
.freedeck-emu-platform-grid {
  width: 100%;
}
.freedeck-emu-platform-grid .freedeck-emu-platform-grid-stage {
  width: 100%;
  max-width: 806px;
  margin: 0 auto;
  padding: 0 4px 20px;
  box-sizing: border-box;
}
`;

const LOAD_MORE_IDX = -1;

export function EmuPlatformGrid({ platform, onOpen }: {
  platform: string;
  onOpen: (item: CatalogItem, el: HTMLElement) => void;
}) {
  const catalogRevision = useCatalogRevision();
  const { gridRef, columns: GRID_COLS } = useCardColumns();
  const [games, setGames] = useState<CatalogItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const generation = useRef(0);
  const busyRef = useRef(false);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const tabKey = `emu:${platform}`;
  const [anchorIndex, setAnchorIndex] = useState(() => getLibraryTabState(tabKey).anchorIndex);
  const lastFocusedColRef = useRef(0);
  const cardRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const platformCacheRef = useRef<Map<string, { games: CatalogItem[]; total: number; page: number; hasMore: boolean }>>(new Map());
  const pendingRestoreIndexRef = useRef<number | null>(null);

  const gameCount = games.length;
  const loadMoreActive = hasMore && !loadingMore;
  const cardWindow = useMemo(
    () => computeCardWindow(gameCount, anchorIndex, GRID_COLS),
    [gameCount, anchorIndex, GRID_COLS],
  );
  const visibleGames = useMemo(
    () => games.slice(cardWindow.start, cardWindow.end),
    [games, cardWindow.start, cardWindow.end],
  );

  useEffect(() => {
    platformCacheRef.current.clear();
    setRevision(value => value + 1);
  }, [catalogRevision]);

  // 聚焦辅助
  const focusEl = useCallback((idx: number) => {
    setAnchorIndex(idx);
    return focusNavigableElementWithRetry(() => {
      const wrapper = cardRefs.current.get(idx);
      return wrapper?.querySelector(".freedeck-library-grid-card-button") as HTMLElement | null;
    });
  }, []);

  const restoreFocusedCard = useCallback((idx: number | null) => {
    if (idx == null || gameCount <= 0) return false;
    const safe = Math.max(0, Math.min(idx, gameCount - 1));
    return focusEl(safe);
  }, [focusEl, gameCount]);

  useEffect(() => {
    const token = ++generation.current;
    busyRef.current = false; setLoadingMore(false); setError("");
    const saved = getLibraryTabState(tabKey);
    const cached = platformCacheRef.current.get(platform);
    if (cached) {
      setGames(cached.games); setHasMore(cached.hasMore); setPage(cached.page); setLoading(false);
      if (saved.focusedGameId || saved.anchorIndex > 0) {
        const idx = resolveFocusedCardIndex(cached.games, saved.focusedGameId, saved.anchorIndex);
        if (idx >= 0) setTimeout(() => focusEl(idx), 40);
      }
      return () => { ++generation.current; };
    }
    setPage(1); setHasMore(false); setLoading(true);
    getPlatformGames({ platform, page: 1, page_size: PAGE_SIZE }).then(r => {
      if (token !== generation.current) return;
      if (r.status !== "success" || !r.data) throw new Error(r.message || "目录加载失败");
      const data = r.data;
      platformCacheRef.current.set(platform, { games: data.games, total: data.total, page: 1, hasMore: data.has_more });
      setGames(data.games); setHasMore(data.has_more);
      if (saved.focusedGameId || saved.anchorIndex > 0) {
        const idx = resolveFocusedCardIndex(data.games, saved.focusedGameId, saved.anchorIndex);
        if (idx >= 0) setTimeout(() => focusEl(idx), 40);
      }
    }).catch(e => { if (token === generation.current) setError(e?.message || "加载失败"); })
      .finally(() => { if (token === generation.current) setLoading(false); });
    return () => { ++generation.current; };
  }, [platform, revision, tabKey, focusEl]);

  const loadMore = useCallback(async () => {
    if (busyRef.current || !hasMore) return;
    const token = generation.current;
    busyRef.current = true; setLoadingMore(true); setError("");
    const next = page + 1;
    try {
      const r = await getPlatformGames({ platform, page: next, page_size: PAGE_SIZE });
      if (token !== generation.current) return;
      if (r.status !== "success" || !r.data) throw new Error(r.message || "加载更多失败");
      const merged = [...games, ...r.data.games];
      if (r.data.games.length) {
        pendingRestoreIndexRef.current = computeLoadMoreFocusIndex(
          games.length, r.data.games.length, lastFocusedColRef.current, GRID_COLS,
        );
      }
      platformCacheRef.current.set(platform, { games: merged, total: r.data.total, page: next, hasMore: r.data.has_more });
      setGames(merged); setPage(next); setHasMore(r.data.has_more);
    } catch (e: any) { if (token === generation.current) setError(e?.message || "加载更多失败"); }
    finally { if (token === generation.current) { busyRef.current = false; setLoadingMore(false); } }
  }, [page, hasMore, platform, games, GRID_COLS]);

  // 加载完成后恢复焦点到匹配列的新卡片 (U08)
  useEffect(() => {
    if (loadingMore) return;
    if (pendingRestoreIndexRef.current == null) return;
    const restoreIndex = pendingRestoreIndexRef.current;
    pendingRestoreIndexRef.current = null;
    restoreFocusedCard(restoreIndex);
  }, [games.length, loadingMore, restoreFocusedCard]);

  const handleCardFocus = useCallback((idx: number) => {
    lastFocusedColRef.current = idx % Math.max(1, GRID_COLS);
    setAnchorIndex(idx);
    const g = games[idx];
    patchLibraryTabState(tabKey, { anchorIndex: idx, focusedGameId: g?.game_id || "" });
  }, [GRID_COLS, games, tabKey]);

  const onNavigate = useCallback((idx: number, btn: number) => {
    const nav = resolveGridNavigation({
      index: idx,
      count: gameCount,
      columns: GRID_COLS,
      button: btn,
      loadMoreIndex: LOAD_MORE_IDX,
      hasLoadMore: loadMoreActive,
    });
    if (nav.type === "card") return focusEl(nav.index);
    if (nav.type === "load_more") return focusEl(LOAD_MORE_IDX);
    return false;
  }, [gameCount, GRID_COLS, loadMoreActive, focusEl]);

  const onCardOpen = useCallback((item: CatalogItem) => {
    for (const [idx, el] of cardRefs.current)
      if (el && games[idx]?.game_id === item.game_id) { onOpen(item, el); return; }
  }, [games, onOpen]);

  const phase = deriveCatalogViewPhase({ loading, error, count: gameCount });

  if (phase === "loading") return (
    <div className="freedeck-emu-platform-grid">
      {platform === "switch" && <p className="nfd-muted">含 Switch 自制游戏；获取方式与兼容性请查看游戏详情。</p>}
      <div style={{ display:"flex",justifyContent:"center",padding:60 }}>
        <SteamSpinner style={{width:40,height:40}} />
      </div>
    </div>
  );

  if (phase === "error") return <div role="alert" style={{ padding: 40 }}>{error}
    <ButtonItem onClick={() => { platformCacheRef.current.delete(platform); setRevision(v => v + 1); }}>重试</ButtonItem>
  </div>;

  if (phase === "empty") return (
    <div className="freedeck-emu-platform-grid">
      {platform === "switch" && <p className="nfd-muted">含 Switch 自制游戏；获取方式与兼容性请查看游戏详情。</p>}
      <div style={{ display:"flex",justifyContent:"center",padding:60,color:"#8b929a",fontSize:13 }}>暂无游戏</div>
    </div>
  );

  const focusClass = getLibraryFocusClassName();

  return (
    <div className="freedeck-emu-platform-grid">
      {platform === "switch" && <p className="nfd-muted">含 Switch 自制游戏；获取方式与兼容性请查看游戏详情。</p>}
      {error && <div role="alert">{error}<ButtonItem onClick={loadMore}>重试加载更多</ButtonItem></div>}
      <div className="freedeck-emu-platform-grid-stage">
        {cardWindow.topSpacerPx > 0 && <div style={{ height: cardWindow.topSpacerPx }} aria-hidden="true" />}
        <div ref={gridRef} style={{
          display: "grid",
          gridTemplateColumns: `repeat(${GRID_COLS}, ${GRID_CARD_W}px)`,
          columnGap: GRID_GAP, rowGap: 37, justifyContent: "center",
          padding: "20px 0 40px",
        }}>
          {visibleGames.map((item, localIdx) => {
            const globalIdx = cardWindow.start + localIdx;
            return (
              <GameCard key={item.game_id || globalIdx} item={item} gridIndex={globalIdx}
                columns={GRID_COLS} priority={globalIdx < 20}
                onNavigate={onNavigate} onOpen={onCardOpen} cardRefs={cardRefs}
                onFocusIndex={handleCardFocus} />
            );
          })}
          {hasMore && (
            <div
              ref={(el) => { if (el) cardRefs.current.set(LOAD_MORE_IDX, el); }}
              className="freedeck-library-grid-card freedeck-library-load-more-card"
              style={{ position: "relative", width: GRID_CARD_W, height: 200 }}
            >
              <Focusable
                className="freedeck-library-grid-card-button"
                focusClassName={focusClass || undefined}
                onClick={loadingMore ? undefined : loadMore}
                onOKButton={loadingMore ? undefined : loadMore}
                onOKActionDescription={loadingMore ? undefined : "加载更多"}
                onGamepadDirection={(e: CustomEvent) => {
                  const btn = Number(e?.detail?.button ?? -1);
                  if (btn === DIR_UP) {
                    const end = gameCount - 1;
                    const width = Math.max(1, GRID_COLS);
                    const last = end - (end % width - lastFocusedColRef.current + width) % width;
                    if (last >= 0) {
                      focusEl(last);
                      e.preventDefault?.();
                    }
                  }
                }}
                style={{
                  width: "100%", height: "200px", minHeight: "200px", maxHeight: "200px",
                  padding: 0, borderRadius: 0, border: "none",
                  background: "transparent", display: "block",
                  pointerEvents: loadingMore ? "none" : "auto",
                  opacity: loadingMore ? 0.6 : 1,
                } as any}
              >
                <div className="freedeck-library-grid-card-frame freedeck-library-load-more-card-frame"
                  style={{ width: "100%", height: "100%" }}>
                  <div className="freedeck-library-load-more-card-inner">
                    <div className="freedeck-library-load-more-card-title">
                      {loadingMore ? "加载中..." : "加载更多"}
                    </div>
                    <div className="freedeck-library-load-more-card-subtitle">
                      {loadingMore ? "请稍候" : "继续获取更多资源"}
                    </div>
                  </div>
                </div>
              </Focusable>
            </div>
          )}
        </div>
        {cardWindow.bottomSpacerPx > 0 && <div style={{ height: cardWindow.bottomSpacerPx }} aria-hidden="true" />}
      </div>
    </div>
  );
}