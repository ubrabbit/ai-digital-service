# AI Digital Service

## 外部 Skill 接入

免登录 HTTPS GET。一次取回全部标的，单个标的也可只取四个时段或指定时段。不附带 API Key、Cookie、请求体和查询参数。[外部 Skill](skills/digital-forecast/SKILL.md) 可独立使用。

```sh
base=https://ubrabbit.online/futu/public/digital/v1
curl -fsS --max-time 8 "$base/forecast"
curl -fsS --max-time 8 "$base/forecast/gold"
curl -fsS --max-time 8 "$base/forecast/ndx/tomorrow"
curl -fsS --max-time 8 "$base/forecast/star50/next_friday"
```

全量响应的 `assets` 以代码为键。单个标的直接读 `forecasts`。例如筛选黄金的下周一预测，只读取能用的记录。

```sh
curl -fsS --max-time 8 "$base/forecast" | jq '
  .assets.gold.forecasts.next_monday | select(.status == "ready") |
  {target, comparison_date, p_up, p_down, move, evaluation}'
```

| 代码 | 预测标的 | 数据源 | 日历与收盘 |
| --- | --- | --- | --- |
| `gold` | 黄金现货 | 新浪 XAU | CMES 交易日，纽约 17:00 |
| `silver` | 白银现货 | 新浪 XAG | CMES 交易日，纽约 17:00 |
| `ndx` | 纳斯达克 100 | [FRED NASDAQ100](https://fred.stlouisfed.org/series/NASDAQ100) | [XNAS](https://www.nasdaq.com/market-activity/stock-market-holiday-schedule)，含提前收盘 |
| `sse` | 上证综指 | 新浪 sh000001 | 沪深交易日，北京 15:00 |
| `chinext` | 创业板指 | 新浪 sz399006 | 沪深交易日，北京 15:00 |
| `star50` | 科创 50 | 新浪 sh000688 | 沪深交易日，北京 15:00 |

现货金银没有统一交易所收盘价。CMES 是交易日近似，特殊休市与供应商划日可能有差异。沪深市场使用 XSHG，按[上交所](https://www.sse.com.cn/disclosure/dealinstruc/closed/list/)和[深交所](https://www.szse.cn/disclosure/notice/t20260206_618970.html)休市安排核对。日历库只覆盖至 2026 年时，2027 年按[国务院办公厅放假安排](https://www.gov.cn/zhengce/content/202611/content_7085101.htm)剔除节假日与周末，显式标注 `calendar_provisional=true`。日历范围外不猜测。标的白名单在 [instruments.py](ai_digital_service/instruments.py)，新增同源标的时在这里配置，批量查询自动列出。

## 四个定时预测

按北京时间（`Asia/Shanghai`）确定今天和下周。目标日期是标的所在市场的交易日标签。例如北京时间周一早上预测纳指周一美股收盘，结果在北京时间周二凌晨才能结算。

| 时段 | 发布规则 | 休市处理 |
| --- | --- | --- |
| `today` | 09:00 预测当天 | 休市返回 `closed` |
| `tomorrow` | 14:30 预测次日 | 顺延至下一交易日。周五、周六、周日可分别发布对同一周一的预测 |
| `next_monday` | 始终列出下周一 | 取下周首个交易日 |
| `next_friday` | 始终列出下周五 | 取下周最后一个交易日 |

周一零点切换到新的一周。整周休市时，两项周目标一起顺延到下一个有交易的周。每个标的完成一根新日线后更新两个周目标。日线尚未到齐时，同一目标保留上次真实预测并标注 `refresh_pending=true`。不会把上周的目标当成本周的新目标。

- `requested_date` 是原定日期，`target` 是实际目标日。四项都预测目标日相对前一交易日 `comparison_date` 的**单日**涨跌，不累计中间几天的变化。
- `scheduled_at` 为计划时刻，`generated_at` 为实际生成时刻，`expires_at` 为目标收盘。启动延迟时只处理仍有效的时段，按计划时刻截取日线，并记录实际生成时间。北京时间跨日后，今天和明天的入口切换日期，之前的发布可查历史。
- 仅使用 `status=ready` 且在有效期内的结果。其余状态为 `scheduled` 待发布时间、`closed` 休市、`expired` 已收盘、`unavailable` 数据未齐和 `calendar_unavailable` 日历不足。批量响应含 `server_time` 和 `timezone`。缺失时保留时段和状态，不补 50% 或零涨跌。单项数据不可用或整批无可用结果时返回 503。
- `as_of` 是最后可用的完整交易日，`as_of_price` 是当日收盘价。`lead_sessions` 是从这根日线到目标日相隔的交易日数。比如周一 14:30 预测周二，输入截至上周五，预测周二相对周一收盘的涨跌。周一当日的未收盘价格不进入模型。

## 概率与幅度

| 字段 | 解读 |
| --- | --- |
| `p_up`、`p_down` | 0 至 1，乘以 100 显示百分比，平收各计一半 |
| `move.expected_pct` | 预计涨跌幅，已用百分数表示，−0.2 表示跌 0.2% |
| `move.up_avg_pct`、`move.down_avg_pct` | 分别在上涨和下跌情景中的平均幅度，带正负号。没有该方向样本时为 null |
| `move.p10_pct`、`move.p90_pct` | 目标涨跌幅的第 10 和第 90 百分位，构成名义 80% 区间 |
| `reference_close` | 目标日的前收盘。尚未知时为 null，相应的价格与点数也为 null |
| `move.expected_change`、`move.expected_close` | 预期变动额与收盘值。金银为美元每金衡盎司，指数为点，由 `unit` 标明 |
| `move.p10_close`、`move.p90_close` | 用已知前收盘价换算的收盘区间 |

模型按最近一期涨跌方向、绝对涨跌幅是否超过前 12 期（含本期）平均值分组。用 252 个已知结果，将各次输入对齐到相隔相同交易日数的单期结果。取同组样本 `matched`，增加 40 个等效样本向全组分布收缩。上涨概率的全组基准 `base_up` 用拉普拉斯平滑。幅度均值保留原始收益，区间则按当前与各次预测时点的 12 期平均绝对波动之比调整。涨多跌少和平均收益为负可以同时发生。

`evaluation` 是最多 104 期的逐期向前验证，仅用各时点已知的目标结果。周线较短的标的按实际可用期数显示 `n`。`brier` 与滚动基准 `base_brier` 比较概率误差，`mae_pct` 与始终预测零涨跌的 `zero_mae_pct` 比较平均绝对误差（百分点），均为越小越好。`coverage_80` 是该区间的历史覆盖率。数据可能事后修订，回测不代表未来表现，未模拟交易收益。

## 其他查询与归档

所有路径以公网 `/futu/public/digital` 或本地服务根地址为前缀。历史列表从新到旧。

| 路径 | 内容 |
| --- | --- |
| `/v1/forecast/{asset}/day`、`/v1/forecast/{asset}/week` | 滚动日线和周线。分别从最近完整交易日或交易周收盘预测下一期，周线按 ISO 周最后交易日。与四项定时预测分别归档 |
| `/v1/history/{asset}/{horizon}` | 最近 104 条真实发布，支持四项定时预测与 day、week，`result` 空表示尚未结算 |
| `/v1/factors/{horizon}` | 最近 104 条 day 或 week 跨市场因子快照 |
| `/v1/orderbook/gold/day` | 最近 288 条黄金日盘实采，含未通过质量检查的盘口 |
| `/v1/orderbook/gold/day/{target}` | 指定目标日的最近 288 条采样，日期格式为 YYYY-MM-DD |
| `/v1/markets` | 七个品种的报价与最近 300 个日线点，以及当前有效的日周预测摘要。缺失品种列在 `missing` |

同一时段的同次发布只写一次。目标日收盘并取得用于比较的两个收盘价后，结果记录 `reference_close`、`close`、`change_pct`、`actual_up`、`settled_at` 和预测误差。原始预测保持不变。真实历史从实际发布时开始积累。

**因子**。美元指数 DXY 使用新浪 DINIW 日线，纽约 17 点之前采集的当日价格不进入因子。FRED 提供十年期实际收益率 DFII10、十年期国债收益率 DGS10 和 VIXCLS。日预测取 5 个观测间隔，周预测取 20 个。指数趋势取窗口对数收益率，收益率趋势取基点变化。加速度为本窗口趋势减去前一窗口趋势。每个来源各自标明数据日期，有效样本不足或相对基准滞后超过 7 天时省略。因子供研究使用，暂不参与模型加权。

**盘口**。黄金滚动日线的 Polymarket Pyth 合约单独展示，价差超过 10 美分、过期或缺边时不显示中点概率。每次采集记录两侧最优价和数量，按 `observed_at` 保留 365 天的实采记录。盘口单边、价差过宽或过期时，`quality` 分别为 `one_sided`、`wide`、`stale`，中点概率为 null。无同口径合约时没有记录。做回测时按目标日筛选 `observed_at` 不晚于决策时刻的快照，另校验 `quoted_at` 与有效期。实时盘口与最初发布的模型概率可能来自不同时间。历史接口不会把后来取得的盘口填进早期预测。

**行情**。新浪提供 DINIW 美元指数、GC 纽约金、SI 纽约银、CAD 伦敦铜、AHD 伦敦铝、OIL 布伦特原油和 LC0 碳酸锂主连。日线每 30 分钟更新，批量报价约每 5 分钟更新。最新一项可能是盘中报价，`quoted_at` 是所用报价的时间，`history_fetched_at` 是日线采集时间。批次超过 15 分钟或全部品种不可用时返回 503。这里的 GC 期货与预测标的 XAU 现货分开处理。

## 启动与查询

在仓库根目录用 Python 3.13 安装。服务默认监听本机。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install '.[service]'
.venv/bin/ai-digital-service --port 8765
```

```sh
curl http://127.0.0.1:8765/v1/forecast/gold/day
curl http://127.0.0.1:8765/v1/forecast/gold/week
curl http://127.0.0.1:8765/v1/forecast/ndx/day
curl http://127.0.0.1:8765/v1/forecast/ndx/week
```

`/healthz` 只表示进程存活。采集器约每五分钟检查更新，定时发布独立在北京时间 00:00、09:00、14:30 唤醒，优先从已完成日线生成。对外请求仅读快照或 SQLite，不触发上游采集。用 `--data-dir` 指定可写的持久化目录，默认使用 `~/.local/share/ai-digital-service`。Docker 镜像内目录为 `/data`，挂载时需确保运行用户可以写入。每个目录只运行一个采集进程。

容器部署使用 `deploy/compose.yaml`，将外部网络名、镜像仓库、版本和数据目录分别设置为 `DIGITAL_NETWORK`、`REGISTRY_ENDPOINT`、`IMAGE_TAG`、`DATA_DIR`。数据目录须允许 UID 10001 写入。服务仅在容器网络监听。可通过 `DIGITAL_FEED_PROXY` 指定 FRED、Polymarket 和新浪批量报价的 SOCKS5 代理，使用 `socks5h://` 让代理端解析域名。新浪日线直接采集。查询参数无法改变采集地址。

## Futu 策略侧

策略进程可在同一仓库用 `python -m pip install .` 安装无第三方依赖的客户端。每批决策前读取一次，使用可信的服务地址。下例中的时间为策略决策时刻。

```python
from datetime import datetime, timezone
from ai_digital_service.client import fetch_factor

factor = fetch_factor("http://127.0.0.1:8765", "gold", "day", datetime.now(timezone.utc))
```

因子等于上涨概率减下跌概率，范围为 −1 到 1。客户端检查标的、周期、模型版本、概率和值的有效时间。请求超时、限流、数据过期或校验失败时让本次因子缺席。回测应用 `strategy_factor(record, asset, horizon, decision_time)` 读取当时存档，避免引入未来信息。策略自行决定仓位和交易条件。

## 公开访问边界

仅接受匿名 GET，拒绝请求体、查询参数和未列出的标的或周期。滚动 60 秒每个对端 IPv4 或 IPv6 /64 最多 30 次，单进程总计 600 次，超额返回 429 和 Retry-After。健康检查也计数。客户端指定的转发头无效。

公网入口使用 TLS 反向代理，设置请求头读取超时、连接上限和真实来源限流。后端按直连对端计数，同一反向代理下共享其额度。部署多副本时须在入口统一限流。服务不需要交易凭据。

## 验证

```sh
.venv/bin/python -m pip install '.[service,service-test]'
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m unittest discover -s service_tests
```
