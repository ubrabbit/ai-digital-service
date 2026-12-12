# AI Digital Service

以最近已完成的交易日或交易周为基准，估计下一期收盘走高、走低的概率。服务在单个进程中维护四条预测，启动后后台采集。查询只读内存。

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

`/healthz` 只表示进程存活。启动采集中、源数据缺失或预测已过期时，对应查询返回 503 和 Retry-After。每五分钟检查一次需要更新的记录。服务重启会重新计算，调用方应存档决策时实际收到的快照。

## 预测口径

- `gold` 使用新浪 XAU 现货日线。按 CMES 日历估计交易日，采用纽约时间 17 点的日界。现货没有统一交易所收盘价，特殊休市和供应商划日规则可能有差异。
- `ndx` 使用 [FRED NASDAQ100](https://fred.stlouisfed.org/series/NASDAQ100) 的日收盘和 XNAS 日历，包含提前收盘。供应商发布延迟时，服务等待对应收盘数据。
- `as_of` 和 `target` 是基准和目标交易日。周线取每个 ISO 周最后一个交易日。盘中展示上次收盘锁定的预测，周中展示上周末生成的本周预测。到 `expires_at` 失效。平收双方各计一半。
- `p_up` 和 `p_down` 在 0 到 1 之间。模型用最近一期方向、绝对涨跌幅是否高于近 12 期平均绝对涨跌幅分组。在前 252 个已知结果中计算同组上涨率，用 40 个等效样本向经拉普拉斯平滑的全组上涨率 `base_up` 收缩。`matched` 是同组样本数。
- `evaluation` 逐期向前滚动验证最近 104 期，每步只使用其之前已知的收盘序列。Brier 分数越小越好，`base_brier` 是同期滚动历史频率基准。历史序列可能包含事后修订。结果只评价概率误差，未计入交易成本或模拟策略收益。
- `polymarket` 是黄金日线独立的 Pyth 口径参考。通过 Digital Oracle 按目标日期读取 Up 订单簿，展示买一、卖一、中点和时间。无对应数据、盘口超过 15 分钟、价差超过 10 美分或订单簿无效时返回 null。周线和 NDX 只提供模型概率。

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
