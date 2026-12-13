---
name: WorkBuddy 行情抽屉
description: 仅适用于 skills/market-drawer 的 macOS 浮窗
colors:
  accent: "#ffb454"
  rise: "#ff777c"
  fall: "#42d5ac"
  panel: "#171c23"
  layer: "#222934"
  line: "#303843"
  ink: "#f4f6f9"
  text: "#c7cfd9"
  muted: "#a3afbe"
typography:
  title:
    fontFamily: '-apple-system, "Helvetica Neue", "PingFang SC", sans-serif'
    fontSize: "16px"
    fontWeight: 625
    lineHeight: 1.4
  subtitle:
    fontFamily: '-apple-system, "Helvetica Neue", "PingFang SC", sans-serif'
    fontSize: "14px"
    fontWeight: 600
    lineHeight: 1.4
  body:
    fontFamily: '-apple-system, "Helvetica Neue", "PingFang SC", sans-serif'
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.4
  period:
    fontFamily: '-apple-system, "Helvetica Neue", "PingFang SC", sans-serif'
    fontSize: "12px"
    fontWeight: 550
    lineHeight: 1.4
  label:
    fontFamily: '-apple-system, "Helvetica Neue", "PingFang SC", sans-serif'
    fontSize: "11px"
    fontWeight: 400
    lineHeight: 1.4
rounded:
  bar: "3px"
  row: "6px"
  icon: "7px"
  compact: "11px"
  drawer: "14px"
spacing:
  inset: "3px"
  gap: "8px"
  gutter: "16px"
components:
  icon-button:
    textColor: "{colors.muted}"
    rounded: "{rounded.icon}"
    size: "29px"
  ticker:
    height: "24px"
    padding: "0 3px 0 5px"
    rounded: "5px"
  period-button:
    textColor: "{colors.muted}"
    typography: "{typography.period}"
    rounded: "{rounded.row}"
    padding: "5px 4px"
  period-button-selected:
    textColor: "{colors.accent}"
    backgroundColor: "#303640"
  quote-row:
    typography: "{typography.body}"
    rounded: "{rounded.row}"
    height: "37px"
    padding: "0 8px"
  quote-row-selected:
    backgroundColor: "#2b3039"
  probability-bar:
    backgroundColor: "{colors.fall}"
    rounded: "{rounded.bar}"
    height: "5px"
---

# WorkBuddy 行情抽屉

## Overview

**Creative North Star: "桌面行情表"**

这份规范仅用于 macOS 的 `skills/market-drawer`。沿用 Futu 交易概览的石墨底色与红涨绿跌，方便用户在工作时快速扫读。

同一标的的实际涨跌与预测方向可能相反。每项数据独立着色，切换周期时保持列对齐。

**Key Characteristics:**

- 右下角固定，向左上展开。
- 等宽数字按列对齐。
- 选中标的与涨跌方向分色。

## Colors

琥珀色标出当前周期、选中行名称与键盘焦点，也提示行情延时或更新异常。石墨底上用亮白显示名称，浅灰显示报价，蓝灰显示表头和时间。

**The Direction Rule.** 红色表示涨，绿色表示跌。涨跌幅保留正负号，概率写明涨跌方向，持平用中性色。

## Typography

窗口标题最大，详情标题次之。行情行加粗实际涨跌和方向概率，预计幅度保持常规字重。周期按钮比表头更醒目。

**The Alignment Rule.** 名称左对齐，数据右对齐。使用系统字体的等宽数字（tabular-nums），刷新时保持各列右缘稳定。

## Layout

浮窗距可用桌面右侧和底部各 12 点。常显尺寸为 222 × 56 点，展开宽度上限为 426 点。高度不足时仅中间区域滚动，保留周期栏和底部时间。宽度不超过 399 px 时调整列宽比例，收紧标题边距和指数间距。

## Elevation & Depth

外阴影由 macOS 绘制。内部用稍浅的底色连接详情和时间栏，用细线分隔指数与行情，行情行之间不另画分隔线。

## Shapes

外框圆角随窗口展开而增大。行与周期按钮采用相同的小圆角，概率条两端圆润，中间分界保持垂直。

## Components

- **摘要行**　黄金、纳指各占一行。点击某行，展开对应标的的日线预测。
- **操作按钮**　悬停时加亮图标和底色，键盘焦点显示内描边。系统开启减弱动态效果时停用动画与过渡。
- **周期与行情行**　选中态保留底色。整期暂无预测时，末两列改为昨收和报价时间。仅个别标的缺预测时，合并该行末两列说明状态。
- **概率条**　左侧显示上涨概率，右侧显示下跌概率。未发布时用发布时间说明替换概率条。

## Do's and Don'ts

- **Do** 分别标注行情时间与预测生成时间。
- **Don't** 用整行红绿底色概括方向，或把缺失值显示为零。
