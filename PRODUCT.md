# Digital 预测与桌面行情

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

`skills/market-drawer` 使用 macOS 自带的 JavaScript for Automation、AppKit 与 WebKit。WorkBuddy 提供本机操作入口，应用也可独立运行。

## Users

在 Mac 上工作时，希望快速对照大盘行情与 Digital 涨跌预测的用户。

## Capabilities and Constraints

- 常显窗口放在可用桌面右下角，只保留黄金和纳斯达克 100。展开后查看其他标的与各期预测。可以完全隐藏并恢复。
- 除公开行情和预测 API 查询外均在本机运行。无需登录、后台服务或云端工作台。
- 将实际涨跌、模型给出的方向概率和预估幅度分别标明。数据日期按标的所在市场解释，界面时刻使用北京时间。
- 只读展示，保持交易策略和服务端接口独立。公开接口与预测口径见 [SERVICE.md](SERVICE.md)。
