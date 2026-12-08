# 界面截图

日期：2026-12-08。版本：DeckHarbor 0.5.0。

这些图片使用项目实际 React 页面、Steam 原生控件及其样式在 Steam `SharedJSContext` 中生成 DOM，再在隔离 Chrome 中按精确视口重绘为 PNG。后端、登录、导航、存储统计、存档快照与模拟器状态均使用公开/合成演示数据，游戏元数据来自随包公开来源。它们不是 Steam 游戏模式实拍，不是运行兼容性证明，也不包含真实用户账号和私人游戏库。

常规页面为 1280×800，掌机管家与来源长页按内容高度展开（1280×900～1500），Decky 侧栏为 360×800。游戏封面由上游公开源提供；加载失败时保留组件自身占位状态。图标适配与预览细节见 `tools/ui-review/README.md`。

## 掌机管家 · 空间与兼容层

![掌机管家 · 空间与兼容层](toolbox-storage.png)

## 掌机管家 · 模拟器与 ROM 雷达

![掌机管家 · 模拟器与 ROM 雷达](toolbox-radar.png)

## 掌机管家 · 本地存档时光机

![掌机管家 · 本地存档时光机](toolbox-saves.png)

## 掌机管家 · 版本更新

![掌机管家 · 版本更新](toolbox-updates.png)

## 发现

![发现](discover.png)

## 我的游戏

![我的游戏](library.png)

游玩时间、安装与快照状态为演示数据。

## PC 游戏

![PC 游戏](pc.png)

## 模拟器中心

![模拟器中心](emulators.png)

模拟器安装、配置和备份状态为演示数据。

## Switch 自制游戏

![Switch](switch.png)

显示公开自制游戏目录，不表示已验证模拟器兼容性。

## 游戏来源

![来源](sources.png)

## 游戏详情与获取方式

![详情](details.png)

## 设置（语言 · 库标签融合熔断 · SteamGridDB）

![设置](settings.png)

## Decky 侧栏与关于

| 侧栏 | 关于 |
| --- | --- |
| ![侧栏](qam.png) | ![关于](about.png) |

## 复现

载入 `tools/ui-review/build-preview.cjs --docs` 生成的隔离预览，然后用 `export-docs.mjs` 导出 HTML，在独立浏览器配置中按对应尺寸通过 CDP 精确视口截图。不要提交导出的整个 Steam 样式 HTML、个人浏览器配置或真实后端数据。
