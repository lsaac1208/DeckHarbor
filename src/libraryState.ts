import type { CatalogItem } from "./api";

export interface LibraryTabViewState {
  query: string;
  platform: string;
  genre: string;
  source: string;
  scrollTop: number;
  focusedGameId: string;
  anchorIndex: number;
}

const DEFAULT_TAB_STATE: LibraryTabViewState = {
  query: "",
  platform: "all",
  genre: "all",
  source: "all",
  scrollTop: 0,
  focusedGameId: "",
  anchorIndex: 0,
};

const _tabStates = new Map<string, LibraryTabViewState>();

export function getLibraryTabState(tabId: string): LibraryTabViewState {
  return { ...(DEFAULT_TAB_STATE), ...(_tabStates.get(tabId) || {}) };
}

export function patchLibraryTabState(tabId: string, patch: Partial<LibraryTabViewState>): LibraryTabViewState {
  const next = { ...getLibraryTabState(tabId), ...patch };
  _tabStates.set(tabId, next);
  return next;
}

export function clearLibraryTabStates() {
  _tabStates.clear();
}

export interface CardWindow {
  start: number;
  end: number;
  topSpacerPx: number;
  bottomSpacerPx: number;
  renderedCount: number;
}

export const MAX_RENDERED_CARDS = 90;

/** 限制大列表同屏可聚焦卡片 DOM 节点数（U17：快速翻 20 页仍维持可控焦点树） */
export function computeCardWindow(
  totalCount: number,
  anchorIndex: number,
  columns: number,
  windowSize = MAX_RENDERED_CARDS,
  rowHeightPx = 237,
): CardWindow {
  const total = Math.max(0, totalCount);
  const cols = Math.max(1, columns);
  const maxNodes = Math.max(cols * 2, windowSize - (windowSize % cols || 0));
  if (total <= maxNodes) {
    return { start: 0, end: total, topSpacerPx: 0, bottomSpacerPx: 0, renderedCount: total };
  }

  const safeAnchor = Math.max(0, Math.min(total - 1, anchorIndex));
  const anchorRow = Math.floor(safeAnchor / cols);
  const windowRows = Math.max(2, Math.floor(maxNodes / cols));
  const halfRows = Math.floor(windowRows / 2);
  const totalRows = Math.ceil(total / cols);

  let startRow = Math.max(0, anchorRow - halfRows);
  const maxStartRow = Math.max(0, totalRows - windowRows);
  if (startRow > maxStartRow) startRow = maxStartRow;

  const start = startRow * cols;
  const end = Math.min(total, start + windowRows * cols);
  const renderedRows = Math.ceil(end / cols);
  const trailingRows = Math.max(0, totalRows - renderedRows);

  return {
    start,
    end,
    topSpacerPx: startRow * rowHeightPx,
    bottomSpacerPx: trailingRows * rowHeightPx,
    renderedCount: end - start,
  };
}

/** 分页追加后保持同一列聚焦第一批新卡片 (U08) */
export function computeLoadMoreFocusIndex(
  previousCount: number,
  newlyAddedCount: number,
  previousColumn: number,
  columns: number,
): number {
  const prev = Math.max(0, previousCount);
  const added = Math.max(0, newlyAddedCount);
  if (added <= 0) return Math.max(0, prev - 1);
  const col = Math.max(0, Math.min(Math.max(1, columns) - 1, previousColumn));
  const width = Math.max(1, columns);
  const delta = (col - prev % width + width) % width;
  return prev + Math.min(delta, added - 1);
}

/** 按稳定 game_id 查找索引，找不到时夹逼 fallbackIndex (U05) */
export function resolveFocusedCardIndex(
  items: Pick<CatalogItem, "game_id">[],
  focusedGameId: string,
  fallbackIndex = 0,
): number {
  if (!items.length) return -1;
  const target = String(focusedGameId || "").trim();
  if (target) {
    const found = items.findIndex((it) => String(it.game_id || "").trim() === target);
    if (found >= 0) return found;
  }
  return Math.max(0, Math.min(items.length - 1, fallbackIndex));
}

export type CatalogViewPhase = "prompt" | "loading" | "error" | "empty" | "results";

/** 互斥视图状态：同一时刻只显示一种状态，避免加载中与空提示并存 (U12) */
export function deriveCatalogViewPhase(params: {
  loading: boolean;
  error: string;
  count: number;
  requireQuery?: boolean;
  query?: string;
}): CatalogViewPhase {
  const { loading, error, count, requireQuery = false, query = "" } = params;
  if (count > 0) return "results";
  if (loading) return "loading";
  if (requireQuery && !String(query || "").trim()) return "prompt";
  if (String(error || "").trim()) return "error";
  return "empty";
}
