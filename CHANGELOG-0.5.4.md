# DeckHarbor 0.5.4 变更记录

## 多网盘与直链载具扩展
- **新增 4 类网盘/直链提供方**：新增 `direct`（HTTP/HTTPS 直链与 OpenList/AList v3，`py_modules/cloud/direct/provider.py`）、`quark`（夸克网盘 Cookie 转存直链，`py_modules/cloud/quark/provider.py`）、`123pan`（123 云盘公开分享解析，`py_modules/cloud/pan123/provider.py`）和 `ctfile`（城通网盘公开文件与目录解析，`py_modules/cloud/ctfile/provider.py`），并通过 `py_modules/cloud_download.py` 统一分享解析、凭证解析与 `openpath` 目录/分卷匹配。
- **凭据隔离与脱敏加固**：`py_modules/cloud/session.py` 增加并发保存 `epoch` 防覆盖保护；夸克 Cookie、百度 `access_token` 与 AList 凭据仅限匹配域名/同源请求发送；前端设置页（`src/SettingsPage.tsx`）新增多网盘凭据配置入口与双语文案（`src/i18n.ts`），并在队列持久化、IPC 返回和错误日志中剥离敏感参数及请求头。

## PC 下载队列、直链刷新与安装失败恢复
- **滚动队列与直链自动刷新**：新增 `py_modules/download_queue.py` 并加固 `py_modules/download_engine.py` 的 `aria2c` 参数（禁用 IPv6、`max-concurrent-downloads=2`、`split=4`），支持多文件/分卷按批滚动派发、直链过期自动刷新并保留 `.aria2` 续传分片、`changeUri` 跨域变更时防鉴权请求头泄露，以及重启后安全恢复队列状态。
- **不可恢复错误精准识别**：当 `aria2` 返回 `status=400`、`404`、`416`、`451` 或 `UserStatusFreezed` 时不再盲目重试；针对天翼云盘 `errorCode=22` + `status=400` 自动探测 `.cloud.189.cn` 错误 XML 并在 `src/api.ts` 中输出明确的中文失败提示。
- **目录备注密码、`PC.zip` 目录命名与一键重试安装**：`main.py` 自动从目录条目的 `notes` 解析压缩包解压密码（在 IPC 中脱敏保存并支持解压时动态回查目录），遇到 `PC.zip` 等通用占位归档名时优先按 `title_en` 生成安装目录；下载任务队列卡片（`src/library/DownloadStack.tsx`）新增失败后按 `A` 键直接「重试安装」，`_read_stderr` 兼容无 `stderr` 句柄的进程对象。

## Steam Deck 模拟器手柄兼容修正
- **Lime3DS / Citra & mGBA**：更新 `py_modules/emulator_adapters.py`，将 Lime3DS / Citra 预设映射切换为 `guid:0` 以兼容 SDL2 2.26+ CRC16 GUID 变化，并为 mGBA 写入 `gba.input.SDLB`、`Microsoft X-Box 360 pad 0` 与 `Steam Virtual Gamepad` 便携全屏及 Steam Deck 手柄按键映射。
