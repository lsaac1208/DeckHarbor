# 0.5.2 · 2D 手柄网格导航修复与 Steam 首页横向宽图封面补全

针对 Steam Deck 游戏模式实机反馈的两项核心体验问题完成精准修复：

## 核心修复

- **修复库内 `DECKHARBOR` 页及全局 2 列按钮的手柄导航逻辑（`src/ui.tsx`、`src/QuickAccessEntry.tsx`、`src/ToolboxPage.tsx`、`src/EmuManagerPage.tsx`、`src/library/ExternalGameDetails.tsx`）**：
  - 新增 `<ActionGrid>` 组件，将 2 列按钮按行包裹在 `<Focusable flow-children="row">` 与外层 `<Focusable flow-children="column">` 中，同时为页头按钮组补齐横向焦点容器。
  - 修复此前在 Steam 库 `DECKHARBOR` 标签页按方向键 `↓` 时逐个从左到右步进的问题：现在按 `↑/↓` 沿当前列上下切换（如 `掌机管家 → 发现游戏 → 设置`），按 `←/→` 在左右两列间自由切换。
- **彻底修复 Steam 首页 1 号位横向宽图封面显示蓝底白字的问题（`py_modules/cover_resolver.py`、`main.py`、`src/downloadPoller.ts`、`defaults/switch_cover_index.json.gz`）**：
  - 修正 `downloadPoller.ts` 中 `SteamClient.Apps.SetCustomArtworkForApp` 的官方资产枚举值（`0=竖版p`、`1=横幅_hero`、`2=透明Logo`、`3=首页横向宽图""`），新安装游戏自动同步拉取并应用全部 4 类封面资产。
  - 升级内置离线 Switch 封绘索引至 `v3`（23,263 款主体游戏全部补齐任天堂官方 16:9 横向 `bannerUrl`）。
  - 升级「一键补全缺失封面（`repair_installed_covers`）」同时检测并补齐 Steam 首页 1 号位横向宽图 `{appid}.{ext}`（PC 自动拉取 `header.jpg`、Switch 自动拉取官方 `bannerUrl`、复古平台优先复用横幅/封面兜底），杜绝任意已安装游戏在 Steam 首页大卡出现蓝底白字。
