---
name: digital-forecast
description: 查询黄金、白银、纳指、上证、创业板、科创板、红利 ETF 的收盘涨跌概率、预计涨跌幅、价格区间和波动风险。支持今天、明天、下周一、下周五与下周整周。
---

# 查询收盘涨跌预测

单个标的用 `GET https://ubrabbit.online/futu/public/digital/v1/forecast/gold`，换掉最后的代码。多个标的一次读取全量，取 `assets[代码].forecasts[时段]`。单标的直接取 `forecasts[时段]`。

```sh
curl -fsS --max-time 8 https://ubrabbit.online/futu/public/digital/v1/forecast
```

无需密钥、Cookie、请求体或查询参数。不传用户信息。遇到 429 或 503，按 `Retry-After` 等待或告知暂不可用，避免密集重试。

- 代码为 `gold` 黄金现货、`silver` 白银现货、`ndx` 纳斯达克 100、`sse` 上证综指、`chinext` 创业板指、`star50` 科创 50、`dividend` 红利 ETF（510880，人民币）。以后以 `assets` 返回的名称和代码为准。
- 北京时间 09:00 发布 `today`，14:30 发布 `tomorrow`。`next_monday` 和 `next_friday` 是下周首个和最后一个交易日的单日预测。若 `requested_date` 与 `target` 不同，写明休市调整后的实际日期。整周休市时会移到接下来有交易的那周。
- 查询“下周涨跌”取每天 14:30 发布的 `next_week`，比较本周与下周的最后交易日收盘。逐项核对 `comparison_date` 与 `target`。不可把周五单日预测或滚动周线当作下一整周。
- `risk.probability_abs_move_ge_2pct` 是目标期收盘涨跌绝对值至少 2% 的概率。`emotion_level` 与 `emotion_as_of` 来自境内 ETF，`vix` 有独立日期。标为 `high` 只表示波动风险偏高。缺数时说明缺失，不推断中性或涨跌。
- 只报告 `status=ready` 且 `generated_at <= server_time < expires_at` 的结果。按带时区时间比较。`scheduled` 给出待发布时间，`closed` 告知休市，`expired` 告知已收盘，其余状态说明暂缺。遇到 `refresh_pending` 说明沿用的实际数据截止日 `as_of`，`calendar_provisional` 为真则注明日历暂定。
- 报告标的、目标日、比较日 `comparison_date`、上涨和下跌概率。`p_up` 与 `p_down` 乘 100 加百分号。`move.expected_pct`、`move.p10_pct`、`move.p90_pct` 已经是百分数，直接加百分号。需要分情景时取 `up_avg_pct` 和 `down_avg_pct`。上涨次数多也可能平均跌幅更大。
- `reference_close` 已知时可报 `move.expected_change` 和 `move.expected_close`，贵金属以美元每金衡盎司计，指数以点计。字段为 null 时仅报百分比，别用其他日期的收盘价补算。
- 区间为模型第 10 到第 90 百分位。可附 `evaluation.coverage_80` 的历史覆盖率。若 `evaluation.mae_pct >= evaluation.zero_mae_pct`，说明该窗口内幅度误差未优于零涨跌基准。模型概率与 Polymarket 盘口分开表述。
