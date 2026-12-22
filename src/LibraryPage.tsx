import CatalogSourcesPanel from "./CatalogSourcesPanel";
import { commitCatalogRefresh, useCatalogRevision, usePendingCatalogUpdate } from "./catalogUpdates";
import { useCardColumns, PageShell, PageTabs, ActionButton as ButtonItem, SelectField as DropdownItem, Section as PanelSection } from "./ui";
import LibraryDashboard from "./LibraryDashboard";
import { EMU_MANAGER_ROUTE } from "./routes";
import { Navigation } from "@decky/ui";
/* ═══════════════════════════════════════════
   NewFreedeck — 游戏库 (Tab 状态保留 + 统一检索 + 窗口化焦点)
   ═══════════════════════════════════════════ */

import { SteamSpinner, Focusable, TextField } from "@decky/ui";
import { toaster } from "@decky/api";
import { useState, useEffect, useMemo, useRef, useCallback } from "react";
import { getShelfGames, getPlatformGames, getCuratedShelf, listCatalog, playLaterList, playLaterRemove, playLaterAdd } from "./api";
import { ShelfView, useNearViewport } from "./library/ShelfView";
import { CoverFallback, GameCard, getLibraryFocusClassName } from "./library/GameCard";
import { InstallOverlay } from "./library/InstallOverlay";
import { EmulatorTab } from "./EmulatorTab";
import type { EmulatorMode } from "./EmulatorTab";
import { EmuPlatformGrid, EMU_PLATFORM_CSS } from "./EmuPlatformTab";
import {
  DIR_DOWN,
  DIR_LEFT,
  DIR_RIGHT,
  DIR_UP,
  focusNavigableElement,
  focusNavigableElementWithRetry,
  focusSearchField,
  prefersReducedMotion,
  resolveGridNavigation,
} from "./library/focus";
import {
  computeCardWindow,
  computeLoadMoreFocusIndex,
  deriveCatalogViewPhase,
  getLibraryTabState,
  patchLibraryTabState,
  resolveFocusedCardIndex,
} from "./libraryState";
import { LIBRARY_CSS, FOCUS_TRIGGER_CSS } from "./styles";
import type { CatalogItem, DownloadTask, PlayLaterItem } from "./api";
import { upsertDownload } from "./downloadStore";
import { getDownloadPoller } from "./downloadPoller";
import { useI18n } from "./i18n";

const TAB_ORDER = ["installed", "home", "pc", "emulator", "search", "later", "sources"];
const TAB_META_ZH: Record<string, string> = {
  installed: "我的游戏", home: "发现", pc: "PC游戏", emulator: "模拟器游戏", search: "搜索与目录", later: "稍后再玩", sources: "来源",
};
const TAB_META_EN: Record<string, string> = {
  installed: "My Games", home: "Discover", pc: "PC Games", emulator: "Emulators", search: "Catalog & Search", later: "Play Later", sources: "Sources",
};

const EMU_PLATFORM_TABS: { id: EmulatorMode; title: string }[] = [
  { id: "ps1", title: "PS1" },
  { id: "ps2", title: "PS2" },
  { id: "ps3", title: "PS3" },
  { id: "psp", title: "PSP" },
  { id: "switch", title: "Switch" },
  { id: "3ds", title: "3DS" },
  { id: "gba", title: "GBA" },
  { id: "nds", title: "NDS" },
  { id: "fc", title: "FC" },
  { id: "md", title: "MD" },
];

/* ═══════════════════════════════════════════
   LibraryPage
   ═══════════════════════════════════════════ */

export default function LibraryPage({ initialPlatform }: { initialPlatform?: EmulatorMode } = {}) {
  const { locale } = useI18n();
  const isEn = locale === "en";
  const tabMeta = isEn ? TAB_META_EN : TAB_META_ZH;
  const catalogRevision = useCatalogRevision();
  const pendingCatalogUpdate = usePendingCatalogUpdate();
  const [sourceFilter, setSourceFilter] = useState(() => getLibraryTabState("search").source || "all");
  const [refreshKey, setRefreshKey] = useState(0);
  const [tab, setTab] = useState(initialPlatform ? "emulator" : "home");
  const [mode, setMode] = useState<"normal" | "emulator">(initialPlatform ? "emulator" : "normal");
  const [activeEmuPlatform, setActiveEmuPlatform] = useState<EmulatorMode>(initialPlatform || "ps1");
  const [games, setGames] = useState<CatalogItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadError, setLoadError] = useState("");
  const loadGeneration = useRef(0);
  const moreBusy = useRef(false);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const cacheRef = useRef<Map<string, { games: CatalogItem[]; page: number; hasMore: boolean }>>(new Map());

  const [selectedGame, setSelectedGame] = useState<CatalogItem | null>(null);
  const [sourceRect, setSourceRect] = useState<DOMRect | null>(null);
  const [overlayToken, setOverlayToken] = useState(0);
  const overlayTokenRef = useRef(0);
  const lastFocusedCardRef = useRef<HTMLElement | null>(null);

  const handleOpen = useCallback((item: CatalogItem, el: HTMLElement) => {
    const token = ++overlayTokenRef.current;
    lastFocusedCardRef.current = el.closest(".freedeck-library-grid-card") as HTMLElement | null;
    setOverlayToken(token);
    setSourceRect(el.getBoundingClientRect());
    setSelectedGame(item);
  }, []);
  const handleClose = useCallback((closedToken?: number) => {
    if (typeof closedToken === "number" && closedToken !== overlayTokenRef.current) return;
    setSelectedGame(null);
    setSourceRect(null);
    const restoreEl = lastFocusedCardRef.current;
    if (restoreEl) {
      lastFocusedCardRef.current = null;
      const delay = prefersReducedMotion() ? 0 : 80;
      if (delay === 0) focusNavigableElement(restoreEl);
      else setTimeout(() => focusNavigableElement(restoreEl), delay);
    }
  }, []);

  const handleEnterEmulatorMode = useCallback((platform: EmulatorMode) => {
    setMode("emulator");
    setActiveEmuPlatform(platform);
  }, []);

  const handleStartDownload = useCallback(async (task: DownloadTask, coverUrl: string) => {
    setSelectedGame(null); setSourceRect(null);
    const initial = { ...task, cover_url: coverUrl } as any;
    upsertDownload(initial, coverUrl);
    getDownloadPoller().addTask(task.task_id, coverUrl);
  }, []);

  const handleCancelDownload = useCallback(async (taskId: string) => {
    await getDownloadPoller().cancelTask(taskId);
  }, []);

  // 页面挂载时恢复进行中的下载轮询
  useEffect(() => {
    const poller = getDownloadPoller();
    void poller.resumeAll();
    return () => { poller.stopIfIdle(); };
  }, []);

  // 模拟器模式返回普通模式的处理函数
  const handleEmulatorBack = useCallback(() => {
    setMode("normal");
    setTab("emulator");
  }, []);

  const PAGE_SIZE = 25;

  const loadFirst = useCallback(async (key: "home" | "pc") => {
    const generation = ++loadGeneration.current;
    moreBusy.current = false;
    setLoadingMore(false);
    setLoadError("");
    const cached = cacheRef.current.get(key);
    if (cached) {
      setGames(cached.games); setPage(cached.page); setHasMore(cached.hasMore); setLoading(false);
      return;
    }
    setPage(1); setHasMore(false); setLoading(true);
    try {
      const r = key === "home"
        ? await getShelfGames({ limit: 24 })
        : await getPlatformGames({ platform: "pc", page: 1, page_size: PAGE_SIZE });
      if (generation !== loadGeneration.current) return;
      if (r?.status !== "success" || !r.data) throw new Error(r?.message || "游戏目录加载失败");
      const entry = { games: r.data.games, page: 1, hasMore: "has_more" in r.data && Boolean(r.data.has_more) };
      cacheRef.current.set(key, entry);
      setGames(entry.games); setHasMore(entry.hasMore);
    } catch (e: any) {
      if (generation === loadGeneration.current) setLoadError(e?.message || "游戏目录加载失败");
    } finally {
      if (generation === loadGeneration.current) setLoading(false);
    }
  }, [refreshKey]);

  const loadPcMore = useCallback(async () => {
    if (moreBusy.current || !hasMore) return;
    const generation = loadGeneration.current;
    moreBusy.current = true; setLoadingMore(true); setLoadError("");
    const next = page + 1;
    try {
      const r = await getPlatformGames({ platform: "pc", page: next, page_size: PAGE_SIZE });
      if (generation !== loadGeneration.current) return;
      if (r?.status !== "success" || !r.data) throw new Error(r?.message || "加载更多失败");
      const merged = [...games, ...r.data.games];
      cacheRef.current.set("pc", { games: merged, page: next, hasMore: r.data.has_more });
      setGames(merged); setHasMore(r.data.has_more); setPage(next);
    } catch (e: any) {
      if (generation === loadGeneration.current) setLoadError(e?.message || "加载更多失败");
    } finally {
      if (generation === loadGeneration.current) { moreBusy.current = false; setLoadingMore(false); }
    }
  }, [page, hasMore, games]);

  useEffect(() => {
    if (tab === "home" || tab === "pc") void loadFirst(tab);
    else { setLoading(false); setLoadError(""); }
    return () => { ++loadGeneration.current; };
  }, [tab, loadFirst]);

  const spinner = <div style={{ display: "flex", justifyContent: "center", padding: 60 }}><SteamSpinner style={{ width: 40, height: 40 }} /></div>;
  const empty = <div style={{ padding: 40, textAlign: "center" }}>暂无游戏，请稍后刷新目录</div>;
  const showSpinner = loading && games.length === 0;

  // Tab 切换后聚焦第一个内容元素
  const tabFocusIndexRef = useRef<number>(0);
  const handleShowTab = useCallback((id: string) => {
    if (tab !== id) { setGames([]); tabFocusIndexRef.current = 0; } // 切 tab 时重置
    setTab(id);
  }, [tab]);

  useEffect(() => {
    cacheRef.current.clear();
    if (!games.length) setRefreshKey(value => value + 1);
  }, [catalogRevision]);

  const normalTabs = TAB_ORDER.map(id => ({
    id, title: tabMeta[id] || id,
    content: (id === "home" || id === "pc") && showSpinner ? spinner
      : (id === "home" || id === "pc") && loadError && games.length === 0 ? (
        <PanelSection>
          <div role="alert">{loadError}</div>
          <ButtonItem onClick={() => { cacheRef.current.delete(id); void loadFirst(id as "home" | "pc"); }}>
            {isEn ? "Retry" : "重试"}
          </ButtonItem>
        </PanelSection>
      )
      : id === "installed" ? <LibraryDashboard />
      : id === "home" ? <HomeTab games={games} onOpen={handleOpen} initialFocus={tabFocusIndexRef.current === 0} onInitialFocused={() => { tabFocusIndexRef.current = 1; }} />
      : id === "pc" ? <GridTab games={games} hasMore={hasMore} loadingMore={loadingMore} onLoadMore={loadPcMore} onOpen={handleOpen} autoFocusFirst={tabFocusIndexRef.current === 0} onAutoFocused={() => { tabFocusIndexRef.current = 1; }} />
      : id === "emulator" ? <EmulatorTab onOpen={handleOpen} onEnterEmulatorMode={handleEnterEmulatorMode} autoFocusFirst={tabFocusIndexRef.current === 0} onAutoFocused={() => { tabFocusIndexRef.current = 1; }} />
      : id === "search" ? <SearchPool key="search-unified" initialSource={sourceFilter} browse onOpen={handleOpen} />
      : id === "sources" ? <CatalogSourcesPanel onBrowse={source => {
        setSourceFilter(source);
        patchLibraryTabState("search", { source });
        setTab("search");
      }} />
      : id === "later" ? <PlayLaterTab onOpen={handleOpen} />
      : empty,
  }));

  const emuTabs = EMU_PLATFORM_TABS.map(p => ({
    id: p.id,
    title: p.title,
    content: <EmuPlatformGrid platform={p.id} onOpen={handleOpen} />,
  }));

  const tabs = mode === "normal" ? normalTabs : emuTabs;

  return (
    <PageShell className="nf-library-root">
      <style>{LIBRARY_CSS}{FOCUS_TRIGGER_CSS}{EMU_PLATFORM_CSS}{NF_CSS}</style>

      {mode === "emulator" && <div style={{ display: "flex", gap: 12, padding: "0 16px" }}>
        <ButtonItem onClick={handleEmulatorBack}>{isEn ? "Back to Platforms" : "返回全部平台"}</ButtonItem>
        <ButtonItem onClick={() => Navigation.Navigate(EMU_MANAGER_ROUTE)}>{isEn ? "Manage Emulators / Import ROM" : "管理模拟器 / 导入 ROM"}</ButtonItem>
      </div>}
      <div className="nfd-catalog-toolbar">
        <span className="nfd-muted">
          {pendingCatalogUpdate
            ? (isEn ? "New catalog updates ready in background." : "后台已获取新目录内容，可按需更新视图")
            : (isEn ? "Local catalog first · background updates won't interrupt focus" : "本地目录优先 · 后台更新不打断当前浏览")}
        </span>
        <div style={{ display: "flex", gap: 8 }}>
          {pendingCatalogUpdate && (
            <ButtonItem className="is-primary" onClick={() => commitCatalogRefresh()}>
              {isEn ? "View New Content" : "查看新增内容"}
            </ButtonItem>
          )}
          <ButtonItem onClick={() => { cacheRef.current.clear(); setRefreshKey(value => value + 1); commitCatalogRefresh(); }}>
            {isEn ? "Refresh Current View" : "刷新当前列表"}
          </ButtonItem>
        </div>
      </div>
      <PageTabs
        tabs={tabs}
        activeTab={mode === "normal" ? tab : activeEmuPlatform}
        onShowTab={(id: string) => {
          if (mode === "normal") handleShowTab(id);
          else setActiveEmuPlatform(id as EmulatorMode);
        }}
      />

      {loading && games.length > 0 && (
        <div style={{ position:"fixed",bottom:0,left:0,right:0,height:2,zIndex:100,
          background:"linear-gradient(90deg,transparent,#369ff4,transparent)",
          animation:"nf-loading-bar 1.2s ease-in-out infinite" }} />
      )}

      {selectedGame && sourceRect && (
        <InstallOverlay
          key={`${selectedGame.game_id}:${overlayToken}`}
          game={selectedGame}
          sourceRect={sourceRect}
          onClose={() => handleClose(overlayToken)}
          onStartDownload={handleStartDownload}
        />
      )}

      {/* 书架区 */}
    </PageShell>
  );
}

/* ═══════════════════════════════════════════
   HomeTab
   ═══════════════════════════════════════════ */

// 模拟器平台列表（用于首页书架）
const EMU_SHELVES = [
  { id: "switch", title: "Switch 精选与自制游戏" },
  { id: "gba", title: "GBA 精选" },
  { id: "ps1", title: "PS1 精选" },
  { id: "ps2", title: "PS2 精选" },
  { id: "psp", title: "PSP 精选" },
  { id: "nds", title: "NDS 精选" },
  { id: "3ds", title: "3DS 精选" },
  { id: "fc",  title: "FC 精选" },
  { id: "md",  title: "MD 精选" },
];

type ShelfRow = { title: string; items: CatalogItem[]; cardRefs: Map<number, HTMLDivElement> };

/* ── 资源池搜索组件 ──────────────────── */

const PLATFORM_OPTIONS = [
  { data: "all", label: "全部" },
  { data: "pc", label: "PC" },
  { data: "ps1", label: "PS1" },
  { data: "ps2", label: "PS2" },
  { data: "ps3", label: "PS3" },
  { data: "psp", label: "PSP" },
  { data: "switch", label: "Switch" },
  { data: "3ds", label: "3DS" },
  { data: "gba", label: "GBA" },
  { data: "nds", label: "NDS" },
  { data: "fc", label: "FC" },
  { data: "md", label: "MD" },
];

const DEFAULT_PLATFORM = "all";

const DEFAULT_GENRE = "all";
const DEFAULT_SOURCE = "all";

function SearchPool({ onOpen, browse = true, initialSource = DEFAULT_SOURCE }: { onOpen: (item: CatalogItem, el: HTMLElement) => void; browse?: boolean; initialSource?: string }) {
  const { locale } = useI18n();
  const isEn = locale === "en";
  const catalogRevision = useCatalogRevision();
  const initialState = getLibraryTabState("search");
  const [query, setQuery] = useState(initialState.query);
  const [platform, setPlatform] = useState(initialState.platform || DEFAULT_PLATFORM);
  const [genre, setGenre] = useState(initialState.genre || DEFAULT_GENRE);
  const [source, setSource] = useState(initialSource !== DEFAULT_SOURCE ? initialSource : (initialState.source || DEFAULT_SOURCE));
  const [results, setResults] = useState<CatalogItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [total, setTotal] = useState(0);
  const [genres, setGenres] = useState<string[]>([]);
  const [sources, setSources] = useState<string[]>([]);
  const [retry, setRetry] = useState(0);
  const { gridRef, columns } = useCardColumns();
  const cardWidth = 133;
  const [anchorIndex, setAnchorIndex] = useState(initialState.anchorIndex);
  const requestGeneration = useRef(0);
  const moreBusy = useRef(false);
  const resultsCountRef = useRef(0);
  const columnsRef = useRef(columns);
  columnsRef.current = columns;
  const lastFocusedColRef = useRef(0);
  const pendingRestoreIndexRef = useRef<number | null>(null);
  const didRestoreRef = useRef(false);
  const searchCardRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const searchInputRef = useRef<HTMLDivElement>(null);
  const dropdown1Ref = useRef<HTMLDivElement>(null);
  const dropdown2Ref = useRef<HTMLDivElement>(null);
  const dropdown3Ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    resultsCountRef.current = results.length;
  }, [results.length]);

  useEffect(() => {
    if (initialSource !== source && initialSource !== DEFAULT_SOURCE) {
      setSource(initialSource);
    }
  }, [initialSource]);

  useEffect(() => {
    patchLibraryTabState("search", { query, platform, genre, source });
  }, [query, platform, genre, source]);

  const fetchPage = useCallback(async (next: number, generation: number) => {
    try {
      const r = await listCatalog({ query: query.trim(), platform, genre, source, page: next, page_size: 50 });
      if (generation !== requestGeneration.current) return;
      if (r?.status !== "success" || !r.data) throw new Error(r?.message || (isEn ? "Catalog load failed" : "目录加载失败"));
      const items = r.data.items;
      if (next > 1 && items.length) {
        pendingRestoreIndexRef.current = computeLoadMoreFocusIndex(
          resultsCountRef.current, items.length, lastFocusedColRef.current, columnsRef.current,
        );
      }
      setResults(prev => next === 1 ? items : [...prev, ...items]);
      setPage(next); setHasMore(r.data.has_more); setTotal(r.data.total);
      setGenres(r.data.genres || []); setSources(r.data.sources || []);
      setError("");
    } catch (e: any) {
      if (generation === requestGeneration.current) setError(e?.message || (isEn ? "Catalog load failed, retry" : "目录加载失败，请重试"));
    } finally {
      if (generation === requestGeneration.current) {
        setLoading(false); setLoadingMore(false); moreBusy.current = false;
      }
    }
  }, [query, platform, genre, source, isEn]);

  useEffect(() => {
    const generation = ++requestGeneration.current;
    setResults([]); setHasMore(false); setTotal(0); setError("");
    setLoadingMore(false); moreBusy.current = false;
    if (!browse && !query.trim()) { setLoading(false); return; }
    setLoading(true);
    const timer = setTimeout(() => void fetchPage(1, generation), query.trim() ? 350 : 0);
    return () => { clearTimeout(timer); ++requestGeneration.current; };
  }, [fetchPage, browse, retry, catalogRevision]);

  const loadMore = () => {
    if (moreBusy.current || loading || !hasMore) return;
    moreBusy.current = true; setLoadingMore(true);
    void fetchPage(page + 1, requestGeneration.current);
  };

  // 打开卡片：从 refs 中找到对应 DOM 元素传给 onOpen（处理 InstallOverlay 定位）
  const onCardOpen = useCallback((item: CatalogItem) => {
    for (const [idx, el] of searchCardRefs.current) {
      if (el && results[idx]?.game_id === item.game_id) { onOpen(item, el); return; }
    }
  }, [results, onOpen]);

  // ── 导航辅助 ──
  const focusResultCard = useCallback((idx: number) => {
    setAnchorIndex(idx);
    const wrapper = searchCardRefs.current.get(idx);
    if (!wrapper) return false;
    return focusNavigableElementWithRetry(
      () => wrapper.querySelector(".freedeck-library-grid-card-button") as HTMLElement | null,
    );
  }, []);

  const focusSearchInput = useCallback(() => focusSearchField(searchInputRef.current), []);
  const focusFilterColumn = useCallback((col: number) => {
    const refs = [dropdown1Ref.current, dropdown2Ref.current, dropdown3Ref.current];
    const target = refs[Math.max(0, Math.min(refs.length - 1, col))];
    return focusNavigableElementWithRetry(() => target);
  }, []);

  const cardWindow = useMemo(
    () => computeCardWindow(results.length, anchorIndex, columns),
    [results.length, anchorIndex, columns],
  );
  const visibleResults = useMemo(
    () => results.slice(cardWindow.start, cardWindow.end),
    [results, cardWindow.start, cardWindow.end],
  );

  // 切回标签或刷新后恢复焦点到同一卡片 (U05/U13)；加载更多后恢复同列焦点 (U08)
  useEffect(() => {
    if (loading || loadingMore || results.length === 0) return;
    if (pendingRestoreIndexRef.current != null) {
      const target = Math.max(0, Math.min(results.length - 1, pendingRestoreIndexRef.current));
      pendingRestoreIndexRef.current = null;
      focusResultCard(target);
      return;
    }
    if (!didRestoreRef.current) {
      didRestoreRef.current = true;
      const saved = getLibraryTabState("search");
      if (saved.focusedGameId || saved.anchorIndex > 0) {
        const idx = resolveFocusedCardIndex(results, saved.focusedGameId, saved.anchorIndex);
        if (idx >= 0) focusResultCard(idx);
      }
    }
  }, [loading, loadingMore, results, focusResultCard]);

  const handleCardFocus = useCallback((idx: number) => {
    lastFocusedColRef.current = idx % Math.max(1, columns);
    setAnchorIndex(idx);
    patchLibraryTabState("search", {
      anchorIndex: idx,
      focusedGameId: results[idx]?.game_id || "",
    });
  }, [columns, results]);

  // 统一网格方向键导航：第一行上键回到对应筛选列，末行不失焦，LoadMore 回同列 (U06/U07)
  const onNavigateResults = useCallback((idx: number, btn: number) => {
    const nav = resolveGridNavigation({
      index: idx,
      count: results.length,
      columns,
      button: btn,
    });
    if (nav.type === "card") return focusResultCard(nav.index);
    if (nav.type === "header") return focusFilterColumn(nav.column) || focusSearchInput();
    return false;
  }, [results.length, columns, focusResultCard, focusFilterColumn, focusSearchInput]);

  const viewPhase = deriveCatalogViewPhase({
    loading,
    error,
    count: results.length,
    requireQuery: !browse,
    query,
  });

  return (
    <div style={{ minWidth: 0 }}>
      {/* 搜索栏 — TextField */}
      <div
        ref={searchInputRef}
        style={{ padding: "12px 0", flexShrink: 0, display: "flex", gap: 8, alignItems: "center" }}
        onKeyDown={(e: any) => {
          if (e.key === "ArrowDown" && !focusFilterColumn(0) && results.length) focusResultCard(0);
        }}
      >
        <div style={{ flex: 1, minWidth: 0 }}>
          <TextField
            label=""
            description=""
            value={query}
            onChange={(e: any) => setQuery(e?.target?.value || "")}
          />
        </div>
        {query && <ButtonItem onClick={() => setQuery("")}>{isEn ? "Clear" : "清除搜索"}</ButtonItem>}
      </div>

      {/* 筛选栏 — 平台 / 类型 / 来源 横向排列 */}
      <div style={{ padding: "0 0 10px", flexShrink: 0, display: "flex", gap: 8 }}>
        {[
          {
            ref: dropdown1Ref,
            label: isEn ? "Platform" : "平台",
            options: PLATFORM_OPTIONS,
            selected: platform,
            onSelect: (val: string) => setPlatform(val),
          },
          {
            ref: dropdown2Ref,
            label: isEn ? "Genre" : "类型",
            options: [{ data: "all", label: isEn ? "All" : "全部" }, ...genres.map(g => ({ data: g, label: g }))],
            selected: genre,
            onSelect: (val: string) => setGenre(val),
          },
          {
            ref: dropdown3Ref,
            label: isEn ? "Source" : "来源",
            options: [{ data: "all", label: isEn ? "All" : "全部" }, ...sources.map(s => ({ data: s, label: s === "t" ? "天翼云盘" : s }))],
            selected: source,
            onSelect: (val: string) => setSource(val),
          },
        ].map((flt, colIdx) => (
          <Focusable
            key={flt.label}
            ref={flt.ref}
            style={{ flex: 1, minWidth: 0 }}
            onGamepadDirection={(e: CustomEvent) => {
              const btn = Number(e?.detail?.button ?? -1);
              if (btn === DIR_UP) { focusSearchInput(); e.preventDefault?.(); return; }
              if (btn === DIR_DOWN && results.length > 0) {
                focusResultCard(Math.min(colIdx, results.length - 1));
                e.preventDefault?.();
              }
            }}
          >
            <DropdownItem
              label={flt.label}
              rgOptions={flt.options}
              selectedOption={flt.selected}
              onChange={(opt) => flt.onSelect(String(opt.data))}
              strDefaultLabel={isEn ? "All" : "全部"}
            />
          </Focusable>
        ))}
      </div>

      <div style={{ fontSize: 12, color: "#8b929a", paddingBottom: 8 }}>
        {isEn ? `${total} games · ${results.length} loaded` : `共 ${total} 款游戏 · 已显示 ${results.length} 款`}
      </div>
      {/* 互斥状态视图 (U12) */}
      <div style={{ paddingBottom: 40 }}>
        {viewPhase === "loading" ? (
          <div style={{ display: "flex", justifyContent: "center", padding: 40 }}>
            <SteamSpinner style={{ width: 32, height: 32 }} />
          </div>
        ) : viewPhase === "error" ? (
          <div role="alert" style={{ padding: 24, textAlign: "center" }}>
            <div style={{ marginBottom: 10 }}>{error}</div>
            <ButtonItem onClick={() => setRetry(v => v + 1)}>{isEn ? "Retry" : "重试"}</ButtonItem>
          </div>
        ) : viewPhase === "prompt" ? (
          <div style={{ textAlign: "center", padding: 60, color: "#8b929a", fontSize: 13 }}>
            {isEn ? "Enter a title or pick filters above" : "输入游戏名称或选择上方条件浏览"}
          </div>
        ) : viewPhase === "empty" ? (
          <div style={{ textAlign: "center", padding: 60, color: "#8b929a", fontSize: 13 }}>
            {isEn ? "No matching games found" : "未找到匹配的游戏"}
          </div>
        ) : (
          <>
            {error && <div role="alert" style={{ marginBottom: 10 }}>{error}<ButtonItem onClick={loadMore}>{isEn ? "Retry Load More" : "重试加载更多"}</ButtonItem></div>}
            {cardWindow.topSpacerPx > 0 && <div style={{ height: cardWindow.topSpacerPx }} aria-hidden="true" />}
            <div ref={gridRef} style={{
              display: "grid",
              gridTemplateColumns: `repeat(${columns}, ${cardWidth}px)`,
              justifyContent: "center",
              gap: 24,
            }}>
              {visibleResults.map((item, localIdx) => {
                const globalIdx = cardWindow.start + localIdx;
                return (
                  <GameCard
                    key={item.game_id || globalIdx}
                    item={item}
                    gridIndex={globalIdx}
                    columns={columns}
                    priority={globalIdx < 4}
                    onNavigate={onNavigateResults}
                    onOpen={onCardOpen}
                    onFocusIndex={handleCardFocus}
                    cardRefs={searchCardRefs}
                  />
                );
              })}
            </div>
            {cardWindow.bottomSpacerPx > 0 && <div style={{ height: cardWindow.bottomSpacerPx }} aria-hidden="true" />}
          </>
        )}
        {hasMore && viewPhase === "results" && !loading && (
          <ButtonItem disabled={loadingMore} onClick={loadMore}>{loadingMore ? (isEn ? "Loading…" : "加载中…") : (isEn ? "Load More" : "加载更多")}</ButtonItem>
        )}
      </div>
    </div>
  );
}

type HomeSlot =
  | { key: string; title: string; kind: "local" }
  | { key: string; title: string; kind: "public"; source: string }
  | { key: string; title: string; kind: "emu"; platform: string };

const HOME_SLOTS: HomeSlot[] = [
  { key: "steam", title: "Steam 官方免费游戏", kind: "public", source: "Steam 官方" },
  { key: "flathub", title: "Linux 免费游戏 · Flathub", kind: "public", source: "Flathub" },
  { key: "discover", title: "发现游戏", kind: "local" },
  ...EMU_SHELVES.map((shelf) => ({ key: shelf.id, title: shelf.title, kind: "emu" as const, platform: shelf.id })),
];

function HomeTab({ games, onOpen, initialFocus, onInitialFocused }: {
  games: CatalogItem[];
  onOpen: (item: CatalogItem, el: HTMLElement) => void;
  initialFocus: boolean;
  onInitialFocused: () => void;
}) {
  const catalogRevision = useCatalogRevision();
  const [failedIds, setFailedIds] = useState<string[]>([]);
  const [readyTick, setReadyTick] = useState(0);
  const shuffled = useMemo(() => [...games].sort(() => Math.random() - 0.5), [games]);
  const shelfRegistry = useRef<Map<number, ShelfRow>>(new Map());
  const notifyRowReady = useCallback(() => {
    setReadyTick((n) => n + 1);
  }, []);
  const reportFailure = useCallback((id: string, failed: boolean) => {
    setFailedIds((prev) => {
      const has = prev.includes(id);
      if (failed === has) return prev;
      return failed ? [...prev, id] : prev.filter((item) => item !== id);
    });
  }, []);

  const focusAt = useCallback((rowId: number, col: number) => {
    const row = shelfRegistry.current.get(rowId);
    if (!row || row.items.length === 0) return false;
    const safe = Math.max(0, Math.min(col, row.items.length - 1));
    const wrapper = row.cardRefs.get(safe);
    if (!wrapper) return false;
    return focusNavigableElementWithRetry(
      () => wrapper.querySelector(".freedeck-library-grid-card-button") as HTMLElement | null,
    );
  }, []);

  useEffect(() => {
    if (!initialFocus) return;
    const t = setTimeout(() => {
      for (let id = 0; id < HOME_SLOTS.length; id++) {
        if (focusAt(id, 0)) {
          onInitialFocused();
          return;
        }
      }
    }, 100);
    return () => clearTimeout(t);
  }, [focusAt, initialFocus, onInitialFocused, readyTick]);

  const neighborRow = useCallback((rowId: number, dir: number) => {
    for (let id = rowId + dir; id >= 0 && id < HOME_SLOTS.length; id += dir) {
      const row = shelfRegistry.current.get(id);
      if (row && row.items.length > 0) return id;
    }
    return -1;
  }, []);

  const makeOnNavigate = useCallback((rowId: number) => {
    return (idx: number, btn: number) => {
      const count = shelfRegistry.current.get(rowId)?.items.length ?? 0;
      if (btn === DIR_LEFT) {
        if (idx > 0) return focusAt(rowId, idx - 1);
        const prev = neighborRow(rowId, -1);
        const prevCount = prev < 0 ? 0 : (shelfRegistry.current.get(prev)?.items.length ?? 0);
        return prevCount > 0 && focusAt(prev, prevCount - 1);
      }
      if (btn === DIR_RIGHT) {
        if (idx + 1 < count) return focusAt(rowId, idx + 1);
        const next = neighborRow(rowId, 1);
        return next >= 0 && focusAt(next, 0);
      }
      if (btn === DIR_UP) {
        const prev = neighborRow(rowId, -1);
        const prevCount = prev < 0 ? 0 : (shelfRegistry.current.get(prev)?.items.length ?? 0);
        return prevCount > 0 && focusAt(prev, Math.min(idx, prevCount - 1));
      }
      if (btn === DIR_DOWN) {
        const next = neighborRow(rowId, 1);
        const nextCount = next < 0 ? 0 : (shelfRegistry.current.get(next)?.items.length ?? 0);
        return nextCount > 0 && focusAt(next, Math.min(idx, nextCount - 1));
      }
      return false;
    };
  }, [focusAt, neighborRow]);

  const makeOnCardOpen = useCallback((rowId: number) => {
    return (item: CatalogItem) => {
      const row = shelfRegistry.current.get(rowId);
      if (!row) return;
      for (const [idx, wrapper] of row.cardRefs) {
        if (row.items[idx]?.game_id === item.game_id) { onOpen(item, wrapper); return; }
      }
    };
  }, [onOpen]);

  return (
    <div style={{ paddingBottom: 40 }}>
      {failedIds.length > 0 && (
        <div className="nfd-shelf-degraded" role="status">部分目录源暂不可用，当前显示本地缓存目录</div>
      )}
      {HOME_SLOTS.map((slot, index) => (
        <DeferredHomeShelf
          key={slot.key}
          slot={slot}
          rowId={index}
          priorityCount={index < 2 ? 4 : 0}
          localItems={slot.kind === "local" ? shuffled : undefined}
          catalogRevision={catalogRevision}
          registry={shelfRegistry}
          onNavigate={makeOnNavigate(index)}
          onCardOpen={makeOnCardOpen(index)}
          onFailure={reportFailure}
          onRowReady={notifyRowReady}
        />
      ))}
    </div>
  );
}

function DeferredHomeShelf({ slot, rowId, priorityCount, localItems, catalogRevision, registry, onNavigate, onCardOpen, onFailure, onRowReady }: {
  slot: HomeSlot;
  rowId: number;
  priorityCount: number;
  localItems?: CatalogItem[];
  catalogRevision: number;
  registry: React.MutableRefObject<Map<number, ShelfRow>>;
  onNavigate: (idx: number, btn: number) => boolean;
  onCardOpen: (item: CatalogItem) => void;
  onFailure: (id: string, failed: boolean) => void;
  onRowReady: () => void;
}) {
  const { ref, near } = useNearViewport("300px");
  const [items, setItems] = useState<CatalogItem[]>([]);
  const [failed, setFailed] = useState(false);
  const remote = slot.kind !== "local";

  useEffect(() => {
    if (slot.kind !== "local") return;
    setItems(localItems || []);
    setFailed(false);
  }, [slot.kind, localItems]);

  useEffect(() => {
    if (!remote || !near) return;
    let alive = true;
    (async () => {
      try {
        if (slot.kind === "public") {
          const result = await listCatalog({ source: slot.source, page: 1, page_size: 12 });
          if (!alive) return;
          if (result?.status !== "success") throw new Error(result?.message || "目录源不可用");
          setItems(result.data?.items || []);
        } else if (slot.kind === "emu") {
          const result = await getCuratedShelf({ platform: slot.platform, limit: 20 });
          if (!alive) return;
          if (result?.status !== "success") throw new Error(result?.message || "目录源不可用");
          setItems((result.data?.games || []) as CatalogItem[]);
        }
        if (alive) setFailed(false);
      } catch {
        if (!alive) return;
        setItems([]);
        setFailed(true);
      }
    })();
    return () => { alive = false; };
  }, [remote, near, slot, catalogRevision]);

  useEffect(() => { onFailure(slot.key, failed); }, [failed, slot.key, onFailure]);

  const showCards = items.length > 0 && !failed && (!remote || near);
  return (
    <div ref={ref} style={{ minHeight: showCards ? undefined : 220 }}>
      {showCards ? (
        <HomeShelfRow
          rowId={rowId}
          title={slot.title}
          items={items}
          priorityCount={priorityCount}
          deferImages={slot.kind === "local"}
          registry={registry}
          onNavigate={onNavigate}
          onCardOpen={onCardOpen}
          onRowReady={onRowReady}
        />
      ) : (
        <div style={{ padding: "12px 16px" }}>
          <h3 style={{ fontSize: 16, fontWeight: 700, color: "#f4f8fc", margin: 0 }}>{slot.title}</h3>
          {failed && <div className="nfd-muted" style={{ paddingTop: 6 }}>此目录源暂不可用</div>}
        </div>
      )}
    </div>
  );
}

/* ── 单个书架行（注册到全局 registry） ── */
function HomeShelfRow({ rowId, title, items, registry, onNavigate, onCardOpen, priorityCount, deferImages, onRowReady }: {
  rowId: number; title: string; items: CatalogItem[];
  priorityCount: number;
  deferImages: boolean;
  registry: React.MutableRefObject<Map<number, ShelfRow>>;
  onNavigate: (idx: number, btn: number) => boolean;
  onCardOpen: (item: CatalogItem) => void;
  onRowReady?: () => void;
}) {
  const cardRefs = useRef<Map<number, HTMLDivElement>>(new Map());

  useEffect(() => {
    registry.current.set(rowId, { title, items, cardRefs: cardRefs.current });
    if (items.length > 0) onRowReady?.();
    return () => { registry.current.delete(rowId); };
  }, [rowId, title, items, registry, onRowReady]);

  return (
    <ShelfView title={title} items={items} priorityCount={priorityCount} deferImages={deferImages}
      cardRefs={cardRefs} onNavigate={onNavigate} onOpen={onCardOpen} />
  );
}

/* ═══════════════════════════════════════════
   GridTab — PC 宫格 + 加载更多
   ═══════════════════════════════════════════ */

const GRID_CARD_W = 133;
const GRID_GAP = 24;

function GridTab({ games, hasMore, loadingMore, onLoadMore, onOpen, autoFocusFirst, onAutoFocused }: {
  games: CatalogItem[]; hasMore: boolean; loadingMore: boolean;
  onLoadMore: () => void; onOpen: (item: CatalogItem, el: HTMLElement) => void;
  autoFocusFirst: boolean; onAutoFocused: () => void;
}) {
  const cardRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const { gridRef, columns: GRID_COLS } = useCardColumns();
  const [anchorIndex, setAnchorIndex] = useState(() => getLibraryTabState("pc").anchorIndex);
  const prevCountRef = useRef(games.length);
  const lastFocusedColRef = useRef(0);
  const pendingRestoreIndexRef = useRef<number | null>(null);
  const gameCount = games.length;
  const LOAD_MORE_IDX = -1;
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
    const map = cardRefs.current;
    for (const key of map.keys()) {
      if (key !== LOAD_MORE_IDX && (key < cardWindow.start || key >= cardWindow.end)) map.delete(key);
    }
  }, [cardWindow.start, cardWindow.end]);

  const focusEl = useCallback((idx: number) => {
    if (idx !== LOAD_MORE_IDX) setAnchorIndex(idx);
    return focusNavigableElementWithRetry(() => {
      const wrapper = cardRefs.current.get(idx);
      return wrapper?.querySelector(".freedeck-library-grid-card-button") as HTMLElement | null;
    });
  }, []);

  const handleCardFocus = useCallback((idx: number) => {
    lastFocusedColRef.current = idx % Math.max(1, GRID_COLS);
    setAnchorIndex(idx);
    patchLibraryTabState("pc", {
      anchorIndex: idx,
      focusedGameId: games[idx]?.game_id || "",
    });
  }, [GRID_COLS, games]);

  const restoreFocusedCard = useCallback((idx: number | null) => {
    if (idx == null || gameCount <= 0) return false;
    const safe = Math.max(0, Math.min(idx, gameCount - 1));
    return focusEl(safe);
  }, [focusEl, gameCount]);

  useEffect(() => {
    if (!autoFocusFirst || gameCount === 0 || loadingMore) return;
    const saved = getLibraryTabState("pc");
    const targetIdx = resolveFocusedCardIndex(games, saved.focusedGameId, saved.anchorIndex);
    const delay = prefersReducedMotion() ? 0 : 100;
    const t = setTimeout(() => {
      if (focusEl(Math.max(0, targetIdx))) onAutoFocused();
    }, delay);
    return () => clearTimeout(t);
  }, [autoFocusFirst, gameCount, loadingMore, focusEl, onAutoFocused, games]);

  const handleLoadMore = useCallback(() => {
    if (loadingMore || !hasMore) return;
    prevCountRef.current = gameCount;
    pendingRestoreIndexRef.current = gameCount;
    onLoadMore();
  }, [gameCount, hasMore, loadingMore, onLoadMore]);

  useEffect(() => {
    if (loadingMore) return;
    if (pendingRestoreIndexRef.current == null) return;
    const added = Math.max(0, gameCount - prevCountRef.current);
    const restoreIndex = added > 0
      ? computeLoadMoreFocusIndex(prevCountRef.current, added, lastFocusedColRef.current, GRID_COLS)
      : pendingRestoreIndexRef.current;
    pendingRestoreIndexRef.current = null;
    restoreFocusedCard(restoreIndex);
  }, [gameCount, loadingMore, restoreFocusedCard, GRID_COLS]);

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

  if (gameCount === 0 && !loadMoreActive) {
    return <div style={{ display:"flex",justifyContent:"center",padding:60,color:"#8b929a",fontSize:13 }}>暂无游戏</div>;
  }

  return (
    <div>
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
              columns={GRID_COLS} priority={globalIdx < 4}
              onNavigate={onNavigate} onOpen={onCardOpen} cardRefs={cardRefs}
              onFocusIndex={handleCardFocus} />
          );
        })}
        {hasMore && (
          <div
            ref={(el) => { if (el) cardRefs.current.set(LOAD_MORE_IDX, el); }}
            className="freedeck-library-load-more-card"
            style={{ width: GRID_CARD_W, height: 200 }}
          >
            <Focusable
              className="freedeck-library-grid-card-button"
              focusClassName={getLibraryFocusClassName() || undefined}
              onOKButton={loadingMore ? undefined : handleLoadMore}
              onOKActionDescription={loadingMore ? undefined : "加载更多"}
              onGamepadDirection={(e: CustomEvent) => {
                const btn = Number(e?.detail?.button ?? -1);
                if (btn === DIR_UP) {
                  const end = gameCount - 1;
                    const width = Math.max(1, GRID_COLS);
                    const last = end - (end % width - lastFocusedColRef.current + width) % width;
                  if (last >= 0) {
                    restoreFocusedCard(last);
                    e.preventDefault?.();
                  }
                }
              }}
              style={{
                width: "100%", height: 200, minHeight: 200, maxHeight: 200,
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
  );
}

/* ═══════════════════════════════════════════
   PlayLaterTab — 稍后再玩网格 + 错误重试 + 撤销移除 (U11/U16)
   ═══════════════════════════════════════════ */

function PlayLaterTab({ onOpen }: { onOpen: (item: CatalogItem, el: HTMLElement) => void }) {
  const { locale } = useI18n();
  const isEn = locale === "en";
  const { gridRef, columns: GRID_COLS } = useCardColumns();
  const [items, setItems] = useState<PlayLaterItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [removingId, setRemovingId] = useState("");
  const [lastRemoved, setLastRemoved] = useState<PlayLaterItem | null>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const cardRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const focusedRef = useRef(false);

  useEffect(() => {
    let alive = true;
    (async () => {
      setLoading(true);
      setError("");
      try {
        const r = await playLaterList();
        if (!alive) return;
        if (r?.status !== "success" || !r.data) {
          throw new Error(r?.message || (isEn ? "Couldn't load Play Later list" : "无法读取稍后再玩列表"));
        }
        setItems((r.data.items || []) as PlayLaterItem[]);
      } catch (e: any) {
        if (alive) setError(String(e?.message || e));
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => { alive = false; };
  }, [reloadTick, isEn]);

  useEffect(() => {
    if (focusedRef.current || items.length === 0) return;
    focusedRef.current = true;
    const t = setTimeout(() => {
      const wrapper = cardRefs.current.get(0);
      focusNavigableElementWithRetry(
        () => wrapper?.querySelector(".freedeck-library-grid-card-button") as HTMLElement | null,
      );
    }, prefersReducedMotion() ? 0 : 120);
    return () => clearTimeout(t);
  }, [items.length]);

  const handleRemove = useCallback(async (item: PlayLaterItem) => {
    const itemId = String(item.play_later_id || "").trim();
    if (!itemId || removingId) return;
    setRemovingId(itemId);
    try {
      const r = await playLaterRemove({ item_id: itemId });
      if (r?.status !== "success") throw new Error(r?.message || "移除稍后再玩失败");
      if (!r.data?.removed) throw new Error(r.data?.message || "稍后再玩条目不存在");
      setItems(prev => prev.filter(it => it.play_later_id !== itemId));
      setLastRemoved(item);
      toaster.toast({ title: isEn ? "Removed from Play Later" : "已移除稍后再玩", body: item.title_zh || item.title || "", duration: 2400 });
    } catch (e: any) {
      toaster.toast({ title: isEn ? "Play Later" : "稍后再玩", body: String(e?.message || e), duration: 4000 });
    } finally {
      setRemovingId("");
    }
  }, [removingId, isEn]);

  const handleUndoRemove = useCallback(async () => {
    if (!lastRemoved) return;
    const candidate = lastRemoved;
    setLastRemoved(null);
    try {
      const r = await playLaterAdd({ item: candidate });
      if (r?.status === "success" && r.data?.item) {
        setItems(prev => [r.data!.item!, ...prev]);
      } else {
        setReloadTick(v => v + 1);
      }
    } catch (e: any) {
      setError(String(e?.message || e));
    }
  }, [lastRemoved]);

  const focusCard = useCallback((idx: number) => {
    const wrapper = cardRefs.current.get(idx);
    if (!wrapper) return false;
    return focusNavigableElementWithRetry(
      () => wrapper.querySelector(".freedeck-library-grid-card-button") as HTMLElement | null,
    );
  }, []);

  const onNavigate = useCallback((idx: number, btn: number) => {
    const nav = resolveGridNavigation({
      index: idx,
      count: items.length,
      columns: GRID_COLS,
      button: btn,
    });
    if (nav.type === "card") return focusCard(nav.index);
    return false;
  }, [items.length, GRID_COLS, focusCard]);

  const onCardOpen = useCallback((item: CatalogItem) => {
    const targetId = (item as PlayLaterItem).play_later_id;
    for (const [idx, el] of cardRefs.current)
      if (el && items[idx]?.play_later_id === targetId) { onOpen(item, el); return; }
  }, [items, onOpen]);

  const phase = deriveCatalogViewPhase({ loading, error, count: items.length });

  if (phase === "loading") {
    return <div style={{ display: "flex", justifyContent: "center", padding: 60 }}>
      <SteamSpinner style={{ width: 40, height: 40 }} />
    </div>;
  }

  if (phase === "error") {
    return (
      <div role="alert" style={{ textAlign: "center", padding: "60px 24px" }}>
        <div style={{ marginBottom: 12, color: "#ff9e9e" }}>{error}</div>
        <ButtonItem onClick={() => setReloadTick(v => v + 1)}>{isEn ? "Retry" : "重试"}</ButtonItem>
      </div>
    );
  }

  if (phase === "empty") {
    return (
      <div style={{ textAlign: "center", padding: "80px 40px", color: "#8b929a", fontSize: 13 }}>
        {lastRemoved && (
          <div style={{ marginBottom: 16 }}>
            <ButtonItem onClick={() => void handleUndoRemove()}>
              {isEn ? `Undo remove: ${lastRemoved.title_zh || lastRemoved.title}` : `撤销移除：${lastRemoved.title_zh || lastRemoved.title}`}
            </ButtonItem>
          </div>
        )}
        {isEn ? "Nothing saved to Play Later yet." : "还没有加入任何“稍后再玩”游戏。"}
      </div>
    );
  }

  return (
    <div>
      {lastRemoved && (
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "8px 16px", background: "rgba(255,255,255,0.04)", marginBottom: 8 }}>
          <span className="nfd-muted">{isEn ? `Removed "${lastRemoved.title_zh || lastRemoved.title}"` : `已移除「${lastRemoved.title_zh || lastRemoved.title}」`}</span>
          <ButtonItem onClick={() => void handleUndoRemove()}>{isEn ? "Undo" : "撤销移除"}</ButtonItem>
        </div>
      )}
      <div ref={gridRef} style={{
        display: "grid",
        gridTemplateColumns: `repeat(${GRID_COLS}, ${GRID_CARD_W}px)`,
        columnGap: GRID_GAP, rowGap: 37, justifyContent: "center",
        padding: "20px 0 40px",
      }}>
        {items.map((item, i) => (
          <PlayLaterCard key={item.play_later_id || item.game_id || i}
            item={item} gridIndex={i} columns={GRID_COLS} priority={i < 4}
            onNavigate={onNavigate} onOpen={onCardOpen} cardRefs={cardRefs}
            removing={removingId === item.play_later_id}
            onRemove={() => handleRemove(item)} />
        ))}
      </div>
    </div>
  );
}

/* ── 稍后再玩卡片（GameCard 结构 + ✕ 移除） ── */

function PlayLaterCard(props: {
  item: PlayLaterItem;
  gridIndex: number;
  columns: number;
  priority: boolean;
  onNavigate: (idx: number, button: number) => boolean;
  onOpen: (item: CatalogItem) => void;
  cardRefs: React.MutableRefObject<Map<number, HTMLDivElement>>;
  onRemove: () => void;
  removing: boolean;
}) {
  const { item, gridIndex, columns, priority, onNavigate, onOpen, cardRefs, onRemove, removing } = props;
  const [sideLeft, setSideLeft] = useState(false);
  const [imgErr, setImgErr] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const cover = !imgErr ? (item.cover_url || "") : "";
  const title = item.title_zh || item.title || "";
  const subtitle = title !== item.title_en && item.title_en ? item.title_en : "";
  const size = item.size_text || "";
  const onFocus = useCallback(() => {
    setSideLeft(gridIndex % columns === columns - 1);
  }, [columns, gridIndex]);

  useEffect(() => {
    if (rootRef.current) cardRefs.current.set(gridIndex, rootRef.current);
    return () => { cardRefs.current.delete(gridIndex); };
  }, [gridIndex, cardRefs]);

  return (
    <div
      ref={rootRef}
      className="freedeck-library-grid-card"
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
        onOKActionDescription="查看"
        onSecondaryActionDescription={removing ? "移除中…" : "移除稍后再玩"}
        onSecondaryButton={() => { if (!removing) onRemove(); }}
        onGamepadDirection={(e: CustomEvent) => {
          const btn = Number(e?.detail?.button ?? -1);
          if (btn >= 0 && onNavigate(gridIndex, btn)) {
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
          <div className="freedeck-library-grid-card-cover-wrap">
            {cover ? (
              <img
                className="freedeck-library-grid-card-cover"
                src={cover}
                alt={title}
                loading={priority ? "eager" : "lazy"}
                decoding="async"
                referrerPolicy="no-referrer"
                onError={() => setImgErr(true)}
              />
            ) : (
              <CoverFallback title={title} />
            )}
          </div>

          {/* 侧边信息 */}
          <div className={`freedeck-library-grid-card-sideinfo${sideLeft ? " is-sideinfo-left" : ""}`}>
            <div className="freedeck-library-grid-card-sideinfo-title">{title || "-"}</div>
            {subtitle && <div className="freedeck-library-grid-card-sideinfo-subtitle">{subtitle}</div>}
            {size && <div className="freedeck-library-grid-card-sideinfo-size">存储空间 {size}</div>}
          </div>
        </div>
      </Focusable>
    </div>
  );
}

const NF_CSS = `
@keyframes nf-loading-bar {
  0% { opacity:0; transform:translateX(-100%); }
  50% { opacity:1; }
  100% { opacity:0; transform:translateX(100%); }
}
`;
