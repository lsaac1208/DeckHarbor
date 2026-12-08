# 0.5.1 · 全平台免 Key 智能封面补全引擎与已安装游戏一键补图

针对旧目录大量图床失效（如 `panyiwei.xyz` 拒绝连接、1,945 条空封面、SVG 占位符及 `thumbnails.libretro.com` `.webp` 404），全新推出免 API Key 的全平台按需封面补全引擎与「我的游戏」一键补图功能，让 PC、Switch 与全复古主机游戏都能自动加载并本地缓存高清封面。

## 核心升级

- **全平台免 Key 封面解析引擎（`py_modules/cover_resolver.py`）**：
  - **PC / 跨平台**：基于 Steam 商店中英文公开搜索接口匹配 `appid`，自动拉取竖版 `library_600x900.jpg`（失败回退 `header.jpg`）并在 `shared.akamai.steamstatic.com` / `shared.fastly.steamstatic.com` / `cdn.cloudflare.steamstatic.com` / `media.st.dl.eccdnx.com` 多 CDN 镜像间自动切换。
  - **Nintendo Switch**：内置精简离线封绘索引（`defaults/switch_cover_index.json.gz`，覆盖 23,428 款港/美区中英文 Switch 游戏），支持繁简中文与港台/大陆译名归一化（如 `薩爾達/塞尔达`、`馬力歐/马里奥`），0ms 离线命中后直连任天堂官方 `img-eshop.cdn.nintendo.net` 拉图。
  - **全复古主机（PS1 / PS2 / PS3 / PSP / GBA / NDS / 3DS / FC / MD / SFC / GC / Wii / Arcade）**：拉取并 30 天本地缓存 GitHub `libretro-thumbnails` `Named_Boxarts` 文件树（自动跳过 Git 符号链接），优先通过 `gcore.jsdelivr.net` / `raw.githubusercontent.com` / `testingcf.jsdelivr.net` 高速拉取精确 `.png` 盒绘；同时自动改写旧目录中失效的 `thumbnails.libretro.com/.../*.webp` 链接。
  - **可选 SteamGridDB 增强**：若在设置中配置了 `SteamGridDB API Key`，将优先匹配 600×900 竖版封面。
- **「我的游戏」优先本地 Steam 封面 + 一键补全（`toolbox_repair_covers`）**：
  - 新增本地路由 `GET /proxy/steam_grid/{appid}`，离线 0ms 直接读取 Steam 已有 `config/grid/{appid}p.{jpg,png,webp}`；已安装的模拟器工具自动展示内置 `/emulator_icons/{platform}.webp`。
  - 在「我的游戏」顶栏与「掌机管家」存储页新增 **「补全封面 / 一键补全缺失封面」** 按钮：批量补全缺失封面并原子写入 Steam `config/grid/`，同时修复 `installed_games.json` 中的失效链接，让 DeckHarbor 与 Steam 原生游戏模式同步展示完整封面。
- **封面代理与安全增强（`py_modules/tianyi_http.py`、`main.py`）**：
  - 白名单补齐 `switch.cdn.fortheusers.org`、`shared.st.dl.eccdnx.com`、`cdn.jsdelivr.net`、`img-eshop.cdn.nintendo.net` 等合法图床并保持严格非公网 IP SSRF 防护与魔数校验。
  - 修复 `_proxy_cover_url()` 潜在的二次代理包裹问题；目录中的空封面与 SVG 占位符自动携带游戏名与平台参数交由本地代理按需补图；封面磁盘缓存上限由 150 MB 提升至 300 MB。
