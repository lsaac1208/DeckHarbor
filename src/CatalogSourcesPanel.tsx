import { useCallback, useEffect, useState } from "react";
import { getCatalogSources, updateCatalog, type CatalogSource } from "./api";
import { commitCatalogRefresh, useCatalogRevision, usePendingCatalogUpdate } from "./catalogUpdates";
import { useI18n } from "./i18n";
import { ActionButton, PageHeader, Section } from "./ui";

export default function CatalogSourcesPanel({ onBrowse }: { onBrowse?: (source: string) => void }) {
  const { locale } = useI18n();
  const isEn = locale === "en";
  const revision = useCatalogRevision();
  const pendingUpdate = usePendingCatalogUpdate();
  const [sources, setSources] = useState<CatalogSource[]>([]);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState("");
  const load = useCallback(async () => {
    const response = await getCatalogSources();
    if (response.status !== "success" || !response.data) throw new Error(response.message || (isEn ? "Couldn't read source status" : "无法读取来源状态"));
    setSources(response.data.sources); setError("");
  }, [isEn]);
  useEffect(() => {
    let active = true;
    const read = () => {
      if (!active || document.visibilityState === "hidden") return;
      void load().catch(e => { if (active) setError(String(e.message || e)); });
    };
    read();
    const onVisible = () => { if (document.visibilityState === "visible") read(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => { active = false; document.removeEventListener("visibilitychange", onVisible); };
  }, [load, revision, pendingUpdate]);
  const refresh = async (source: string) => {
    setBusy(source); setError("");
    try {
      const response = await updateCatalog({ source });
      if (response.status !== "success") throw new Error(response.message || (isEn ? "Update failed" : "更新来源失败"));
      setMessage(isEn ? "Updating source in background; cached entries stay browsable." : "已启动后台更新此来源，已有游戏仍可继续浏览。");
      await load();
    } catch (e: any) { setError(e.message || String(e)); }
    finally { setBusy(""); }
  };
  return <div>
    <PageHeader
      title={isEn ? "Game Sources" : "游戏来源管理"}
      subtitle={isEn ? "Local cache shows first; remote source updates stay isolated and non-blocking." : "先显示本地缓存，再按来源后台更新；单个来源异常不会阻塞其余目录。"}
    />
    {pendingUpdate && (
      <div className="nfd-message" role="status">
        <span>{isEn ? "New source updates are ready in background." : "后台已拉取新目录内容。"}</span>
        <ActionButton onClick={() => commitCatalogRefresh()}>{isEn ? "Apply New Content" : "查看新增内容"}</ActionButton>
      </div>
    )}
    {error && <div className="nfd-message is-error" role="alert">{error}<ActionButton onClick={() => void load().catch(e => setError(String(e)))}>{isEn ? "Retry" : "重试"}</ActionButton></div>}
    {message && <p className="nfd-message">{message}</p>}
    {!sources.length && !error && <p className="nfd-muted">{isEn ? "Loading sources…" : "读取来源…"}</p>}
    {sources.map(source => <Section key={source.id} title={source.name}>
      <p>{source.count} {isEn ? "entries" : "个目录条目"} · {source.refreshing ? (isEn ? "Updating in background" : "后台更新中") : source.error ? (isEn ? "Showing local cache" : "显示本地内容") : (isEn ? "Ready" : "可浏览")}</p>
      <p className="nfd-muted">{source.description}</p>
      <p className="nfd-muted">{source.updated_at ? `${isEn ? "Last updated: " : "上次更新："}${new Date(source.updated_at * 1000).toLocaleString()}` : (isEn ? "Using bundled or local catalog" : "使用随插件提供或已有的本地目录")}</p>
      {source.error && <p className="nfd-muted">{source.error}</p>}
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        {source.id !== "legacy" && onBrowse && <ActionButton onClick={() => onBrowse(({ flathub: "Flathub", steam: "Steam 官方", homebrew: "4TU Homebrew" } as Record<string, string>)[source.id])}>{isEn ? "Browse Source" : "在目录中浏览"}</ActionButton>}
        <ActionButton disabled={!!busy || source.refreshing} onClick={() => void refresh(source.id)}>{source.refreshing ? (isEn ? "Updating…" : "更新中…") : (isEn ? "Update Source" : "更新此来源")}</ActionButton>
      </div>
    </Section>)}
  </div>;
}
