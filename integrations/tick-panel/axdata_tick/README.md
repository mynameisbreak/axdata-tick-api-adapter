# axdata_tick — tick-stock-panel 数据源插件

进程内数据源插件：面板后端直接调用 AxData 的 `axdata_core.request_interface`，
**不额外起 HTTP 服务**，也不需要 `requests`/FastAPI。

> `realtime` 行的 `name`（股票简称）由 `stock_codes_tdx` 回填，进程内按 1 小时 TTL 缓存；快照本身不带名称。

## 一、运行形态

```
面板后端进程 ──> axdata_core.request_interface ──> TDX 源包（axdata_source_tdx）
                                              └─> 新浪源（财务/逐笔）
                                              └─> 本地 parquet 表（adj_factor 等，可选）
```

- 优先 `axdata_core`（纯 Python，无第三方 HTTP 依赖）；导入失败才回退
  `AxDataClient`（需要 `requests`）。
- 通达信接口由可选 Provider 包 `axdata_source_tdx` 提供，`axdata_core`
  通过 entry point（组 `axdata.providers`）发现它。**没有该源包时只有
  `financial` 可用**，其余数据集会报「TDX 插件未安装或不可用」。

## 二、部署

### 2.1 标准 Python 后端

```bash
pip install "axdata>=0.1.4"    # 会带上 axdata_core 与 axdata_source_tdx
python integrations/tick-panel/build_zip.py
```

在面板「数据源插件 → 上传插件」安装 ZIP，**重启后端**生效。

### 2.2 冻结宿主（PyInstaller 桌面版，如 TSP / `D:\TSP`）

冻结解释器没有 pip，且 `_internal` 不是可写 `site-packages`，需要手工把
三个纯 Python 包放进去，并补 `.dist-info`（否则 entry point 发现不到 TDX）：

```bash
python integrations/tick-panel/deploy_frozen_host.py "D:/TSP/_internal"
```

脚本会：

1. 复制 `axdata_core`、`axdata_source_tdx`、`axdata_source_tdx_ext` 到 `_internal`；
2. 写 `<包名>-0.1.0.dist-info/`（`METADATA`、`entry_points.txt`、`top_level.txt`、`RECORD`）。

然后安装插件 ZIP 并重启式启动 `TSP.exe`。验收：

```bash
curl -s http://127.0.0.1:3018/api/settings/data-sources | python -m json.tool | grep -A3 axdata_tick
curl -s -X POST http://127.0.0.1:3018/api/settings/data-sources/test \
  -H "Content-Type: application/json" \
  -d '{"provider":"axdata_tick","dataset":"daily","symbols":["600519.SH"]}'
```

预期 `available=true`、`enabled=true`，六个数据集均可 `test`（`adj_factor`
在无本地数据仓时为空表，属正常）。

## 三、数据集与来源

| 数据集 | 来源接口 | 说明 |
| --- | --- | --- |
| `daily` | `stock_kline_daily_tdx`（指数走 `index_kline_tdx`） | 不复权日 K，`adjust=none`；时间窗在插件内过滤 |
| `adj_factor` | 本地 `adj_factor` 表 | 累积因子 → 除权事件，`ex_factor = prev/cur`；无仓返回空表 |
| `minute` | `stock_kline_minute_tdx` | 1/5/15/30/60 分钟，`minute_history_days = 90` |
| `realtime` | `stock_realtime_snapshot_tdx` / `index_realtime_snapshot_tdx` | 全市场按 100 只/批并发；软失败返回 `[]` |
| `depth5` | `stock_order_book_tdx` | 真五档买卖盘（按 `level` 组装，非单档拼装） |
| `financial` | `stock_financial_report_sina` | `资产负债表/利润表/现金流量表`（`balance/income/cashflow`），长表 |

股票列表（`get_instruments` / 全市场实时枚举）优先 `stock_codes_tdx`
（无本地仓也能用，5584 只），失败回退本地 `stock_basic_exchange` 表。

## 四、单位与口径

- `volume`：**手**（1 手 = 100 股）。通达信日/分钟线本身是手；逐笔是股，插件已 `/100`。
- `amount`：**元**。SDK 元数据表对 `daily` 声明千元，实测 `stock_kline_daily_tdx` 返回元，插件按实测透传。
- `change_pct` / `turnover_rate`：面板契约是**小数制**，SDK 快照给百分数，插件统一 `/100`。
- 价格：日/分钟线均为不复权原始价，复权交给 `adj_factor` + 面板 enriched 流程。
- `datetime`：北京墙钟 naive（不带时区）。
- 开盘前/停牌快照 `last_price<=0` 会被丢弃，避免 `change_pct=-100%` 误报。

## 五、已知局限

1. `stock_kline_daily_tdx` / `stock_kline_minute_tdx` 没有 `count` 参数，
   日线一次返回全历史（约 6000 根/只），分钟线约 90 个交易日；插件在内存按
   时间窗过滤，单批 symbol 分块到 100 只。
2. 全市场 `get_realtime` 约 50 批快照；通达信偶发 `0x-001` 超时，失败批次跳过，
   不阻塞其它批次。
3. `adj_factor` 需要本地 parquet 数据仓；无仓时返回空表（面板跳过复权）。
4. `financial` 是新浪长表（`item_name/item_value/report_date`），与面板财务表
   结构不是一一对应，`table` 仅做报表类型别名映射。
5. 冻结宿主升级 TSP 后 `_internal` 内的三个包可能被覆盖，升级后重跑
   `deploy_frozen_host.py`。

## 六、自检

```bash
python integrations/tick-panel/build_zip.py
python -m pytest tests/test_axdata_tick_plugin_provider.py -q   # 26 项，离线
```

真实环境自检见 `Provider.test_dataset`（面板 test 接口同一实现）。
