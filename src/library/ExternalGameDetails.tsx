import { Focusable, Navigation } from "@decky/ui";
import { useEffect, useRef, useState } from "react";
import { playLaterAdd, playLaterList, playLaterRemove, type CatalogItem, type PlayLaterItem } from "../api";
import { externalGameUrl } from "../externalCatalog";
import { formatByteSize } from "../installPreflight";
import { useI18n } from "../i18n";
import { ActionButton, ActionGrid, UIStyles } from "../ui";
import { prefersReducedMotion, shouldAcceptModalCallback, trapModalTabKey } from "./focus";

export type ExternalDisplayMeta = {
  priceText: string;
  packageSizeText: string | null;
  destinationText: string;
  returnFlowText: string;
  postInstallText: string;
};

/** 分离外部条目价格与包体积，省略未知体积并明确去向/返回/安装后路径 (V05/V16) */
export function deriveExternalDisplayMeta(game: CatalogItem, isEn = false): ExternalDisplayMeta {
  const sizeBytes = Number(game.install_size_bytes || game.size_bytes || 0);
  const rawSize = String(game.size_text || "").trim();
  const isPriceTag = /免费|free|商店|store|paid|付费|steam|linux/i.test(rawSize) && !/\d+(?:\.\d+)?\s*(?:b|kb|mb|gb|tb|mib|gib)/i.test(rawSize);
  let priceText = "";
  if (/免费|free/i.test(rawSize) && !/未标为免费|确认价格/i.test(game.acquisition_note || "")) {
    priceText = isEn ? "Free / Open Source" : "免费获取";
  } else if (/商店|store|确认价格/i.test(rawSize + " " + (game.acquisition_note || ""))) {
    priceText = isEn ? "Check store price" : "请以商店当前价格为准";
  } else if (isPriceTag && rawSize) {
    priceText = rawSize;
  } else {
    priceText = isEn ? "External listing" : "外部来源提供";
  }

  let packageSizeText: string | null = null;
  if (Number.isFinite(sizeBytes) && sizeBytes > 0) {
    packageSizeText = formatByteSize(sizeBytes);
  } else if (rawSize && !isPriceTag && /\d/.test(rawSize)) {
    packageSizeText = rawSize;
  }

  if (game.source_id === "steam") {
    return {
      priceText,
      packageSizeText,
      destinationText: isEn ? "Opens the official Steam Store page in browser/overlay." : "将打开 Steam 官方商店页面查看价格、地区支持与入库按钮。",
      returnFlowText: isEn ? "Press B or Steam to return directly to DeckHarbor." : "在商店完成操作后，按 B 键或关闭网页即可返回 DeckHarbor 目录。",
      postInstallText: isEn ? "After adding & installing in Steam, launch it from Steam Library or My Games." : "在 Steam 入库并安装后，可直接在 Steam 游戏库或「我的游戏」启动。",
    };
  }
  if (game.source_id === "flathub") {
    return {
      priceText,
      packageSizeText,
      destinationText: isEn ? "Opens Flathub page (or install via Discover in Desktop Mode)." : "将打开 Flathub 应用页；也可在 SteamOS 桌面模式 Discover 中直接安装。",
      returnFlowText: isEn ? "Close the external view or press B to return here." : "查看完说明后按 B 键返回，系统会保留当前浏览位置。",
      postInstallText: isEn ? "Once installed via Discover/Flatpak, add to Steam or refresh My Games." : "在 Discover 安装完成后添加到 Steam，即可在 Gaming Mode 中直接游玩。",
    };
  }
  return {
    priceText,
    packageSizeText,
    destinationText: isEn ? "Opens upstream project / Homebrew repository page." : "将打开上游自制游戏或开源项目发布页。",
    returnFlowText: isEn ? "Press B or close the web window to return to DeckHarbor." : "完成获取或查看后，按 B 键或关闭页面返回 DeckHarbor。",
    postInstallText: isEn ? "Place downloaded homebrew/ROM in your console folder and scan via Toolbox Radar." : "若下载自制程序/ROM，请放入对应目录后在「掌机管家 · 雷达」扫描导入。",
  };
}

export function ExternalGameDetails({ game, onClose }: { game: CatalogItem; onClose: () => void }) {
  const { locale } = useI18n();
  const isEn = locale === "en";
  const dialogRef = useRef<HTMLDivElement>(null);
  const firstButton = useRef<HTMLDivElement>(null);
  const unmountedRef = useRef(false);
  const instanceRef = useRef(0);
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const [playLaterId, setPlayLaterId] = useState("");
  const [coverErr, setCoverErr] = useState(false);
  const url = externalGameUrl(game);
  const meta = deriveExternalDisplayMeta(game, isEn);

  useEffect(() => {
    unmountedRef.current = false;
    const myInstance = ++instanceRef.current;
    setCoverErr(false);
    setMessage("");
    setPlayLaterId("");
    const focusDelay = prefersReducedMotion() ? 0 : 40;
    const timer = setTimeout(() => {
      if (shouldAcceptModalCallback(myInstance, instanceRef.current, unmountedRef.current)) {
        firstButton.current?.focus();
      }
    }, focusDelay);
    playLaterList()
      .then((res) => {
        if (!shouldAcceptModalCallback(myInstance, instanceRef.current, unmountedRef.current)) return;
        if (res?.status !== "success") return;
        const items = (res.data?.items || []) as PlayLaterItem[];
        const hit = items.find((it) =>
          (it.game_id && it.game_id === game.game_id)
          || (it.action_url && game.action_url && it.action_url === game.action_url),
        );
        setPlayLaterId(hit?.play_later_id || "");
      })
      .catch(() => {});
    return () => {
      unmountedRef.current = true;
      clearTimeout(timer);
    };
  }, [game.game_id, game.action_url]);

  async function togglePlayLater() {
    const myInstance = instanceRef.current;
    setSaving(true);
    try {
      if (playLaterId) {
        const res = await playLaterRemove({ item_id: playLaterId });
        if (!shouldAcceptModalCallback(myInstance, instanceRef.current, unmountedRef.current)) return;
        if (res.status !== "success") throw new Error(res.message || (isEn ? "Remove failed" : "移除失败"));
        setPlayLaterId("");
        setMessage(isEn ? "Removed from Play Later" : "已从稍后再玩移除");
        return;
      }
      const result = await playLaterAdd({ item: game });
      if (!shouldAcceptModalCallback(myInstance, instanceRef.current, unmountedRef.current)) return;
      if (result.status !== "success") throw new Error(result.message || (isEn ? "Save failed" : "保存失败"));
      setPlayLaterId(String(result.data?.item?.play_later_id || ""));
      setMessage(isEn ? "Added to Play Later" : "已加入稍后再玩");
    } catch (e: any) {
      if (shouldAcceptModalCallback(myInstance, instanceRef.current, unmountedRef.current)) {
        setMessage(e.message || String(e));
      }
    } finally {
      if (shouldAcceptModalCallback(myInstance, instanceRef.current, unmountedRef.current)) {
        setSaving(false);
      }
    }
  }

  return (
    <Focusable
      className="nfd-ui nfd-external-overlay"
      role="dialog"
      aria-modal="true"
      aria-label={game.title}
      onCancelButton={event => { event?.preventDefault?.(); event?.stopPropagation?.(); onClose(); }}
      onCancel={event => { event.preventDefault(); event.stopPropagation(); onClose(); }}
      onCancelActionDescription={isEn ? "Back" : "返回"}
      onKeyDown={(event: React.KeyboardEvent<HTMLDivElement>) => {
        if (event.key === "Escape") {
          event.preventDefault();
          onClose();
          return;
        }
        trapModalTabKey(dialogRef.current, event);
      }}
    >
      <UIStyles />
      <div ref={dialogRef} className="nfd-external-dialog nfd-external-modal-shell">
        <div className="nfd-external-scroll">
          <div>
            {game.cover_url && !coverErr && (
              <img className="nfd-external-cover" src={game.cover_url} alt={game.title_zh || game.title} onError={() => setCoverErr(true)} />
            )}
            <h2>{game.title_zh || game.title}</h2>
            <p className="nfd-muted" style={{ fontSize: 14 }}>{game.source_name} · {game.platform.toUpperCase()}</p>
            <div className="nfd-external-facts">
              <div className="nfd-fact-chip"><span>{isEn ? "Price" : "价格与授权"}</span><strong>{meta.priceText}</strong></div>
              {meta.packageSizeText && (
                <div className="nfd-fact-chip"><span>{isEn ? "Size" : "包体积"}</span><strong>{meta.packageSizeText}</strong></div>
              )}
              {game.version && (
                <div className="nfd-fact-chip"><span>{isEn ? "Version" : "版本"}</span><strong>{game.version}</strong></div>
              )}
            </div>
          </div>
          <div className="nfd-external-copy" style={{ fontSize: 14 }}>
            {game.summary && <p>{game.summary}</p>}
            {game.acquisition_note && <p className="nfd-message">{game.acquisition_note}</p>}
            <div className="nfd-external-guide">
              <div><strong>{isEn ? "Where it goes: " : "点击将去往："}</strong>{meta.destinationText}</div>
              <div><strong>{isEn ? "How to return: " : "如何返回："}</strong>{meta.returnFlowText}</div>
              <div><strong>{isEn ? "After install: " : "安装后如何打开："}</strong>{meta.postInstallText}</div>
            </div>
            {game.license && (
              <p className="nfd-muted" style={{ fontSize: 13 }}>
                {isEn ? `License: ${game.license}` : `许可：${game.license}`}
                {game.creator ? (isEn ? ` · Creator: ${game.creator}` : ` · 开发者：${game.creator}`) : ""}
              </p>
            )}
            {message && <p role="status" className="nfd-message">{message}</p>}
          </div>
        </div>
        <div className="nfd-external-footer">
          <ActionGrid>
            <ActionButton ref={firstButton} disabled={!url} className="is-primary" onClick={() => { try { Navigation.NavigateToExternalWeb(url); } catch (e) { setMessage(`${isEn ? "Open source failed: " : "打开来源失败："}${String(e)}`); } }}>
              {game.source_id === "steam"
                ? (isEn ? "Open Steam Store" : "打开 Steam 商店")
                : game.source_id === "flathub"
                  ? (isEn ? "Open Flathub Page" : "打开 Flathub 安装页")
                  : (isEn ? "Open Source Page" : "打开项目获取页")}
            </ActionButton>
            <ActionButton disabled={saving} onClick={() => void togglePlayLater()}>
              {saving ? (isEn ? "Saving…" : "保存中…") : playLaterId ? (isEn ? "Remove Play Later" : "取消稍后再玩") : (isEn ? "Play Later" : "加入稍后再玩")}
            </ActionButton>
            <ActionButton onClick={onClose}>{isEn ? "Back to Catalog" : "返回游戏目录"}</ActionButton>
          </ActionGrid>
        </div>
      </div>
    </Focusable>
  );
}
