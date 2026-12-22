import type { CatalogItem, DownloadPreflight, SettingsData } from "./api";

export type InstallStorageOption = {
  id: string;
  label: string;
  downloadPath: string;
  installPath: string;
  disabled: boolean;
  notice?: string;
};

export type InstallPreflightView = {
  downloadSizeText: string;
  installSizeText: string;
  stagingSizeText: string;
  sameVolumePeakText: string;
  downloadFreeText: string;
  installFreeText: string;
  canInstall: boolean;
  blockingReason: string;
  unknownNotice: string;
};

export function formatByteSize(bytes?: number | null): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes <= 0) return "未知";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = bytes;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(i > 0 ? 1 : 0)} ${units[i]}`;
}

export function deriveInstallTargets(
  settings?: Partial<SettingsData> | null,
  preflight?: DownloadPreflight | null,
): { options: InstallStorageOption[]; hasRemovableCard: boolean } {
  const defaultDl = String(settings?.download_path || "").trim();
  const defaultInst = String(settings?.install_path || defaultDl || "").trim();
  const options: InstallStorageOption[] = [
    {
      id: "default",
      label: defaultInst ? `默认路径 (${defaultInst})` : "默认内置存储",
      downloadPath: defaultDl,
      installPath: defaultInst,
      disabled: false,
    },
  ];
  const removable = (preflight?.removable_mounts || []).filter(
    (m) => m && m.is_removable !== false && m.mounted !== false && Boolean(m.path),
  );
  for (const m of removable) {
    const freeTxt = m.free_bytes ? ` · 可用 ${formatByteSize(m.free_bytes)}` : "";
    options.push({
      id: m.path,
      label: `${m.label || "外置存储卡"}${freeTxt}`,
      downloadPath: `${m.path}/DeckHarbor/downloads`,
      installPath: `${m.path}/DeckHarbor/games`,
      disabled: false,
    });
  }
  if (removable.length === 0) {
    options.push({
      id: "removable_unavailable",
      label: "外置存储卡（未检测到可用卡）",
      downloadPath: "",
      installPath: "",
      disabled: true,
      notice: "未检测到可用外置存储卡，请插入并挂载 microSD 卡后再切换",
    });
  }
  return { options, hasRemovableCard: removable.length > 0 };
}

function warningToChinese(code: string): string {
  switch (code) {
    case "download_volume_unmounted":
      return "下载目标存储卡未挂载";
    case "install_volume_unmounted":
      return "安装目标存储卡未挂载";
    case "download_space_insufficient":
      return "下载卷可用空间不足，请更换存储位置或清理空间";
    case "install_space_insufficient":
      return "安装卷可用空间不足，请更换存储位置或清理空间";
    case "same_volume_peak_insufficient":
      return "下载与解压位于同一磁盘，同盘峰值空间（下载包 + 解压后体积）不足";
    default:
      return "";
  }
}

export function deriveInstallPreflightView(
  game: Partial<CatalogItem>,
  preflight?: DownloadPreflight | null,
): InstallPreflightView {
  const downloadSizeText = preflight?.download_known && preflight.download_bytes
    ? formatByteSize(preflight.download_bytes)
    : (game.size_text || (game.size_bytes ? formatByteSize(game.size_bytes) : "未知"));

  // D09: 未知安装体积绝不拿 size_text / 下载体积冒充
  let installSizeText = "未知";
  if (preflight?.install_known && preflight.install_bytes) {
    installSizeText = formatByteSize(preflight.install_bytes);
  } else if (game.install_size_text && game.install_size_text.trim()) {
    installSizeText = game.install_size_text.trim();
  } else if (game.install_size_bytes && game.install_size_bytes > 0) {
    installSizeText = formatByteSize(game.install_size_bytes);
  }

  let stagingSizeText = "未知";
  if (preflight) {
    if (preflight.staging_bytes === 0) {
      stagingSizeText = "0 B（免解压）";
    } else if (preflight.staging_bytes && preflight.staging_bytes > 0) {
      stagingSizeText = formatByteSize(preflight.staging_bytes);
    }
  }

  let sameVolumePeakText = "-";
  if (preflight) {
    if (preflight.same_volume) {
      sameVolumePeakText = preflight.same_volume_peak_bytes
        ? `${formatByteSize(preflight.same_volume_peak_bytes)}（同盘峰值）`
        : "未知（安装体积未知，请保留充足余量）";
    } else {
      sameVolumePeakText = "跨卷独立（无同盘叠加峰值）";
    }
  }

  const downloadFreeText = preflight?.download_volume?.ok
    ? formatByteSize(preflight.download_volume.free_bytes)
    : "未就绪";
  const installFreeText = preflight?.install_volume?.ok
    ? formatByteSize(preflight.install_volume.free_bytes)
    : "未就绪";

  const warnings = preflight?.warnings || [];
  const blockingMessages = warnings.map(warningToChinese).filter(Boolean);
  const canInstall = preflight ? Boolean(preflight.sufficient) : true;
  const unknownNotice = warnings.includes("install_size_unknown") && installSizeText === "未知"
    ? "安装后实际体积未知，请确认目标盘留足解压空间"
    : "";

  return {
    downloadSizeText,
    installSizeText,
    stagingSizeText,
    sameVolumePeakText,
    downloadFreeText,
    installFreeText,
    canInstall,
    blockingReason: canInstall ? "" : (blockingMessages[0] || "目标存储空间或挂载状态不满足安装要求"),
    unknownNotice,
  };
}
