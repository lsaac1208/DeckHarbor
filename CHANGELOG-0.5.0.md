# 0.5.0 · 掌机管家（Toolbox）、双语国际化与 Steam Deck OLED 旗舰升级

跳出传统“游戏下载列表”原始框架，将 DeckHarbor 升级为面向 Steam Deck / SteamOS 的一站式掌机游戏库与系统维护中心，全面保持全部既有 Decky RPC 与本地数据兼容。

## 突破性新功能（掌机管家 · Toolbox Hub）

- **存储与 Proton 体检清理顾问（`py_modules/storage_advisor.py`）**：一键统计本机与 SD 卡磁盘空间、DeckHarbor 缓存/下载/存档快照/日志占用、Steam `shadercache` / `compatdata` 体积以及已安装的 GE-Proton / 自定义兼容层列表；跨库扫描孤立 `shadercache` 与 `compatdata` 并标注是否含游戏存档，所有清理动作显式确认、防 symlink/挂载点越界并二次核验已安装 AppID，绝不误删在玩游戏。
- **零配置本地模拟器探测与批量 ROM 雷达（`py_modules/emu_discovery.py`）**：自动识别本机 EmuDeck AppImage、RetroDECK、Flatpak 独立模拟器（DuckStation / PCSX2 / RPCS3 / PPSSPP / mGBA / melonDS / Azahar / RetroArch）与 DeckHarbor 既有目录，一键关联并生成兼容启动脚本；扫描 `~/Emulation/roms`、`~/retrodeck/roms` 及已配置目录中的 ROM，按平台过滤去重并支持多选批量导入 Steam 游戏库。
- **本地存档时光机（`py_modules/save_snapshots.py`）**：不依赖任何云盘账号即可为已安装的 PC 与模拟器游戏创建本地 `.tar.gz` 存档快照（每游戏保留最近 5 份自动滚动清理）；恢复前自动创建 `auto-before-restore` 安全回滚快照，使用临时文件校验与原子替换落盘，中途失败自动回滚恢复原状，彻底杜绝坏档或符号链接穿越风险。
- **可校验 GitHub Releases 自主更新器（`py_modules/self_updater.py`）**：接入 `lsaac1208/DeckHarbor` 官方 Releases API，严格限制下载来源与重定向域白名单，下载后执行完整 SHA-256 校验与 ZIP 安全解压校验，自动保留本机 SteamOS 原生运行依赖（`defaults/bin/*` 与 `py_modules/libnewfreedeck_core.so`），通过原子目录交换（`renameat2` `RENAME_EXCHANGE`）完成无损更新并保留回滚备份。

## 前端交互、双语国际化与容错升级

- **中英双语国际化（`src/i18n.ts`）**：支持自动跟随 Steam / 浏览器语言或在设置中手动切换 `简体中文` / `English`，实时同步至全部核心页面、快速访问面板、掌机管家与设置中心。
- **Steam 库标签融合自愈熔断器（`src/libraryTabs.ts`）**：当未来 Steam 客户端 UI 更新导致 `/library` 路由补丁异常或核心模板标签缺失时，自动安全熔断、持久化停用状态并在快速访问面板与设置页给出清晰提示，同时支持一键手动开关与恢复，永不拖垮 Steam 原生游戏库。
- **Steam Deck OLED 视觉与手柄体验打磨**：全新四标签「掌机管家」页面（存储与兼容层 / 模拟器与 ROM / 存档时光机 / 插件更新），「我的游戏」补齐手柄友好的快速快照按钮，设置页新增语言切换、SteamGridDB API Key 配置、库标签融合熔断开关与掌机管家入口；移除模拟器管理页 15 秒无条件后台轮询与未使用的展示页代码。

## 安全与 SteamOS 兼容加固

- **彻底移除全局不安全 SSL 覆盖**：删除 `main.py` 中的 `ssl._create_unverified_context` 全局覆写，全链路统一使用基于 SteamOS 系统 CA 证书束的严格 TLS 校验（`steamos_ssl_context()`），覆盖云存档、百度/天翼客户端、封面代理、模拟器源与自更新器。
- **本地 HTTP 服务防 DNS Rebinding**：`127.0.0.1:20065` 本地服务新增 `_loopback_host` 中间件，强制校验 `Host` 头仅允许 `127.0.0.1:20065` / `localhost:20065`，拦截跨站恶意 Host 请求。
- **隐私与封面增强**：停止在运行日志中记录云盘提取码；支持通过设置中的 SteamGridDB API Key 获取高清竖版封面（`600x900`）。
