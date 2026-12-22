# 验证记录

## 1.0.4 候选版复测 · 2026-12-22

- macOS Python 3.12 和 Steam Deck OLED 隔离环境各完成 259 项后端测试。独立的原始 13 项复核均通过，部分断言已收进 259 项，不叠加计数。前端 40 项测试、类型检查和生产构建通过。无 dist 的干净副本通过后端测试，离线 npm ci 后构建出的入口文件逐字节一致。
- [界面证据](../tools/ui-review/result-1.0.4.json)覆盖中英文、三种页面尺寸及侧栏。208 次 DOM 测量未触发脚本规则，10 个交互断言和 18 个安装及启动前弹窗断言通过。安装详情包含长标题和提交错误，Tab 与 Shift+Tab 实测首尾焦点。使用 Steam 组件、模拟后端和合成输入，英文冲突、离线弹窗检查了交给弹窗的文案及取消行为。
- [设备安装演练](../tools/verify_deck_install.py)在隔离 HOME 下使用两个合成 ZIP。第二个 ZIP 内的 level1.pak 校验失败，保留首包，用随包 aria2c 从环回测试服务补第二包，用 7zz 解压后比对全部内容，调用实机 Rust 核心定位启动文件，使用隔离 VDF 和兼容层配置完成回读，保留原有冲突。
- Steam 真库独立演练使用临时快捷方式。设置名称后确认唯一入口，实机回读程序和启动目录通过。移除后原有 48 条记录逐条相同。此项没有启动测试文件或修改真实 Proton 配置。
- 尚未验证完整《过山车之星》包、游戏内实际读档、LCD、实体手柄与纯触屏矩阵、软键盘、真实双机云同步、实体 microSD 热插拔、分阶段休眠和长时使用、五人盲测。候选版沿用 Deck 已有 Rust 动态库和模拟器适配器。
- [源码 CI](https://github.com/lsaac1208/DeckHarbor/actions/runs/50950129579) 已通过前端、后端、打包及 Rust 测试与构建。正式包的 Lime3DS 手柄预设采用仓库的 `guid:0`，实机候选包使用固定 GUID。该差异未经过实体手柄复测。

## 1.0.0 及更早版本的历史记录

- 1.0.0 发布候选（`F1`–`F5` + `R03` 收敛，已完成本机全套回归、CI 打包检查与 Steam Deck OLED 实机布局/交互/压力验证；剩余跨设备、LCD、2 小时实玩及 5 人盲测缺口见 [VALIDATION-104.md](VALIDATION-104.md) 与 [UAT-1.0.0.md](UAT-1.0.0.md)）：
  - **本机回归**：240 项 Python 后端回归测试（新增 `tests/test_v100_f1_f3.py` 覆盖 `package_plugin.py` 干净打包与一致性校验、全新安装与从 `0.5.4` 遗留数据两次幂等升级、混装触发修复与 `self_updater.apply_update` + `_exchange_directories` 非破坏回退、`GameWatch` 休眠时钟跳变与完成回调清理、`RollingDownloadCoordinator` 唤醒恢复及 50 任务并发锁清理与 30x/20x 混态压力）、40 项前端回归测试（`tests/frontend.test.cjs`，新增 `DownloadPoller` 休眠断连重置、挂起 RPC 15 秒超时释放、`resumeOnWake` 与 `destroy()` 清理验证及 UI review 覆盖矩阵断言）、`npm run typecheck`、`npm run build` 与 `tools/check_public_repo.py` 全部通过；`py_modules/emulator_adapters.py` 保持未改。
  - **Steam Deck OLED 实机运行（SteamOS / Decky v4.0.0）**：
    - 在部署实测阶段发现并现场修复了 `py_modules/build_info.py`（未显式传参时未自动读取 `dist/frontend_build.json` 导致设置页检测到 `frontend_build_id mismatch`）；修复并重新部署热重载后，`get_build_info` 返回 `version=1.0.0`、`mixed_build=false`、`adapter_mismatch=false`、`files_checked=59`、`backend_build_id=1b2cff6d449e`、`frontend_build_id=f9f137f24ee9`（部署与设置页访问前后一致），单实例 `DeckHarbor`（`PID 47703`）与 `aria2c`（`PID 47707`）运行正常且无孤儿进程。
    - **UI 布局与交互审查（`tools/ui-review/result-1.0.0.json`）**：针对 SteamOS React 19 + `DFL`/`SP_REACTDOM.createPortal` 适配 `tools/ui-review/{preview-runtime.js,check-layout.js,check-input.js}`，在 OLED `SharedJSContext` 完成 **196 项布局检查**（`1280×800`、`1280×720`、`800×600` 全页面/子页、`300×800` 与 `360×800` QAM、`zh-CN` 与 `en` 双语、长标题、最小触控尺寸及 `prefers-reduced-motion: reduce` 动效抑制，结果 `issueCount=0`、`reducedMotionActive=true`、`reducedTransition="0s"`），9 项输入与失败恢复断言全部 `true`。
    - **真实 Gaming Mode 路由与 F3 压力基准**：大屏幕窗口（DPI 缩放视口 `854×534`）下实测 `/newfreedeck/my-library`、`/newfreedeck/library`（含搜索输入框实际聚焦 `focused=true`）、`/newfreedeck/emulators`、`/newfreedeck/toolbox` 与 `/newfreedeck/settings` 均正常渲染且零横向溢出、无混装报错；连续执行 30 次 `library_dashboard`（平均 `36.03 ms`）、20 次 `list_catalog` 分页（平均 `14.18 ms`）与 10 次 `download_list`（平均 `7.50 ms`），60 次实机 RPC 总耗时 `1461.1 ms`、`DeckHarbor` RSS 稳定在 `116,124 KB -> 117,088 KB`、`aria2c` RSS `10,808 KB` 无变化，最新插件日志无 `Traceback`。
    - **完整台账与盲测包**：104 项追溯表见 [docs/VALIDATION-104.md](VALIDATION-104.md)，玩家首用任务卡与 5 人记录表见 [docs/UAT-1.0.0.md](UAT-1.0.0.md)（标记 `待执行`）。

- 0.9.0（本机离线回归与 Steam Deck OLED 实机运行时验证完成；双真机硬件同步与真实天翼账户端到端互写未实测，仅保留隔离多设备模拟闭环证据）：
  - **本机回归**：234 项 Python 后端回归测试（含新增 `tests/test_v090_e1_e7.py` 覆盖 `E1`–`E7`：模拟器阶段化就绪/验证重置、更换可执行程序影响预览/批量安全修复与两类备份清理、`resolve_game_save_scope` PC/ROM 统一映射/防泛目录与 `.iso`/`.log`/`>64 MiB` 无关文件过滤、超时/离线/损坏清单精确报错、整批暂存下载原子提交与全失败回退、`LocalIndex` 离线待上传跨重启持久化、同内容 MD5 无冲突、安装恢复独立开关门禁、`GameWatch` 外部运行中防覆盖延迟确认，以及双设备隔离存储模拟离线→远端更新→重载锁止→`keep_both` 落盘→备份恢复与同模拟器双 GBA ROM 零串档闭环）、39 项前端回归测试（`tests/frontend.test.cjs`，含 `0.9.0` 批量 ROM 队列冻结/重试追踪、`runPrelaunchSyncGate` 启动前门禁/离线继续确认/冲突取消阻断、`SyncTaskQueue` 服务端权威同步及保存失败回滚与 `E1`–`E6` 双语键值成对校验）、TypeScript 类型检查、单入口生产构建及公开仓库凭据检查全部通过；`py_modules/emulator_adapters.py` 保持未改。
  - **Steam Deck OLED 实机运行（SteamOS / Decky v4.0.0）**：
    - `DeckHarbor 0.9.0` 部署（保留实机 `defaults/bin/{aria2c,7zz}`、`py_modules/libnewfreedeck_core.so` 与 `py_modules/emulator_adapters.py`）并热重载成功：`get_build_info` 返回 `version=0.9.0`、`mixed_build=false`、`files_checked=59`、`backend_build_id=11c5f0dcf6cf`、`frontend_build_id=bb34d96458af`；清理遗留旧 `aria2c` 后确认单实例 `DeckHarbor`（`PID 47083`）与 `aria2c`（`PID 47088`）运行正常。
    - 实机 `get_settings` 返回三项独立开关（`cloud_save_auto_upload=true`、`cloud_save_sync_on_launch=true`、`cloud_save_auto_restore_on_install=false`）；`emulator_inventory` 正确报告 9 项模拟器为「待验证」与 `3ds` 为「待配置」；`emulator_impact_preview(ps2)` 检出 3 款受影响游戏并保护缺少 `rom_path` 条目不盲改；`cloud_save_download({})` 在无 `game_id` 且无 `confirm_batch` 时正确拦截全库批量恢复；`cloud_save_preview` 在 43 款真实条目中精准拦截 3DS 247 MB `.app` 与 OpenGL/DXVK 缓存文件（将筛选后的 `psp` `UCAS40265-GAMEDAT`、`ps2` `Mcd001.ps2`、`3ds` `sdmc/.../data/` 与 PC 真实存档纳入范围），随后经 `check_public_repo.py` 核对干净；Gaming Mode CEF 实测 `/newfreedeck/settings`「云存档」页、`/newfreedeck/toolbox`「本地存档时光机」与「版本更新」页（`备份与保留管理`）及 `/newfreedeck/emulators`「模拟器中心」正常渲染并回归 `/library/home`。

- 0.8.0（本机离线与 Steam Deck OLED 实机运行时验证完成）：
  - **本机回归**：230 项 Python 后端回归测试（含新增 `tests/test_v080_m1_m5.py` 覆盖 `M1`–`M5` 统一可用性判定与 `library_relocate_game` 重定位、`installed_shortcut_appids` 离线隔离与回接恢复、`GameWatch` `game_running_changed` 状态推送、手工编辑/封面保护与 `managed_files=False` 保持、`download_cleanup_files` 与跨设置变更的 `delete_archive` 释放统计、`storage_advisor` 分卷统计/缓存节流/`needs_repreview` 以及 `save_snapshots` 分池轮转/索引/导出/确认重绑/主页实时状态）、38 项前端回归测试（`tests/frontend.test.cjs`，新增 `L11` 异常响应保留库标签、`resolveLibraryPrimaryAction`、`hasActiveLibraryFilters`、`deleteArchive` 错误提示、`ToolboxPage`/`SettingsPage` 非递归与双语键成对校验）、TypeScript 类型检查、单入口生产构建及公开仓库凭据检查全部通过；`py_modules/emulator_adapters.py` 保持未改。
  - **Steam Deck OLED 实机运行（SteamOS / Decky v4.0.0）**：
    - `DeckHarbor 0.8.0` 热重载并生成一致清单（`mixed_build=false`、`files_checked=59`、`backend_build_id=08d55941b1ce`、`frontend_build_id=b437fd3724b2`）；实机清理遗留旧 `aria2c`，确认单实例 `DeckHarbor`（`PID 46431`）与 `aria2c`（`PID 46435`）运行正常。
    - 实机验证并在 `installed_games.py` 修复实盘遗留兼容问题（带空格未加引号绝对路径不被 `shlex.split` 截断、legacy `*_emulator` 优先判为模拟器工具、无 `rom_path` 历史 ROM 回退 `install_dir`、已解包 PS3 `EBOOT.BIN` 识别），使实机 43 款既有游戏/模拟器全部真实可用（`unavailable=0`、`installed_shortcut_appids=43`）；验证 `toolbox_storage_overview` 分卷卡片与缓存/节流（`cached=[false, true, true]`），并在实机《实况足球6最终进化版》（`PS2CH036`）完成快照带时间戳命名创建、置顶、受影响文件预览、导出打包、`library_dashboard` 实时回读与安全删除还原；Gaming Mode CEF 实测 `/newfreedeck/my-library`（每行收敛为 `启动` + `更多` 双主按钮与分项大小展示）、`/newfreedeck/toolbox`（分卷概览、可折叠存档路径、剩余槽位与搜索框）及 `/newfreedeck/settings` 正常。

- 0.7.0（本机离线与 Steam Deck OLED 实机运行时验证完成）：
  - **本机回归**：225 项 Python 后端回归测试（含新增 `play_later` 同链隔离/外链收藏/离线字段非破坏合并与 `catalog_features` 失败更新不误推送测试）、37 项前端回归测试（`tests/frontend.test.cjs`，新增 `C1`–`C7` 优先级排序/连续进度/状态机、`GamepadButton` 统一导航、大列表 90 卡窗口化、防误关弹窗实例令牌、QR 串行轮询与卸载拦截、按需登录判定、外部条目价格/体积分离、纵横比构图与设置去重校验）、TypeScript 类型检查、单入口生产构建、目录与回归测试集及公开仓库凭据检查全部通过；`py_modules/emulator_adapters.py` 保持未改。
  - **Steam Deck OLED 实机运行（SteamOS / Decky v4.0.0）**：
    - `DeckHarbor 0.7.0` 热重载并生成一致清单（`mixed_build=false`、`files_checked=59`）；验证 `list_catalog` 冷启动自动就绪及分组缓存生效（7,284 款目录可无关键词浏览）与 `play_later` 组合标识/外部源条目/非破坏合并后干净恢复原列表。
    - Gaming Mode CEF 实机验证 `/newfreedeck/library` 统一为单一「搜索与目录」标签页并渲染 50 张卡片、安装浮层直出「稍后再玩」与「安装」「关闭」（移除禁用占位菜单）、设置页消除重复节标题与控件标题，关闭弹窗后页面状态与导航恢复正常。
- 0.6.0（本机离线与 Steam Deck OLED 实机运行时验证完成）：
  - **本机回归**：223 项 Python 后端回归测试（覆盖 `B1`–`B8`）、34 项前端回归测试（`tests/frontend.test.cjs`）、TypeScript 类型检查、单入口生产构建、带占位二进制的隔离整包打包清单校验与公开仓库凭据检查；`py_modules/emulator_adapters.py` 保持未改。
  - **Steam Deck OLED 实机运行（SteamOS / Decky v4.0.0 / 天翼云盘已登录）**：
    - 基础检查：`get_build_info` 一致（`0.6.0`、`mixed_build=false`、`files_checked=59`）、`download_tasks.json` 自动备份并迁移为 schema v2；`/tmp` 下实测实机版 `aria2c 1.36.0` + `.partmeta.json` + 1 字节偏差拦截、实机版 `defaults/bin/7zz` CRC 坏包成员定位与完整解压、实机版 `libnewfreedeck_core.so`；Gaming Mode CEF 实测首页（含恢复按钮）、掌机管家、我的游戏、发现库与设置页。
    - 真云盘全链路端到端验证（临时安装并清理 `100210`《硬币桌：豪华版》65,979,491 B，事后完整还原 43 款游戏 / 48 条快捷方式）：验证 `request_id` 幂等去重、隔离目录与暂停/恢复下载、7zz 暂存解压提交、`AddShortcut` 创建快捷方式、`proton_experimental` 与单 `~/lsfg %command%` 回读核验 `verified_playable=true`、4 张 Steam CDN 封面异步落盘不阻塞入库、原压缩包自动删除、插件重载持久化，以及通过 Steam `Proton - Experimental` 实际拉起进程、退出与干净卸载还原；另确认《过山车之星》`res_778` 分享可正常解析（`12,296,412,167` B）。
- 0.5.5（本机离线与门禁回归完成；实机部署待确认）：215 项 Python 后端回归测试（含新增 `tests/test_a1_build_manifest.py`、`tests/test_a2_a3_save_safety.py`、`tests/test_a4_a5_a6_safety.py` 以及 `A7` 全部 P0/P1/P2 端到端阻断回归；覆盖 8 项 P0：`S01`、`S02`、`S03`、`S04`、`D01`、`L01`、`T01`、`T02` 与 `S17`、`L03`、`L15`、`T03`、`T05`、`R01`）、30 项前端回归测试（`tests/frontend.test.cjs`）、TypeScript 类型检查、单入口生产构建、带占位二进制的隔离整包打包清单校验及公开仓库凭据检查全部通过；`emulator_adapters.py` 保持未改。
- 0.5.4：189 项 Python 后端回归测试（含新增 `tests/test_cloud_providers.py`、`tests/test_pc_download_matching.py`、`tests/test_pc_download_recovery.py`、`tests/test_pc_integration.py`）、29 项前端回归测试（`tests/frontend.test.cjs`）、TypeScript 类型检查、单入口生产构建与公开仓库凭据检查全部通过。Steam Deck OLED（SteamOS / Decky v3.3.1）实机验证：`plugin_loader.service` 重启后 `DeckHarbor`（`PID 14874`）与 `aria2c`（`PID 14905`）正常运行，实测 `res_778`（《过山车之星》）目录 `notes` 密码 `123` 提取与 `7zz t` 校验通过、通用名 `PC.zip` 目录映射为 `Planet Coaster`，并实网验证 `38181`（《异星铁路》）HTTP 400 不重试及 `UserStatusFreezed` XML 原因探测准确；同步合入 `emulator_adapters.py` 的 Lime3DS `guid:0` 与 mGBA `SDLB` 手柄预设。
- 0.5.3：新增 PS3/FC/MD 下载、分卷去重与 LSFG 防双 `%command%` 回归测试（7 项），模拟器库特性回归（27 项实机 Python 3.14）、前端回归（22 项）、TypeScript 类型检查、单入口生产构建与公开仓库凭据检查全部通过。Steam Deck OLED 实机全量目录核验：PS3 194/194、FC 1,475/1,475、MD 191/191 全部命中；真实天翼云 `download_start` 端到端测试 PS3（单包 `PS3CH001` 与 8 分卷 `PS3CH002`）、FC《敲冰块》、MD《悟空外传》全部成功；全部 10 个模拟器与 31 条快捷方式启动体检通过（`issues=0`）。
- 0.5.2：107 项 Python 后端回归、22 项前端回归、TypeScript 类型检查、单入口生产构建与公开仓库凭据检查全部通过。Steam Deck OLED（SteamOS 3.9.5 / Decky v3.3.1）实机验证：全部 16 款已安装游戏同时具备竖版 `{appid}p.*` 与 Steam 首页 1 号位横向宽图 `{appid}.*`（16/16，`failed: 0`），通过 `SetCustomArtworkForApp(appid, ..., 3)` 实时推送 `咩咩启示录` / `极速骑行6` / `仁王3` / `塞尔达传说 智慧的再现` / `GT赛车` 宽图生效；`ActionGrid` 修复库内 `DECKHARBOR` 等 2 列按钮组的 2D 手柄方向键导航。

- 0.5.1：107 项 Python 后端回归（含新增 `tests/test_v051_covers.py` 10 项测试覆盖标题清洗、Steam 多 CDN 镜像切换、Libretro `.webp`→`.png` 高速镜像改写、23,428 款离线 Switch 繁简中文索引匹配、`/proxy/steam_grid/{appid}` 越界与加载校验、失效 URL 按需补图与磁盘缓存、已安装游戏批量补图落盘）、22 项前端回归、TypeScript 类型检查、单入口生产构建与公开仓库凭据检查全部通过。Steam Deck OLED（SteamOS 3.9.5 / Decky v3.3.1）实机验证：全部 26 项已安装游戏与模拟器一键补图 **26/26（100%，0 失败）**（含 `塞尔达传说 智慧的再现` 989 KB、`GT赛车` 412 KB、`仁王3` 10 KB 同步写入 Steam `config/grid/`）；实时跨平台 `/proxy/cover` 抢救测试（Switch `十三机兵防卫圈`、PC `饿狼传说` / `电玩人生`、PS1 `最终幻想战略版`、FC `敲冰块`、GBA 旧链改写、Switch 自制 `fortheusers.org`）全部返回 `HTTP 200` 图片，SSRF 与非法 `Host` 保持 `HTTP 400` 拦截。

- 0.5.0：97 项 Python 后端回归（含新增 `tests/test_v050_toolbox.py` 12 组测试覆盖存储顾问越界/孤立检测、模拟器多源探测与 ROM 扫描、本地存档快照创建/滚动清理/原子恢复与回滚、自更新器来源与重定向白名单/SHA-256 校验/原子交换、本地服务 Host 校验与严格 TLS）、22 项前端回归（含双语国际化、掌机管家辅助逻辑与 Steam 库标签熔断自愈测试）、TypeScript 类型检查、单入口生产构建与公开仓库凭据检查全部通过。Steam Deck OLED（SteamOS 3.9.5 / Decky v3.3.1）实机验证：`aria2c` 空载 CPU `0.0%`、恶意 `Host: evil.com` 拦截（HTTP 400）、SSRF 拦截（HTTP 400）、Libretro 404 HTML 拦截（HTTP 502）、真实 SteamOS 文件系统下 4 个 Toolbox 模块全部正常运行（识别 2TB NVMe 与 `GE-Proton11-17-x86_64`、探测 10 项已配置模拟器、21 项已安装游戏存档路径、正常访问 GitHub Releases API）。

- 0.4.7：85 项 Python 后端回归（含新增 `tests/test_backend_refactor.py` 覆盖封面代理 SSRF/404 拦截、百度 OAuth 持久化、云存档原子恢复与越界防护、限时卸载与 mtime 缓存）、18 项前端回归、TypeScript 类型检查、干净单入口构建与公开仓库凭据检查全部通过。Steam Deck OLED（SteamOS 3.9.5 / Decky v3.3.1）实机验证：`aria2c` 空载 CPU 降至 `0.0%`、`/proxy/cover` 拦截 `127.0.0.1:8080`（HTTP 400）与 Libretro 404 HTML（HTTP 502）、通过系统 CA 正常拉取 Steam302 封面（HTTP 200 `image/jpeg`）、后台 10 秒轮询消除。

- 0.4.6：Steam 原生按钮隔离交互回归全部通过（详见 tools/ui-review/result-0.4.6.json），修复前点击未产生请求、修复后一次点击产生一次请求。使用模拟下载 RPC 和直接调用的手柄确认回调，未验证实体手柄或完整游戏下载。真实账号强制校验和一条游戏分享的文件列表解析成功。

- 0.4.5：13 项前端测试、类型检查、生产构建和构建内单入口检查通过。本机通过 Decky `importPlugin` 重载后，插件版本为 0.4.5，页面组件为 HomePanel，卸载回调存在且只有一个插件实例；设置与游戏库 RPC 均成功（22 条游戏记录）。

- 0.4.4：65 项后端回归、13 项前端测试、类型检查与构建通过。新增默认配置、保存往返、自定义路径保留、旧路径迁移、损坏配置回退和真实 Plugin 游戏库接口测试。
- 0.4.4 本机 Decky 实际 RPC：`get_settings` 返回 success（15 个设置键），`library_dashboard` 返回 success（22 条游戏记录）。没有据此宣称完整页面交互验证。
- 本次受限沙箱内 Python 3.14 异步线程测试会挂起；同一套测试在宿主机离线运行正常通过。

- 0.4.2：59 项 Python 后端回归、13 项前端测试通过，类型检查与生产构建通过。
- 0.4.2：84 项 Steam 原生控件布局检查、3 项合成按键事件检查、15 项来源获取流程检查通过；后端及导航使用隔离模拟数据。
- 0.4.3 更名：13 项前端测试、类型检查、生产构建、插件标识与安装包根目录校验通过。
- 新增公开来源核对日期为 2026-11-17，具体来源与限制见 catalog-sources.md。

## 公开仓库准备验证

61 项 Python 回归（包括缺少可选服务凭据的测试）、13 项前端测试、类型检查、生产构建及已跟踪文件凭据检查通过。Rust 编译任务已加入 CI；本机没有 Rust 工具链，未在本机执行该任务。

## 性能记录

把实际旧目录的 8,565 条原始记录复制到临时目录，并令全部网络调用等待，真实后端首次发现查询约 341 ms、PC 约 39 ms、Switch 约 7 ms；后续 PC 约 13 ms、Switch 约 5 ms。

这些数字是本机隔离条件下的后端响应时间，不是完整页面渲染、封面加载或游戏下载速度，不能当作其他设备的保证。

## 未据此验证的内容

- 实体手柄物理按键手工逐项操作、实体外置 microSD 卡插拔切换，以及更换完好 `res_778`（《过山车之星》）完整 12 GB 安装包后的解压入库与长时游玩回读。
- 新增游戏的实际安装、启动及 Proton / 模拟器兼容性。
- 原有远端目录与所有历史下载链接的持续可用性。
- 其他 CPU 架构、其他 Linux 发行版或未来 Steam / Decky 版本。

文档截图使用演示数据，包括示例游玩时间和模拟器状态，不是这些功能已经在图中设备上完成真实游戏运行的证据。

## 干净源码检查

从 Git 暂存区导出不含本机二进制的副本，执行 npm ci、类型检查、前端测试、构建和后端测试。原有解压回归曾隐含依赖本机 7zz 文件，现已改为临时占位文件并模拟子进程；测试不再依赖未提交的程序。依赖审计的剩余构建依赖报告见 SECURITY.md。
