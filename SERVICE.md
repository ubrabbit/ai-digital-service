# AI Digital Service

以最近已完成的交易日或交易周为基准，估计下一期收盘走高、走低的概率。单进程定时采集。实时接口读内存，历史接口读 SQLite。外部请求不能触发上游采集。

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

`/healthz` 只表示进程存活。启动采集中、源数据缺失或预测已过期时，对应查询返回 503 和 Retry-After。每五分钟检查一次需要更新的记录。用 `--data-dir` 指定可写的持久化目录，默认使用 `~/.local/share/ai-digital-service`。Docker 镜像内目录为 `/data`，挂载时需确保运行用户可以写入。每个目录只运行一个采集进程。

容器部署使用 `deploy/compose.yaml`，将外部网络名、镜像仓库、版本和数据目录分别设置为 `DIGITAL_NETWORK`、`REGISTRY_ENDPOINT`、`IMAGE_TAG`、`DATA_DIR`。数据目录须允许 UID 10001 写入。服务仅在容器网络监听。可通过 `DIGITAL_FEED_PROXY` 指定 FRED、Polymarket 和新浪批量报价的 SOCKS5 代理，使用 `socks5h://` 让代理端解析域名。新浪日线直接采集。查询参数无法改变采集地址。

## 预测口径

- `gold` 使用新浪 XAU 现货日线。按 CMES 日历估计交易日，采用纽约时间 17 点的日界。现货没有统一交易所收盘价，特殊休市和供应商划日规则可能有差异。
- `ndx` 使用 [FRED NASDAQ100](https://fred.stlouisfed.org/series/NASDAQ100) 的日收盘和 XNAS 日历，包含提前收盘。供应商发布延迟时，服务等待对应收盘数据。
- `as_of` 和 `target` 是基准和目标交易日。周线取每个 ISO 周最后一个交易日。盘中展示上次收盘锁定的预测，周中展示上周末生成的本周预测。到 `expires_at` 失效。平收双方各计一半。
- `p_up` 和 `p_down` 在 0 到 1 之间。模型用最近一期方向、绝对涨跌幅是否高于近 12 期平均绝对涨跌幅分组。在前 252 个已知结果中计算同组上涨率，用 40 个等效样本向经拉普拉斯平滑的全组上涨率 `base_up` 收缩。`matched` 是同组样本数。
- `evaluation` 逐期向前滚动验证最近 104 期，每步只使用其之前已知的收盘序列。Brier 分数越小越好，`base_brier` 是同期滚动历史频率基准。历史序列可能包含事后修订。结果只评价概率误差，未计入交易成本或模拟策略收益。
- `polymarket` 是黄金日线独立的 Pyth 口径参考。通过 Digital Oracle 按目标日期核验合约并读取 Up、Down 的买一、卖一、挂单量和时间。参考概率取 Up 买卖中点，随盘口变化。无对应数据、盘口超过 15 分钟、价差超过 10 美分或订单簿无效时返回 null。周线和 NDX 只提供模型概率。

## V2 查询与归档

所有接口均为 GET。下表的 `asset` 可取 `gold` 或 `ndx`，`horizon` 可取 `day` 或 `week`。历史列表以新到旧排列。

| 路径 | 内容 |
| --- | --- |
| `/v1/forecast/{asset}/{horizon}` | 当期锁定的模型概率、收盘基准、当时可见的因子与独立更新的盘口 |
| `/v1/history/{asset}/{horizon}` | 最近 104 条真实预测及后续结果，尚未结算的 `result` 为 null |
| `/v1/factors/{horizon}` | 最近 104 条跨市场因子快照，新增来源或日期推进时归档 |
| `/v1/orderbook/gold/day` | 最近 288 条黄金日盘采样，包括未通过质量检查的盘口 |
| `/v1/orderbook/gold/day/{target}` | 指定目标日最近 288 条采样，日期格式为 YYYY-MM-DD |
| `/v1/markets` | 七个品种的报价与最近 300 个日线点，按日期升序，缺失品种列在 `missing`，`forecasts` 只含查询时有效的日、周模型摘要，含同类样本数 `matched` 和训练样本总数 `train_n`。下游须按各自的 `expires_at` 失效 |

**预测与结算**。首次生成时固定 `reference_close`、模型版本、目标期、因子和概率。重启会读回尚未过期的预测。目标日结束并取得对应收盘价后记录 `close`、`actual_up`、`settled_at`、`brier` 与 `base_brier`。不补造停机期间错过的预测。历史接口中的结果只用于事后评估。

**因子**。美元指数 DXY 使用新浪 DINIW 日线，纽约 17 点之前采集的当日价格不进入因子。FRED 提供十年期实际收益率 DFII10、十年期国债收益率 DGS10 和 VIXCLS。日预测取 5 个观测间隔，周预测取 20 个。指数趋势取窗口对数收益率，收益率趋势取基点变化。加速度为本窗口趋势减去前一窗口趋势。每个来源各自标明数据日期，有效样本不足或相对基准滞后超过 7 天时省略。因子供研究使用，暂不参与模型加权。

**盘口**。每次采集记录两侧最优价和数量，按 `observed_at` 保留 365 天的实采记录。盘口单边、价差过宽或过期时，`quality` 分别为 `one_sided`、`wide`、`stale`，中点概率为 null。无同口径合约时没有记录。做回测时按目标日筛选 `observed_at` 不晚于决策时刻的快照，另校验 `quoted_at` 与有效期。实时盘口与最初发布的模型概率可能来自不同时间。历史接口不会把后来取得的盘口填进早期预测。

**行情**。新浪提供 DINIW 美元指数、GC 纽约金、SI 纽约银、CAD 伦敦铜、AHD 伦敦铝、OIL 布伦特原油和 LC0 碳酸锂主连。日线每 30 分钟更新，批量报价约每 5 分钟更新。最新一项可能是盘中报价，`quoted_at` 是所用报价的时间，`history_fetched_at` 是日线采集时间。批次超过 15 分钟或全部品种不可用时返回 503。这里的 GC 期货与预测标的 XAU 现货分开处理。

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
