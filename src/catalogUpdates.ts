import { addEventListener, removeEventListener } from "@decky/api";
import { useEffect, useState } from "react";

export const CATALOG_CHANGED = "newfreedeck-catalog-changed";
export const CATALOG_PENDING_UPDATE = "newfreedeck-catalog-pending-update";

let _pendingUpdates = 0;

export function hasPendingCatalogUpdate(): boolean {
  return _pendingUpdates > 0;
}

export function markPendingCatalogUpdate() {
  _pendingUpdates += 1;
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(CATALOG_PENDING_UPDATE));
  }
}

export function clearPendingCatalogUpdate() {
  if (_pendingUpdates === 0) return;
  _pendingUpdates = 0;
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(CATALOG_PENDING_UPDATE));
  }
}

/** 用户显式确认「查看新增内容」后再刷新视图，避免后台更新打断当前浏览与焦点 (U13) */
export function commitCatalogRefresh() {
  _pendingUpdates = 0;
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(CATALOG_PENDING_UPDATE));
    window.dispatchEvent(new Event(CATALOG_CHANGED));
  }
}

export function startCatalogUpdates() {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const listener = addEventListener<[string]>("catalog_updated", () => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => markPendingCatalogUpdate(), 350);
  });
  return () => { if (timer) clearTimeout(timer); removeEventListener("catalog_updated", listener); };
}

export function useCatalogRevision() {
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const update = () => setRevision(value => value + 1);
    window.addEventListener(CATALOG_CHANGED, update);
    return () => window.removeEventListener(CATALOG_CHANGED, update);
  }, []);
  return revision;
}

export function usePendingCatalogUpdate() {
  const [pending, setPending] = useState(() => _pendingUpdates > 0);
  useEffect(() => {
    const sync = () => setPending(_pendingUpdates > 0);
    window.addEventListener(CATALOG_PENDING_UPDATE, sync);
    window.addEventListener(CATALOG_CHANGED, sync);
    return () => {
      window.removeEventListener(CATALOG_PENDING_UPDATE, sync);
      window.removeEventListener(CATALOG_CHANGED, sync);
    };
  }, []);
  return pending;
}
