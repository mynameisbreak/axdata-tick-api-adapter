# axdata_tick — tick-stock-panel 数据源插件

进程内数据源插件：面板后端直接 `import axdata` 调 AxData SDK，**不额外起 HTTP 服务**。

## 一、前置条件（宿主环境做一次）

插件以 `python` runtime 在面板后端进程内执行，SDK 必须装进**面板后端自己的 Python 环境**（外部 ZIP 插件不会自动安装依赖）：

```bash
pip install "axdata>=0.1.4"          # 内含 axdata_source_tdx 原生行情库
```

- `realtime` / `minute` / `depth5`：走通达信/新浪网络行情，装上 SDK 即可用。
- `daily`：走通达信历史 K 线，不依赖本地数据仓。
- `adj_factor` / `financial`：读 AxData 本地 parquet 数据仓（`AXDATA_DATA_DIR` 或默认 `data/` 目录），需用 `axdata`  CLI 同步过对应表；表缺失时该数据集返回空表并记录 warning，不影响其他数据集。

可用性可用 `check` 自检：SDK 不可导入时面板会显示 `install_hint`。

## 二、安装到面板

目录式（开发期）：把 `integrations/tick-panel/axdata_tick/` 整个目录复制为面板 `data/plugins/axdata_tick/`（面板会扫描目录形态插件），重启后端生效。

ZIP 式（分发）：

```bash
cd integrations/tick-panel/axdata_tick
zip -r ../axdata_tick-0.1.0.zip .        # plugin.yaml 必须在 ZIP 根目录，不能多包一层
```

然后在面板「数据源插件 → 上传插件」安装，重启生效。压缩包上限 20 MiB，解压上限 80 MiB。

## 三、数据集与来源

| 数据集 | 来源接口 | 说明 |
| --- | --- | --- |
| `daily` | `stock_kline_daily_tdx`（指数走 `index_kline_tdx`） | 不复权日 K，`adjust=none`；时间窗在插件内过滤 |
| `adj_factor` | 本地 `adj_factor` 表 | 累积因子 → 除权事件，`ex_factor = prev/cur` |
| `minute` | `stock_kline_minute_tdx` | 1/5/15/30/60 分钟，`minute_history_days = 90` |
| `realtime` | `stock_realtime_snapshot_tdx` / `index_realtime_snapshot_tdx` | 全市场按 100 只/批并发快照；软失败返回 `[]` |
| `depth5` | `stock_order_book_tdx` | 真五档买卖盘（非快照单档拼装） |
| `financial` | `stock_financial_report_sina` | `资产负债表/利润表/现金流量表`（也接受 `balance/income/cashflow`），长表 |

## 四、单位与口径（踩过的坑）

- `volume`：**手**（1 手 = 100 股）。通达信日/分钟线本身已是手；`stock_intraday_sina` 逐笔是股，插件内部已 `/100`。
- `amount` / `turnover`：**元**。注意 SDK 的 `daily` 元数据表声明千元，但实测 `stock_kline_daily_tdx` 返回元，插件按实测值透传。
- `change_pct`：面板契约是**小数制**，SDK 快照返回百分数，插件统一 `/100`；`turnover_rate` 同理。
- 价格：日/分钟线均为不复权原始价，复权交给 `adj_factor` + 面板 enriched 流程。
- `datetime`：北京墙钟 naive（不带时区）。

## 五、已知局限（契约层面无法回避）

1. `stock_kline_daily_tdx` / `stock_kline_minute_tdx` **不支持按条数截断**（无 `count` 参数），日线一次返回全历史（约 6000 根/只），分钟线约 91 个交易日。插件在内存里按时间窗过滤；`get_daily` 单批 symbol 已分块到 100 只，避免一次性放大倍数过高。
2. 全市场 `get_realtime` 需要枚举 `stock_basic_exchange` 后逐批快照，A 股 5000+ 只约 50 批；通达信偶发 `0x-001` 超时，失败批次被跳过，整体不阻塞。
3. `get_adj_factors` 依赖本地数据仓且只还原事件行（`ex_factor`），停牌/无因子行不产生事件。
4. `financial` 为新浪长表（`item_name/item_value/report_date/report_type`），与面板财务表结构按 `table` 别名映射，字段不完全一致时以 `preview` 为准。

## 六、自检

```bash
# 离线契约测试（仓库根目录）
python -m pytest tests/test_axdata_tick_plugin_provider.py -q

# 真实联网冒烟：在面板后端环境或本仓 PYTHONPATH 注入 SDK 后
PYTHONPATH="packages/axdata-sdk;libs/axdata_core/src;libs/axdata_core" \
python -c "
import importlib.util, pathlib
spec = importlib.util.spec_from_file_location('p', 'integrations/tick-panel/axdata_tick/provider.py')
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
p = m.Provider()
print(p.check())
print(p.test_dataset('daily', ['600519.SH']))
print(p.test_dataset('realtime', ['000001.SZ']))
print(p.test_dataset('depth5', ['600519.SH']))
"
```
