# DeckHarbor 104 项审查整改追踪台账（0.5.4 -> 1.0.0）

> 对照基准：`deckharbor-audit/DeckHarbor-0.5.4-玩家体验与功能审查.md`（S01–S21、D01–D18、L01–L15、T01–T12、U01–U17、V01–V17、R01–R04，共计 **104 项**）。
> 状态口径说明：
> - **已通过（自动化 + OLED 实机）**：对应代码改动已在当前代码库合入，通过本地 `tests/`（240 项 Python + 40 项前端）以及 `steamdeck`（SteamOS OLED / Decky v4.0.0）实机接口、进程或 Gaming Mode 渲染核验。
> - **已通过（自动化 + 隔离模拟；待跨物理机/实卡/人工长时复测）**：逻辑与异常分支均已通过自动化回归测试（含多设备/破坏包/休眠时钟模拟或局部实机验证），尚缺特定外设或跨真实双设备环境现场执行（详见文末缺口汇总）。

> 1.0.4 补充说明　以下为 1.0.0 的历史台账。涉及存档、补包、账号切换、空间和安装弹窗的旧结论以 [1.0.4 验证记录](VALIDATION.md) 为准。测试脚本使用隔离数据，未覆盖全部物理输入和设备组合。

## 1. S · 存档、云同步与恢复（21 项：S01–S21）

| ID | 级别 | 审查问题 | 落地实现模块 | 自动化与实机证据 | 状态 |
| --- | --- | --- | --- | --- | --- |
| `S01` | P0 | 恢复一款 GBA 游戏会回滚另一款 | `py_modules/save_snapshots.py`, `py_modules/cloud_save.py` | `test_s01_gba_shared_save_dir_does_not_rollback_sibling_game`（`test_a2_a3_save_safety.py`）；0.9.0 OLED 实机 43 游戏作用域校验 | 已通过（自动化 + OLED 实机） |
| `S02` | P0 | 多个存档根目录的同名文件会丢项 | `py_modules/cloud_save.py` (`@root_key/rel`) | `test_s02_s03_pc_cloud_save_preserves_four_same_sav_and_appdata_local`, `test_s02_and_s17_multi_root_slot_dat_and_running_guard` | 已通过（自动化 + 隔离模拟） |
| `S03` | P0 | PC 云恢复可能写到游戏读不到的位置 | `py_modules/cloud_save.py` (`resolve_pc_save_paths`) | `test_s02_s03_pc_cloud_save_preserves_four_same_sav_and_appdata_local`；0.6.0 OLED 真端到端游戏回读 | 已通过（自动化 + OLED 实机） |
| `S04` | P0 | 冲突待确认时退出游戏仍可发布本地存档 | `py_modules/cloud_save.py`, `main.py` | `test_s04_pending_conflict_blocks_upload_and_keeps_backup_on_resolve`, `test_e6_e7_dual_device_conflict_flow_and_backup_restore` | 已通过（自动化 + 双设备隔离模拟；待跨物理机复测） |
| `S05` | P1 | 冲突发生后玩家找不到选择入口 | `src/CloudSyncWorkspace.tsx`, `src/SettingsPage.tsx`, `src/ToolboxPage.tsx` | `frontend.test.cjs` 0.9.0 E1-E7；1.0.0 OLED `check-layout.js` 渲染设置云存档与时光机 | 已通过（自动化 + OLED UI） |
| `S06` | P1 | 即使补上弹窗，PC 选择云端也可能空操作 | `py_modules/cloud_save.py`, `main.py` | `test_e6_e7_dual_device_conflict_flow_and_backup_restore` | 已通过（自动化 + 双设备隔离模拟；待跨物理机复测） |
| `S07` | P1 | 已登记 ROM 的自动同步匹配条件失效 | `py_modules/cloud_save.py` (`resolve_game_save_scope`), `py_modules/save_snapshots.py` | `test_e3_e4_scope_filtering_errors_staging_and_same_hash`; OLED 43 项作用域过滤实测 | 已通过（自动化 + OLED 实机） |
| `S08` | P1 | 自动同步开关可能显示相反状态 | `src/syncQueue.ts`, `src/SettingsPage.tsx`, `main.py` | `frontend.test.cjs` (`SyncTaskQueue` 回滚测试); OLED `get_settings` 3 开关实测 | 已通过（自动化 + OLED 实机） |
| `S09` | P1 | 关闭启动和退出同步后，安装完成仍会触发云恢复 | `main.py` (`_post_install_cloud_restore`), `src/SettingsPage.tsx` | `test_e5_install_restore_toggle_and_external_launch_deferral` | 已通过（自动化 + 隔离模拟） |
| `S10` | P1 | 游戏可能先于云存档读取本地进度 | `src/steamLaunch.ts`, `src/PrelaunchSyncModal.tsx`, `py_modules/gamewatch.py` | `frontend.test.cjs` (`runPrelaunchSyncGate`), `test_e5_install_restore_toggle_and_external_launch_deferral` | 已通过（自动化 + 隔离模拟） |
| `S11` | P1 | 网络故障会被解释成首次游玩 | `py_modules/cloud_save.py`, `main.py` | `test_e3_e4_scope_filtering_errors_staging_and_same_hash` (`offline`/`timeout`/`corrupt_manifest`) | 已通过（自动化 + 隔离模拟） |
| `S12` | P1 | 云传输全失败仍返回成功 | `py_modules/cloud_save.py`, `main.py` | `test_e3_e4_scope_filtering_errors_staging_and_same_hash`（暂存整批提交/全失败回退） | 已通过（自动化 + 隔离模拟） |
| `S13` | P1 | 离线待上传标记会静默丢失 | `py_modules/cloud_save.py` (`pending_upload`) | `test_e3_e4_scope_filtering_errors_staging_and_same_hash`（跨重启保留与重连比对） | 已通过（自动化 + 隔离模拟） |
| `S14` | P1 | 本地和云端相同也会报冲突 | `py_modules/cloud_save.py` (`classify_save_candidate` MD5 对比) | `test_e3_e4_scope_filtering_errors_staging_and_same_hash` | 已通过（自动化 + 隔离模拟） |
| `S15` | P1 | 自动上传可能包含大量与进度无关的文件 | `py_modules/cloud_save.py` (过滤 `.iso`/`.app`/logs/DXVK/`>64 MiB`) | `test_e3_e4_scope_filtering_errors_staging_and_same_hash`; OLED 43 款真实存档过滤实测 | 已通过（自动化 + OLED 实机） |
| `S16` | P1 | 手动云恢复一次作用于整个库 | `py_modules/cloud_save.py`, `main.py`, `src/CloudSyncWorkspace.tsx` | `test_v090_e1_e7.py`; OLED `cloud_save_download({})` 拦截未确认批量操作 | 已通过（自动化 + OLED 实机） |
| `S17` | P1 | 运行中也能创建或恢复快照 | `py_modules/gamewatch.py` (`ensure_game_not_running`), `main.py` | `test_s02_and_s17_multi_root_slot_dat_and_running_guard` | 已通过（自动化 + 隔离模拟） |
| `S18` | P1 | 移除记录或迁移后旧快照难以找回 | `py_modules/save_snapshots.py` (`snapshot_index.json`, export/rebind) | `test_m5_s18_s19_s20_s21_findable_snapshots_pools_export_rebind_and_dashboard_status` | 已通过（自动化 + OLED 实机） |
| `S19` | P2 | 自动备份会挤掉手动存档点 | `py_modules/save_snapshots.py` (`manual`/`auto` 分池 + `pinned`) | `test_v080_m1_m5.py`; OLED `PS2CH036` 实机快照置顶实测 | 已通过（自动化 + OLED 实机） |
| `S20` | P2 | 恢复确认缺少玩家能辨认的进度信息 | `py_modules/save_snapshots.py`, `src/ToolboxPage.tsx` | `test_v080_m1_m5.py`; OLED `PS2CH036` 预览含时间/文件数与影响列表 | 已通过（自动化 + OLED 实机） |
| `S21` | P2 | “已快照”徽标无法反映当前备份 | `py_modules/save_snapshots.py`, `main.py`, `src/LibraryDashboard.tsx` | `test_m5_s18_s19_s20_s21...`; OLED `library_dashboard` 实时回读 | 已通过（自动化 + OLED 实机） |

## 2. D · 下载、解压和重试（18 项：D01–D18）

| ID | 级别 | 审查问题 | 落地实现模块 | 自动化与实机证据 | 状态 |
| --- | --- | --- | --- | --- | --- |
| `D01` | P0 | 任务 A 的自动删包会删掉任务 B 正在使用的同名文件 | `py_modules/download_queue.py` (`task_isolated_dir`, `authorize_archive_deletion`) | `test_authorize_archive_deletion_...`, `test_task_isolated_dir_...`; 0.6.0 OLED 实测隔离目录 | 已通过（自动化 + OLED 实机） |
| `D02` | P1 | 断点续传仅凭文件名和大小认领旧分片 | `py_modules/download_queue.py` (`.partmeta.json` 旁路校验) | `test_pc_download_recovery.py`; 0.6.0 OLED real `aria2c` + `.partmeta.json` | 已通过（自动化 + OLED 实机） |
| `D03` | P1 | 解压报错量大时可能一直卡住 | `main.py` (`_run_7zz_command` 并发有界管道读取 + 看门狗) | `test_pc_download_recovery.py`; 0.6.0 OLED real `7zz` 大量错误实测 | 已通过（自动化 + OLED 实机） |
| `D04` | P1 | 单个文件校验异常被当作密码问题反复试 | `py_modules/install_pipeline.py`, `main.py` (`corrupt_data` + `first_failed_file`) | `test_pc_download_recovery.py`; 0.6.0 OLED real `7zz` CRC 坏包定位 | 已通过（自动化 + OLED 实机） |
| `D05` | P1 | 每次失败重试都可能继续占用空间 | `main.py` (固定 `.staging/<task_id>` + 重试先清理) | `test_pc_download_recovery.py` | 已通过（自动化 + 隔离模拟） |
| `D06` | P1 | 重试安装原样重跑，无法从坏文件恢复 | `main.py` (`download_verify_archives`, `download_replace_package`), `src/library/DownloadStack.tsx` | `test_pc_download_recovery.py`; OLED `check-layout.js` | 已通过（自动化 + OLED UI） |
| `D07` | P1 | 解压和入库卡住时没有退出路径 | `main.py` (`download_extract_cancel`, `download_cleanup_staging`), `src/library/DownloadStack.tsx` | `test_pc_download_recovery.py` | 已通过（自动化 + 隔离模拟） |
| `D08` | P1 | 下载完成字节数可被虚增 | `py_modules/download_queue.py` (`verify_completed_file_sizes`) | `test_pc_download_recovery.py`; 0.6.0 OLED 1 字节偏差拦截实测 | 已通过（自动化 + OLED 实机） |
| `D09` | P1 | 安装页把未知安装体积显示成下载体积 | `py_modules/storage_advisor.py`, `src/installPreflight.ts`, `src/library/InstallOverlay.tsx` | `frontend.test.cjs`, OLED `download_preflight` (`install_known=false`) & `check-input.js` | 已通过（自动化 + OLED 实机） |
| `D10` | P1 | “取消”可能只是关闭弹窗 | `main.py` (`request_id` 去重/迟到取消拦截), `src/library/InstallOverlay.tsx` | `frontend.test.cjs`, 0.6.0 OLED 真端到端去重, `check-input.js` | 已通过（自动化 + OLED 实机） |
| `D11` | P1 | 前端连续取状态失败会把后台任务判为失败 | `src/downloadPoller.ts`, `src/downloadState.ts`, `main.py` (`_download_pump_loop`) | `frontend.test.cjs` (incl. 1.0.0 休眠断连测试), `test_pc_download_recovery.py` | 已通过（自动化 + 隔离模拟） |
| `D12` | P1 | 下载引擎失联时另一条路径可永远显示下载中 | `main.py` (`_get_engine_health`), `src/downloadState.ts`, `src/library/DownloadStack.tsx` | `test_pc_download_recovery.py`, `frontend.test.cjs` | 已通过（自动化 + 隔离模拟） |
| `D13` | P1 | 纯下载失败的任务卡缺少原地重试 | `main.py` (`download_retry`, `download_switch_source`), `src/library/DownloadStack.tsx` | `frontend.test.cjs`, 0.6.0 OLED 首页任务恢复按钮实测 | 已通过（自动化 + OLED 实机） |
| `D14` | P2 | “清除”会移除任务线索，磁盘残留继续占空间 | `py_modules/download_queue.py` (`collect_task_exclusive_cleanup_plan`), `src/library/DownloadStack.tsx` | `test_m3_d14_d15_l13_...` | 已通过（自动化 + 隔离模拟） |
| `D15` | P2 | 自动删包失败时没有反馈 | `main.py` (`delete_archive` 返回释放/跳过明细), `src/downloadPoller.ts` | `test_m3_d14_d15_l13_...` | 已通过（自动化 + 隔离模拟） |
| `D16` | P2 | 多包解压进度可倒退 | `py_modules/install_pipeline.py`, `main.py` | `test_pc_download_recovery.py` (加权单调进度) | 已通过（自动化 + 隔离模拟） |
| `D17` | P2 | 重进队列可能保留已消失的任务 | `py_modules/download_queue.py` (`DownloadTaskStore` schema v2), `src/downloadStore.ts` | `test_v080_m1_m5.py`, `test_v100_f1_f3.py`, `frontend.test.cjs` | 已通过（自动化 + 隔离模拟） |
| `D18` | P2 | 已完成记录不断累积，前端只短暂显示结果 | `src/downloadStore.ts`, `src/library/DownloadStack.tsx` (最近已安装上限 8 条/可移除) | `frontend.test.cjs` (0.7.0 C1); OLED `check-layout.js` | 已通过（自动化 + OLED UI） |

## 3. L · Steam 入库、启动和游戏库（15 项：L01–L15）

| ID | 级别 | 审查问题 | 落地实现模块 | 自动化与实机证据 | 状态 |
| --- | --- | --- | --- | --- | --- |
| `L01` | P0 | 同一 EXE 的不同启动配置会被合并删除 | `py_modules/installed_games.py` (`resolve_shortcut_duplicates`) | `test_resolve_shortcut_duplicates_preserves_variants_and_user_shortcuts` | 已通过（自动化 + 隔离模拟） |
| `L02` | P1 | 成功入库后重读队列能变回失败 | `py_modules/installed_games.py` (`reconcile_shortcut_import`), `main.py` | `test_pc_integration.py`; 0.6.0 OLED 重载实测 | 已通过（自动化 + OLED 实机） |
| `L03` | P1 | 多账户选择可能落到另一个 Steam 用户 | `py_modules/steam_shortcuts.py` (`find_active_steam_user_dir(strict=True)`), `py_modules/installed_games.py` | `test_find_active_steam_user_dir_case_insensitive_and_ambiguity` | 已通过（自动化 + 隔离模拟） |
| `L04` | P1 | 自动修复缺失 AppID 的匹配过宽 | `py_modules/installed_games.py` (`_repair_missing_appids`) | `test_repair_missing_appids_respects_ambiguity_and_candidates` | 已通过（自动化 + 隔离模拟） |
| `L05` | P1 | Steam 尚在刷新时可能删除已创建的入口 | `src/downloadPoller.ts` (`awaiting_steam_sync` 保留快捷方式), `main.py` | `frontend.test.cjs`, `test_v100_f1_f3.py` | 已通过（自动化 + 隔离模拟） |
| `L06` | P1 | 创建快捷方式后配置失败可能留下半成品 | `py_modules/installed_games.py` (`verify_shortcut_launch_config`), `main.py` | `test_pc_integration.py`; 0.6.0 OLED Proton 回读核验 | 已通过（自动化 + OLED 实机） |
| `L07` | P1 | 关键启动设置失败仍可报告已导入 | `src/downloadPoller.ts` (`compat_applied`), `main.py` (`verified_playable` vs `config_failed`) | `frontend.test.cjs`, `test_pc_integration.py`; 0.6.0 OLED 实测 | 已通过（自动化 + OLED 实机） |
| `L08` | P1 | 关闭 LSFG 后某些 PC 导入仍会改启动项 | `py_modules/installed_games.py` (`normalize_lsfg_launch_options`), `main.py` | `test_pc_integration.py` | 已通过（自动化 + 隔离模拟） |
| `L09` | P1 | 启动程序丢失的游戏仍可显示可用 | `py_modules/installed_games.py` (`evaluate_game_availability`), `main.py` | `test_m1_l09_l10_l14_...`; OLED 43 款真实游戏实测 (`unavailable=0`) | 已通过（自动化 + OLED 实机） |
| `L10` | P1 | 拔卡后 Steam 已安装标签仍可能包含离线游戏 | `py_modules/installed_games.py` (`installed_shortcut_appids` 卷签名隔离), `src/libraryTabs.ts` | `test_m1_l09_l10_l14_...`; 0.8.0 OLED `installed_shortcut_appids=43`（待物理拔卡实测） | 已通过（自动化 + OLED 实机；待物理拔卡实测） |
| `L11` | P2 | 后端返回业务错误时标签可整批消失 | `src/libraryTabs.ts` (保留上次有效集合), `main.py` | `frontend.test.cjs` | 已通过（自动化 + 隔离模拟） |
| `L12` | P2 | 封面服务影响安装等待和库刷新 | `src/downloadPoller.ts` (`_applyArtworkInBackground`), `main.py` | 0.6.0 OLED 真端到端（入库 0 阻塞，24s 后 CDN 异步补全 4 张封面） | 已通过（自动化 + OLED 实机） |
| `L13` | P2 | 游戏体积字段使用下载大小 | `py_modules/installed_games.py`, `src/LibraryDashboard.tsx` (拆分安装包与磁盘占用) | `test_m3_d14_d15_l13_...`; OLED `/newfreedeck/my-library` 实测可见分项大小 | 已通过（自动化 + OLED 实机） |
| `L14` | P2 | 运行状态、筛选和空库提示容易误导 | `py_modules/gamewatch.py` (`game_running_changed`), `src/LibraryDashboard.tsx` | `test_m1_l09_l10_l14_...`; OLED `check-layout.js` | 已通过（自动化 + OLED 实机） |
| `L15` | P2 | 按移除记录也会移除 Steam 入口 | `py_modules/installed_games.py` (`plan_game_removal` 三模式), `src/LibraryDashboard.tsx` | `test_plan_game_removal_modes_and_safety_blocks` | 已通过（自动化 + 隔离模拟） |

## 4. T · 空间管理、外接存储与模拟器（12 项：T01–T12）

| ID | 级别 | 审查问题 | 落地实现模块 | 自动化与实机证据 | 状态 |
| --- | --- | --- | --- | --- | --- |
| `T01` | P0 | 确认一个目录，实际删除多个盘的同名兼容数据 | `py_modules/storage_advisor.py` (`preview_token` + `canonical_path` + `volume_id` + 暂存区) | `test_t01_preview_token_quarantine_export_restore_and_multidisk_safety` | 已通过（自动化 + 隔离模拟） |
| `T02` | P0 | “无存档”可漏掉实际进度 | `py_modules/storage_advisor.py` (`classify_prefix_saves` 识别 `unidentified_saves`) | `test_t02_classify_prefix_saves_distinguishes_known_unidentified_and_temp` | 已通过（自动化 + 隔离模拟） |
| `T03` | P1 | 孤立数据判断缺少对其他库和临时离线设备的确认 | `py_modules/storage_advisor.py` (`_parse_libraryfolders_vdf`, `offline_libraries`) | `test_t03_libraryfolders_vdf_protects_offline_libraries`; 0.6.0/0.8.0 OLED 实测 | 已通过（自动化 + OLED 实机） |
| `T04` | P1 | 没有内存卡也能把“内存卡”目录设到内置盘 | `src/installPreflight.ts`, `src/SettingsPage.tsx`, `src/library/InstallOverlay.tsx` | `frontend.test.cjs`, OLED `/newfreedeck/settings` 与 `check-input.js` | 已通过（自动化 + OLED 实机） |
| `T05` | P1 | 已拔卡时可能在原挂载目录创建新文件夹 | `py_modules/storage_advisor.py` (`validate_storage_mount_path`), `main.py` | `test_t05_validate_storage_mount_path_refuses_unmounted_media_stub`; 0.6.0 OLED 实测 | 已通过（自动化 + OLED 实机） |
| `T06` | P2 | 打开设置就递归扫描外接盘 | `src/SettingsPage.tsx` (仅非递归 `list_media_mounts`) | `frontend.test.cjs` 断言禁止调用深扫描; OLED `/newfreedeck/settings` | 已通过（自动化 + OLED 实机） |
| `T07` | P2 | 空间页混用不同磁盘的统计 | `py_modules/storage_advisor.py` (分卷汇总与 15s 缓存/限流), `src/ToolboxPage.tsx` | `test_m4_t06_t07_...`; 0.8.0 OLED 实测分卷与缓存开关 | 已通过（自动化 + OLED 实机） |
| `T08` | P2 | 模拟器“已就绪”只代表找到程序 | `py_modules/emulator_manager.py`, `src/EmuManagerPage.tsx` (5 阶段状态机) | `test_e1_e2_readiness_impact_repair_and_backups`; OLED 10 平台阶段实测 | 已通过（自动化 + OLED 实机） |
| `T09` | P2 | 批量 ROM 导入失败无法定位 | `src/romImport.ts`, `src/ToolboxPage.tsx` (`importRetryFailed`) | `frontend.test.cjs` (0.9.0 E1) | 已通过（自动化 + 隔离模拟） |
| `T10` | P2 | 批量导入中仍可改全选，看起来能改变当前队列 | `src/romImport.ts` (`freezeBatchImportItems`), `src/ToolboxPage.tsx` | `frontend.test.cjs` (0.9.0 E1) | 已通过（自动化 + 隔离模拟） |
| `T11` | P2 | 更换模拟器后关联 ROM 缺少批量修复 | `py_modules/emulator_manager.py` (`preview_impact`, `repair_affected_shortcuts`), `src/EmuManagerPage.tsx` | `test_e1_e2_readiness_...`; 0.9.0 OLED `ps2` 3 款影响预览实测 | 已通过（自动化 + OLED 实机） |
| `T12` | P2 | 移除模拟器与更新插件会留下难管理的备份 | `py_modules/emulator_manager.py`, `py_modules/self_updater.py`, `src/ToolboxPage.tsx` | `test_e1_e2_...`, `test_v100_f1_f3.py`; OLED「版本更新」渲染核验 | 已通过（自动化 + OLED 实机） |

## 5. U · 发现、收藏、手柄与触屏（17 项：U01–U17）

| ID | 级别 | 审查问题 | 落地实现模块 | 自动化与实机证据 | 状态 |
| --- | --- | --- | --- | --- | --- |
| `U01` | P1 | 同一分享中的多款游戏会串收藏 | `py_modules/play_later.py` (`source_id/game_id/version/file_name/down_url` 组合键) | `frontend.test.cjs`, 0.7.0 OLED `play_later` 同链隔离实测 | 已通过（自动化 + OLED 实机） |
| `U02` | P1 | 安装页上下方向键判断写错 | `src/library/InstallOverlay.tsx` (`GamepadButton` / `DIR_*`) | `frontend.test.cjs` (0.7.0 C2); `result-1.0.0.json` | 已通过（自动化 + OLED UI；物理手感度待 UAT） |
| `U03` | P1 | 任务卡只有手柄动作，缺少明确触屏按钮 | `src/library/DownloadStack.tsx`, `src/library/DownloadBar.tsx` | `frontend.test.cjs`, OLED `check-layout.js` (最小触控面积核验 0 违规) | 已通过（自动化 + OLED UI；触屏实按待 UAT） |
| `U04` | P1 | 快速连续打开详情时旧请求可能关闭新弹窗 | `src/library/focus.ts` (`shouldAcceptModalCallback`), `src/library/InstallOverlay.tsx` | `frontend.test.cjs` | 已通过（自动化 + 隔离模拟） |
| `U05` | P2 | 换标签丢掉搜索、筛选和滚动位置 | `src/libraryState.ts`, `src/LibraryPage.tsx` | `frontend.test.cjs`; OLED `/newfreedeck/library` 实测 | 已通过（自动化 + OLED UI） |
| `U06` | P2 | 相同网格在不同页横向导航行为不同 | `src/library/focus.ts` (`resolveGridNavigation`), `src/LibraryPage.tsx` | `frontend.test.cjs` | 已通过（自动化 + 隔离模拟；实机手柄待 UAT） |
| `U07` | P2 | 搜索首行按上直接跳过筛选器 | `src/library/focus.ts`, `src/LibraryPage.tsx` | `frontend.test.cjs` | 已通过（自动化 + 隔离模拟） |
| `U08` | P2 | 加载更多后按上回不到原列 | `src/library/focus.ts`, `src/LibraryPage.tsx` | `frontend.test.cjs` | 已通过（自动化 + 隔离模拟） |
| `U09` | P2 | 云安装详情没有与外部详情一致的弹窗焦点约束 | `src/library/InstallOverlay.tsx`, `src/library/ExternalGameDetails.tsx` | result-1.0.4.json · 安装弹窗正反向 Tab 真实焦点移动、关闭事件 | 通过合成事件，待实体手柄与退出焦点复核 |
| `U10` | P2 | 稍后再玩丢失部分版本和来源信息 | `py_modules/play_later.py` | 0.7.0 OLED `play_later` 合并保护字段实测 | 已通过（自动化 + OLED 实机） |
| `U11` | P2 | 读取稍后再玩失败会显示空收藏 | `src/LibraryPage.tsx` (`PlayLaterTab` 错误重试提示) | `frontend.test.cjs`, OLED `check-layout.js` | 已通过（自动化 + OLED UI） |
| `U12` | P2 | 搜索错误与没有结果可以同时出现 | `src/LibraryPage.tsx` | `frontend.test.cjs` | 已通过（自动化 + 隔离模拟） |
| `U13` | P2 | 首页和 PC 在后台更新后可能继续显示旧内容 | `src/catalogUpdates.ts`, `py_modules/catalog_features.py`, `src/LibraryPage.tsx` | OLED `/newfreedeck/library` 实际渲染非侵入「查看新增内容」banner | 已通过（自动化 + OLED 实机） |
| `U14` | P2 | 扫码登录出错会停在等待状态 | `src/QrLoginPage.tsx` (`QR_MAX_CONSECUTIVE_ERRORS=4` 串行轮询与清理) | `frontend.test.cjs`, OLED `check-layout.js` | 已通过（自动化 + OLED UI） |
| `U15` | P2 | 安装按钮缺少当前游戏已有状态 | `src/downloadState.ts` (`resolveGameTaskAction`), `src/library/InstallOverlay.tsx` | `frontend.test.cjs` (0.7.0 C1) | 已通过（自动化 + 隔离模拟） |
| `U16` | P2 | “更多”三个选项有两个永久禁用 | `src/library/InstallOverlay.tsx`, `src/library/ExternalGameDetails.tsx` | `result-1.0.0.json` (`playLaterTriggered: true`) | 已通过（自动化 + OLED UI） |
| `U17` | P2 | 大库上连续加载会不断增加卡片和焦点节点 | `src/LibraryPage.tsx` (90 卡窗口化焦点渲染) | `frontend.test.cjs`, `test_v100_f1_f3.py`, OLED 20 次分页 `14.18 ms` 均值 | 已通过（自动化 + OLED 实机） |

## 6. V · 视觉层级、信息表达与可读性（17 项：V01–V17）

| ID | 级别 | 审查问题 | 落地实现模块 | 自动化与实机证据 | 状态 |
| --- | --- | --- | --- | --- | --- |
| `V01` | P2 | 侧栏把游戏和管家放在同等主操作位置 | `src/HomePanel.tsx`, `src/QuickAccessEntry.tsx` | `result-1.0.0.json` QAM `300×800` & `360×800` 0 溢出 | 已通过（OLED UI 实测） |
| `V02` | P2 | 任务折叠后只按数组顺序露出一项 | `src/downloadState.ts`, `src/library/DownloadStack.tsx` | `frontend.test.cjs` (异常/待核对置顶汇总) | 已通过（自动化 + 隔离模拟） |
| `V03` | P2 | 解压阶段封面进度环消失 | `src/downloadState.ts` (`deriveTaskProgress`), `src/library/DownloadBar.tsx` | `frontend.test.cjs` | 已通过（自动化 + 隔离模拟） |
| `V04` | P2 | 从安装页回到目录后看不到任务去向 | `src/library/InstallOverlay.tsx`, `src/LibraryPage.tsx` | `frontend.test.cjs`, `check-input.js` (`disabledDuringDownload`, `downloadStarted`) | 已通过（自动化 + OLED UI） |
| `V05` | P2 | 外部来源把价格写成了容量 | `src/library/ExternalGameDetails.tsx`, `src/GameCard.tsx` | OLED `/newfreedeck/library` 实测渲染「占用 / 规格 Steam · 免费」与未知体积省略 | 已通过（自动化 + OLED 实机） |
| `V06` | P2 | 横幅和方形图标被强裁成竖封面 | `src/GameCard.tsx`, `src/styles.ts` | OLED `check-layout.js` 196 项构图/防裁切检查通过 | 已通过（自动化 + OLED UI） |
| `V07` | P2 | 详情中最重要的版本和可玩性信息偏小 | `src/library/InstallOverlay.tsx` (`OVERLAY_CSS` 14-15px) | result-1.0.4.json · 三尺寸双语安装详情 DOM 测量 | 布局通过，待人工可读性复核 |
| `V08` | P2 | 安装详情没有为长文本留滚动区域 | `src/library/InstallOverlay.tsx` (`.nf-install-scroll` + `.nf-install-footer`) | result-1.0.4.json · 长标题、失败详情及底栏控件的 DOM 测量 | 自动测量通过，待实体滚动与软键盘复核 |
| `V09` | P2 | 切换版本时封面和标题可能仍指向其他版本 | `src/library/InstallOverlay.tsx` | `frontend.test.cjs` | 已通过（自动化 + 隔离模拟） |
| `V10` | P2 | 游戏列表每行五到六个操作，按键位置不稳定 | `src/LibraryDashboard.tsx` (主动作 + `[更多]` 弹窗) | `frontend.test.cjs`, OLED `/newfreedeck/my-library` 实测 | 已通过（自动化 + OLED 实机） |
| `V11` | P2 | 云盘登录提示覆盖多种来源的真实状态 | `src/loginState.ts` (`resolveAuthRequirement`), `src/LibraryPage.tsx` | `frontend.test.cjs` | 已通过（自动化 + 隔离模拟） |
| `V12` | P2 | “搜索”和“资源池”共用控件却有不同空白行为 | `src/LibraryPage.tsx` (合并为「搜索与目录」) | 0.7.0 OLED `list_catalog` 7,284 款无关键词浏览 + `result-1.0.0.json` | 已通过（自动化 + OLED 实机） |
| `V13` | P2 | 存档页面在大库中定位成本高 | `src/ToolboxPage.tsx`, `src/CloudSyncWorkspace.tsx` (快照搜索与可折叠路径) | `frontend.test.cjs`, OLED `check-layout.js` 实测 | 已通过（自动化 + OLED UI） |
| `V14` | P2 | 选择英文后核心操作仍混杂中文 | `src/i18n.ts`, `src/LibraryDashboard.tsx`, `src/ToolboxPage.tsx`, `src/SettingsPage.tsx` | `frontend.test.cjs` 双语键对称断言; OLED `check-layout.js` 全 `en` 轮测 0 错误 | 已通过（自动化 + OLED UI） |
| `V15` | P3 | 详情动效未完整遵守减少动态效果设置 | `src/library/focus.ts`, `src/library/InstallOverlay.tsx`, `src/ui.tsx`, `src/styles.ts` | `result-1.0.0.json` (`reducedMotionActive: true`, `reducedTransition: "0s"`) | 已通过（自动化 + OLED UI） |
| `V16` | P3 | 外部获取页空白多且缺少安装后的下一步 | `src/library/ExternalGameDetails.tsx` | OLED `check-layout.js` (`external-steam`/`flathub`/`homebrew`) | 已通过（OLED UI 实测） |
| `V17` | P3 | 设置页重复标题挤占垂直空间 | `src/SettingsPage.tsx` | 0.7.0/1.0.0 OLED `/newfreedeck/settings` 实测 | 已通过（OLED UI 实测） |

## 7. R · 版本、验证与可维护性（4 项：R01–R04）

| ID | 级别 | 审查问题 | 落地实现模块 | 自动化与实机证据 | 状态 |
| --- | --- | --- | --- | --- | --- |
| `R01` | P1 | 实机包、前端和后端版本混用 | `py_modules/build_info.py`, `rollup.config.js`, `tools/package_plugin.py`, `main.py`, `src/SettingsPage.tsx` | `test_a1_build_manifest.py`, `test_v100_f1_f3.py`; OLED `get_build_info` 实测 `mixed_build=false` (`files_checked=59`) | 已通过（自动化 + OLED 实机） |
| `R02` | P1 | 《过山车之星》的回归验收停在排队 | `tests/test_pc_integration.py`, `py_modules/install_pipeline.py`, `py_modules/download_queue.py` | 本地全链路模拟入库事务（`res_778`），0.6.0 OLED 核验分享目录 `12,296,412,167 B`（完整重下新包与长时游玩待真机换完好大包） | 已通过模拟闭环（待完好 12 GB 实包重启回读） |
| `R03` | P2 | 模拟回调覆盖不了原生手柄与真实窗口行为 | `tools/ui-review/{preview-runtime.js,check-layout.js,check-input.js,result-1.0.0.json}` | `result-1.0.0.json` 196 项布局 0 问题 + 9 项输入/错误恢复/关闭弹窗全部 `true` + OLED 5 路由零溢出 | 已通过（OLED CEF 实测；物理按键手感待 5 人 UAT） |
| `R04` | P2 | 同一状态分散在多个实现中 | `py_modules/download_queue.py` (v2 单一状态), `src/downloadState.ts`, `src/syncQueue.ts`, `py_modules/installed_games.py` | `test_v080_m1_m5.py`, `test_v090_e1_e7.py`, `test_v100_f1_f3.py`, `frontend.test.cjs` | 已通过（自动化 + OLED 实机） |

## 8. 发布前已知剩余外部与硬件测试缺口（诚实披露）

下列项目依赖独立硬件或真实人类参与，**尚未在本轮单机/自动环境中物理完成，未伪造任何结果**：
1. **Steam Deck LCD 实机对照**：未在物理 LCD 机型上复测屏幕缩放与实机手柄响应。
2. **连续 2 小时以上真实高强度游玩**：已完成 60 次连续实机 RPC 压测与进程 RSS/日志稳定性检查，但未执行连续 2 小时实机游戏运行与前后内存对比。
3. **5 名未参与开发玩家的无辅助盲测（`F4`）**：已备妥 [docs/UAT-1.0.0.md](UAT-1.0.0.md) 任务卡与记录表，当前状态严格标为 `待执行`。
4. **真实双物理机（OLED + LCD）同一天翼账户互写与实体 microSD 卡热插拔**：双设备同步与断网恢复已通过隔离端到端自动化验证（`test_v090_e1_e7.py`），跨真机现场联调待第二台实机与物理 SD 卡就位后补完。
