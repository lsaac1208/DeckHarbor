import { GamepadButton } from "@decky/ui";

export const DIR_UP = GamepadButton.DIR_UP;
export const DIR_DOWN = GamepadButton.DIR_DOWN;
export const DIR_LEFT = GamepadButton.DIR_LEFT;
export const DIR_RIGHT = GamepadButton.DIR_RIGHT;
export const BTN_OK = GamepadButton.OK;
export const BTN_CANCEL = GamepadButton.CANCEL;
export const BTN_SECONDARY = GamepadButton.SECONDARY;

export function prefersReducedMotion(): boolean {
  try {
    return (
      typeof window !== "undefined"
      && typeof window.matchMedia === "function"
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  } catch {
    return false;
  }
}

export function findNavigableElement(root: HTMLElement | null | undefined): HTMLElement | null {
  const node = root || null;
  if (!node) return null;
  if (typeof node.focus === "function" && node.tabIndex >= 0) return node;
  return (
    (node.querySelector(
      'button, [role="button"], [tabindex]:not([tabindex="-1"]), a[href], input, textarea, select',
    ) as HTMLElement | null) || node
  );
}

export function focusSearchField(root: HTMLElement | null | undefined): boolean {
  return focusNavigableElementWithRetry(
    () => (root?.querySelector("input, textarea") as HTMLElement | null) || null,
  );
}

export function focusNavigableElement(root: HTMLElement | null | undefined): boolean {
  const target = findNavigableElement(root);
  if (!target) return false;
  const runFocus = () => {
    target.scrollIntoView?.({ block: "nearest", inline: "nearest" });
    target.focus?.();
  };
  if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function" && !prefersReducedMotion()) {
    window.requestAnimationFrame(runFocus);
  } else {
    runFocus();
  }
  return true;
}

export function focusNavigableElementWithRetry(
  resolver: () => HTMLElement | null | undefined,
  attempt = 0,
  maxAttempts = 6,
): boolean {
  const target = resolver();
  if (focusNavigableElement(target)) return true;
  if (attempt >= maxAttempts) return false;
  if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
    window.requestAnimationFrame(() => {
      focusNavigableElementWithRetry(resolver, attempt + 1, maxAttempts);
    });
  }
  return false;
}

export type GridNavResult =
  | { type: "card"; index: number }
  | { type: "header"; column: number }
  | { type: "load_more" }
  | { type: "stay" };

/** 统一网格方向键导航（顶行上移回对应筛选列、末行下行不错位/支持加载更多卡片） (U06/U07) */
export function resolveGridNavigation(params: {
  index: number;
  count: number;
  columns: number;
  button: number;
  loadMoreIndex?: number;
  hasLoadMore?: boolean;
}): GridNavResult {
  const { index, count, columns, button, loadMoreIndex = -1, hasLoadMore = false } = params;
  const cols = Math.max(1, columns);
  if (count <= 0) return { type: "stay" };

  if (index === loadMoreIndex) {
    if (button === DIR_UP) {
      return { type: "card", index: count - 1 };
    }
    return { type: "stay" };
  }

  const row = Math.floor(index / cols);
  const col = index % cols;
  const lastRow = Math.floor((count - 1) / cols);

  if (button === DIR_LEFT) {
    return col > 0 ? { type: "card", index: index - 1 } : { type: "stay" };
  }
  if (button === DIR_RIGHT) {
    return col < cols - 1 && index + 1 < count ? { type: "card", index: index + 1 } : { type: "stay" };
  }
  if (button === DIR_UP) {
    if (row > 0) return { type: "card", index: index - cols };
    return { type: "header", column: col };
  }
  if (button === DIR_DOWN) {
    const below = index + cols;
    if (below < count) return { type: "card", index: below };
    if (row < lastRow) return { type: "card", index: count - 1 };
    if (hasLoadMore) return { type: "load_more" };
  }
  return { type: "stay" };
}

/** 弹窗焦点陷阱：阻止 Tab 焦点滑出当前弹窗作用域 (U09) */
export function trapModalTabKey(container: HTMLElement | null | undefined, e: { key?: string; shiftKey?: boolean; preventDefault?: () => void }): boolean {
  if (!container || e.key !== "Tab") return false;
  const focusables = Array.from(
    container.querySelectorAll<HTMLElement>(
      'button:not([disabled]), [role="button"]:not([aria-disabled="true"]), [tabindex]:not([tabindex="-1"]), a[href], input:not([disabled]), select:not([disabled])',
    ),
  ).filter((el) => el.offsetParent !== null || el === container.ownerDocument.activeElement);
  if (!focusables.length) return false;
  const first = focusables[0];
  const last = focusables[focusables.length - 1];
  const active = container.ownerDocument.activeElement as HTMLElement | null;
  if (e.shiftKey) {
    if (!active || active === first || !container.contains(active)) {
      e.preventDefault?.();
      last.focus?.();
      return true;
    }
  } else if (!active || active === last || !container.contains(active)) {
    e.preventDefault?.();
    first.focus?.();
    return true;
  }
  return false;
}

/** 清理延迟关闭，防止旧弹窗 A 的迟到回调关闭新弹窗 B (U04) */
export function shouldAcceptModalCallback(mountedInstanceId: number, currentInstanceId: number, unmounted: boolean): boolean {
  return !unmounted && mountedInstanceId === currentInstanceId;
}
