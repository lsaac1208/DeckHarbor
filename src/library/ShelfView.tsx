/* ═══════════════════════════════════════════
   NewFreedeck — ShelfView 可复用书架组件
   ═══════════════════════════════════════════ */

import { useCallback, useEffect, useRef, useState } from "react";
import { GameCard } from "./GameCard";
import type { CatalogItem } from "../api";

/** 进入视口前（含 300px 预取边距）不挂载封面图。 */
export function useNearViewport(rootMargin = "300px") {
  const [node, setNode] = useState<HTMLDivElement | null>(null);
  const [near, setNear] = useState(false);
  const ref = useCallback((next: HTMLDivElement | null) => { setNode(next); }, []);
  useEffect(() => {
    if (!node || near) return;
    const view = node.ownerDocument?.defaultView || window;
    if (typeof view.IntersectionObserver !== "function") {
      setNear(true);
      return;
    }
    const observer = new view.IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) setNear(true);
    }, { root: null, rootMargin, threshold: 0 });
    observer.observe(node);
    return () => observer.disconnect();
  }, [node, near, rootMargin]);
  return { ref, near };
}

export interface ShelfViewProps {
  title: string;
  items: CatalogItem[];
  cardRefs: React.MutableRefObject<Map<number, HTMLDivElement>>;
  onNavigate: (idx: number, btn: number) => boolean;
  onOpen: (item: CatalogItem) => void;
  gap?: number;
  priorityCount?: number;
  deferImages?: boolean;
}

export function ShelfView({
  title,
  items,
  cardRefs,
  onNavigate,
  onOpen,
  gap = 33,
  priorityCount = 0,
  deferImages = true,
}: ShelfViewProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const observed = useNearViewport("300px");
  const visible = deferImages ? observed.near : true;

  return (
    <div ref={deferImages ? observed.ref : undefined} style={{ padding: "12px 0", overflow: "visible" }}>
      <div style={{ padding: "0 16px 8px" }}>
        <h3 style={{ fontSize: 16, fontWeight: 700, color: "#f4f8fc", margin: 0 }}>{title}</h3>
      </div>

      <div
        ref={scrollRef}
        style={{
          display: "flex",
          flexWrap: "nowrap",
          gap,
          overflowX: "auto",
          overflowY: "visible",
          scrollbarWidth: "none",
          padding: "6px 16px 30px",
        }}
      >
        {visible ? items.map((item, i) => (
          <GameCard
            key={item.game_id || i}
            item={item}
            gridIndex={i}
            columns={items.length}
            priority={i < priorityCount}
            onNavigate={onNavigate}
            onOpen={onOpen}
            cardRefs={cardRefs}
          />
        )) : <div style={{ height: 200, flex: "0 0 auto" }} />}
        <div style={{ minWidth: 16, flexShrink: 0 }} />
      </div>
    </div>
  );
}
