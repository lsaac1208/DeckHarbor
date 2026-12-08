# 0.4.7 · 性能、安全与稳定性系统重构

围绕续航、流畅度、数据安全、安全边界和包体体积完成一轮前后端系统重构，保持全部既有 Decky RPC 接口与数据路径兼容。

## 后端性能、可靠性与安全

- **单实例 `aria2c` 与孤儿会话清理**：主流程统一使用 Python `DownloadEngine`（保留 Rust 解压引擎），避免双 `aria2c` 实例争抢同一份 `aria2.session` / `aria2.log`。启动前自动清理未被插件追踪的失效会话条目，限制重试与连接数（`--max-tries=5`、`--max-file-not-found=3`、`--log-level=warn`、`--split=8`），消除失效直链导致的后台空转与日志膨胀。
- **限时卸载与资源回收**：追踪后台异步任务并设置限时退出边界，收紧本地 HTTP 服务停机超时、关闭冗余 per-request access log，显式释放封面与 QR 会话并异步回收子进程。
- **封面代理安全与缓存治理**：`/proxy/cover` 增加可信域名白名单与 DNS 校验（兼容 SteamOS `steamcommunity302` 本地代理与系统 CA 证书束），校验 HTTP 200、图片 MIME/魔数及 5MB 上限，拒绝缓存 404/HTML 错误页；增加同 URL 并发合并、60 秒负缓存、按主机退避及 150MB 磁盘 LRU 清理。
- **云存档原子写入与路径边界保护**：云存档恢复先下载至临时文件并校验 HTTP 状态与 MD5，验证通过后再通过 `os.replace()` 原子替换本地存档，避免坏档覆盖或误删原有存档；所有恢复路径执行 `realpath` 边界检查；上传改为新版本写入成功后再推进索引。
- **百度 OAuth 与事务加固**：修复百度 OAuth 回调 `SessionStore.save()` 传参错误与凭据加载校验，补齐单次 OAuth `state`、HTML 转义与 `0600` 原子写凭据；`installed_shortcut_appids` 增加基于 `installed_games.json` 的 `mtime` + TTL 缓存；序列化设置读写；`shortcuts.vdf` 改为原子落盘且解析失败时不再截断覆盖；目录刷新失败也会通知前端结束「后台更新中」状态。

## 前端流畅度、手柄交互与打包瘦身

- **消除后台常驻轮询**：移除 `libraryTabs` 与「我的游戏」的 10 秒常驻轮询以及来源页的 5 秒轮询，改为启动、安装事件与页面可见性触发（可见时 60 秒兜底）；修复 `/library` 路由补丁二次渲染失效及卸载时的完整 `unpatch` 与计时器清理。
- **首页书架按视口加载与体验优化**：首页书架接入 `IntersectionObserver`（`rootMargin: 300px`），仅首屏前 2 行各预加载 4 张封面，其余 `loading="lazy"`；移除聚焦时残留的 `<link rel="preload">`；封面失败显示首字占位；安装层改用轻量 CSS 渐变替代 `blur(64px)` 双解码；目录部分失败时显示温和降级提示条。
- **下载队列自适应退避与手柄焦点**：排队无进展任务降低轮询频次而不误标失败，连续 RPC 故障保护与空闲自动停表；修复搜索结果首行按上回到搜索框的焦点断路，统一加载更多焦点样式，修复 `.nfd-page` 在游戏模式顶栏下的裁切并支持 `prefers-reduced-motion`。
- **构建与发布瘦身**：构建前自动清空 `dist/` 杜绝旧哈希分包残留；移除生产包中未使用的展示页路由；将 Linux 专用 Rollup 包移至 `optionalDependencies` 以兼容跨平台开发；打包脚本动态收录 `CHANGELOG-*.md`，并在 `ludusavi_manifest.json` 有效非空且 `dist/emulator_icons` 存在时自动剔除冗余的 YAML 清单与重复图标目录。
