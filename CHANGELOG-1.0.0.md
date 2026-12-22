# DeckHarbor 1.0.0 发布候选说明

> 本版本聚焦 `0.5.5`–`0.9.0` 全部 104 项审查整改后的发布候选收敛：升级与回退演练、休眠唤醒与长时运行韧性、SteamOS Gaming Mode 多分辨率/双语/减少动效交互核验，以及可审计的 104 项证据台账与盲测执行包。

## 本轮核心交付（F1–F5 & R03）

### 1. 安装、升级、混装阻断与非破坏回退（F1 / R01）
- `py_modules/build_info.py` 修复 `generate_manifest()` 自动读取 `dist/frontend_build.json` 的逻辑，保证直接生成清单或打包产出的 `frontend_build_id` 与构建包内 `FRONTEND_BUILD_ID` 严格一致，消除部署后误报或漏报前后端混装。
- `tools/package_plugin.py` 新增必填运行构建检查（拒绝缺少 `dist/index.js`）、非发布文件拦截（禁止 `__pycache__`/`.pyc`/`tests/`/`settings.json`/`credentials` 进入归档）、随包附带 `CHANGELOG.md` 与校验文档，并在打包末尾自动解压执行 `inspect_archive_consistency()` 自检及输出 `.sha256` 与 `.manifest.json`。
- `.github/workflows/ci.yml` 增加候选包烟雾打包与一致性自检步骤；[docs/INSTALL.md](docs/INSTALL.md) 补充 `1.0.0` 升级前数据保护与不丢失游戏/存档的回退步骤。
- 新增 `tests/test_v100_f1_f3.py`：验证全新安装、从 `0.5.4` 遗留数据（含带空格路径、v1 下载队列、自定义设置键、`cloud_save_index.json`）两次幂等升级、混装触发与恢复、`self_updater.apply_update` + `_exchange_directories` 非破坏回退与打包一致性。

### 2. SteamOS Gaming Mode 多分辨率、输入与动效核验（F2 / R03）
- 升级 `tools/ui-review/{preview-runtime.js,check-layout.js,check-input.js}`，兼容 SteamOS Vite / React 19（`DFL` / `SP_REACTDOM.createPortal` + `DeckyPluginLoader.routerHook`）及传统 Webpack 环境。
- 在真实 Steam Deck OLED `SharedJSContext` 下完成 **196 项布局检查**（`1280×800`、`1280×720`、`800×600` 与 `300×800`/`360×800` 快捷菜单；`zh-CN` 与 `en` 双语长标题；全部主页面、设置子页、掌机管家标签页与 `prefers-reduced-motion: reduce` 动效关闭），`issueCount = 0`；全部 9 项输入与容错交互断言通过并写入 `tools/ui-review/result-1.0.0.json`。
- `src/SettingsPage.tsx` 为配置加载失败提示补充 `role="alert"`，实机 Gaming Mode 5 个核心路由（`854×534` DPI 缩放视口）零横向溢出、`mixed_build = false`、搜索框可聚焦且提示未丢失。

### 3. 长时稳定性与休眠唤醒恢复（F3）
- `src/downloadPoller.ts` 增加时钟跳变检测（超过 15 秒视为系统休眠唤醒，重置瞬时失败与重连退避计数）、`POLL_RPC_TIMEOUT_MS = 15000` 超时保护（防止挂起 RPC 永久锁死 `_polling`）、受保护的 `focus` / `visibilitychange` 触发 `resumeOnWake()`，以及 `destroy()` 对定时器、异步封面等待循环与 DOM 监听器的彻底清理。
- `py_modules/gamewatch.py` 与 `py_modules/download_queue.py` 通过壁钟与单调时钟差值识别 OS 休眠唤醒：避免刚唤醒时 Wi-Fi 未就绪把瞬时网络错误计入 `refresh_attempts` 上限、清理 `.done()` 回调、并在 `main.py` 后台泵循环增加 `RollingDownloadCoordinator.prune_locks()` 防止长跑锁泄漏。
- 实机 OLED 完成 30 次我的游戏看板 + 20 次目录分页 + 10 次队列拉取压力基准（总耗时 `1461.1 ms`，`DeckHarbor` RSS 稳定在 `116,124 KB -> 117,088 KB`，`aria2c` RSS `10,808 KB` 无增长，最新日志零 Traceback）。

### 4. 发布追踪与盲测执行包（F4 / F5）
- 新增 [docs/UAT-1.0.0.md](docs/UAT-1.0.0.md)：提供 5 张无辅助首用任务卡与 5 人 OLED / LCD 盲测观察记录表（当前明确标为「待执行」）。
- 新增 [docs/VALIDATION-104.md](docs/VALIDATION-104.md)：完整建立审查问题 `S01`–`R04` 共 **104 项** 到代码文件、自动化测试及实机验证结论的可追溯台账，严格区分已完成项与待实机/跨机/人工复测项。
