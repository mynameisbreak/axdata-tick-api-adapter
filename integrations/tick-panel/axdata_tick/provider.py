"""AxData 数据源插件（tick-stock-panel）。

进程内直接调用 ``axdata`` SDK，不依赖任何额外 HTTP 服务：原来的
``apps/api/tick_adapter_routes.py``（FastAPI 路由）只是 SDK 的薄封装，
这里把同样的取数逻辑搬到 Provider 里，省掉一层网络与一个常驻进程。

契约要点（对应 docs/plugin-development.md）：
- symbol 一律带交易所后缀，例如 600519.SH / 000001.SZ；
- daily 不做复权，OHLC 为原始价，volume 单位为手，amount 单位为元；
- change_pct 用小数制（-0.01 表示 -1%），SDK 给的是百分数，必须 /100；
- 缺字段返回 None，不做启发式补全；
- realtime 软失败返回 []，get_realtime_symbols 软失败返回 None；
- 其余方法失败抛 ProviderRequestError（宿主包不可导入时降级为 RuntimeError）。

单位实测记录（2026-12-04，600519.SH）：
- stock_kline_daily_tdx：volume=39828.32（手），amount=5.897556e9（元）；
- stock_kline_minute_tdx：volume=1895（手），amount=281407488（元）；
- stock_realtime_snapshot_tdx：volume=手，amount=元，change_pct=百分数，
  average_price=成交额/(成交量*100)；
- stock_order_book_tdx：逐档一行，volume=手；
- 本地 parquet ``daily`` 表的 amount 字段口径是「千元」，与本插件使用的
  K 线接口不同，切勿混用。
"""

from __future__ import annotations

import inspect
import logging
import math
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import polars as pl

logger = logging.getLogger(__name__)

DEFAULT_DATASETS = [
    "daily",
    "adj_factor",
    "minute",
    "realtime",
    "depth5",
    "financial",
]

#: 一次快照批量请求里最多抓多少只（太大容易触发源端超时）
_MAX_SNAPSHOT_SYMBOLS = 100
_MAX_SNAPSHOT_WORKERS = 8
_MAX_BATCH_SYMBOLS = 100
#: 1 分钟 K 线源端一次可返回约 90 个交易日的量
_MINUTE_HISTORY_DAYS = 90
_INTRADAY_PAGE_SIZE = 60
_MAX_INTRADAY_PAGES = 200

_DAILY_FIELDS = [
    "instrument_id",
    "trade_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
]
_MINUTE_FIELDS = _DAILY_FIELDS
_SNAPSHOT_FIELDS = [
    "instrument_id",
    "symbol",
    "last_price",
    "open",
    "high",
    "low",
    "pre_close",
    "volume",
    "amount",
    "change_pct",
    "change",
    "amplitude_pct",
    "short_turnover",
]
_INDEX_SNAPSHOT_FIELDS = [
    "instrument_id",
    "last_price",
    "open",
    "high",
    "low",
    "pre_close",
    "volume",
    "amount",
    "change_pct",
    "change",
    "amplitude_pct",
]
_ORDER_BOOK_FIELDS = [
    "instrument_id",
    "level",
    "bid_price",
    "bid_volume",
    "ask_price",
    "ask_volume",
]

_FREQS = {"1m", "5m", "15m", "30m", "60m"}
_STATEMENTS = {
    "balance": "资产负债表",
    "balancesheet": "资产负债表",
    "资产负债表": "资产负债表",
    "income": "利润表",
    "income_statement": "利润表",
    "profit": "利润表",
    "利润表": "利润表",
    "cashflow": "现金流量表",
    "cash_flow": "现金流量表",
    "现金流量表": "现金流量表",
}

_client_holder: dict[str, Any] = {}
_client_lock = threading.Lock()

#: 股票简称缓存（stock_codes_tdx 约 5000 行，按 TTL 复用，避免每次快照都重拉）
_NAME_TTL_SECONDS = 3600.0
_name_cache: dict[str, Any] = {"map": {}, "at": 0.0}
_name_lock = threading.Lock()


def _provider_error_class() -> type[Exception]:
    """优先用宿主提供的错误类型，独立运行时退化为 RuntimeError。"""

    try:
        from app.data_providers.base import ProviderRequestError
    except Exception:  # pragma: no cover - 宿主外部运行
        return RuntimeError
    return ProviderRequestError


def _normalize_code(code: str) -> str:
    """补齐交易所后缀，沿用适配层既有的 6→SH、其余→SZ 规则。"""

    code = str(code).strip().upper()
    if "." in code:
        return code
    bare = code
    if bare.startswith("6"):
        return f"{bare}.SH"
    if bare.startswith(("0", "3")):
        return f"{bare}.SZ"
    if bare.startswith(("4", "8")):
        return f"{bare}.BJ"
    return f"{bare}.SH"


def _exchange_of(code: str) -> str | None:
    suffix = code.rpartition(".")[2]
    return {"SH": "SSE", "SZ": "SZSE", "BJ": "BSE"}.get(suffix)


def _is_index_code(code: str) -> bool:
    """000xxx.SH / 399xxx.SZ 视为指数，与适配层保持一致。"""

    bare, _, suffix = code.partition(".")
    if suffix == "SH" and bare.startswith("000"):
        return True
    if suffix == "SZ" and bare.startswith("399"):
        return True
    return False


def _sanitize(value: Any) -> Any:
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, datetime):
        return value
    if hasattr(value, "isoformat") and not isinstance(value, str):
        try:
            return value.isoformat()
        except Exception:  # pragma: no cover - 非日期类型
            return value
    return value


def _records(result: Any) -> list[dict[str, Any]]:
    """把 SDK 返回值（DataFrame/list/dict）统一成行字典列表。"""

    if result is None:
        return []
    if isinstance(result, list):
        return [{k: _sanitize(v) for k, v in row.items()} for row in result]
    if isinstance(result, dict):
        return [{k: _sanitize(v) for k, v in result.items()}]
    records = getattr(result, "records", None)
    if isinstance(records, list):
        return [{k: _sanitize(v) for k, v in row.items()} for row in records]
    if hasattr(result, "to_dict"):
        try:
            rows = result.to_dict(orient="records")
        except TypeError:  # pragma: no cover - 旧 pandas
            rows = result.to_dict("records")
        return [{k: _sanitize(v) for k, v in row.items()} for row in rows]
    return []


def _date_of(value: Any) -> datetime | None:
    """把 trade_time / YYYYMMDD / ISO 串统一成北京墙钟 naive datetime。"""

    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(UTC).replace(tzinfo=None) + timedelta(hours=8)
        return value
    text = str(value).strip()
    if not text:
        return None
    if len(text) == 8 and text.isdigit():
        return datetime(int(text[:4]), int(text[4:6]), int(text[6:8]))
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None) + timedelta(hours=8)
    return parsed


def _to_date(value: Any) -> Any:
    parsed = _date_of(value)
    return parsed.date() if parsed is not None else None


def _chunks(items: list[str], size: int) -> list[list[str]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def _discover_data_root() -> str | None:
    for candidate in (
        os.environ.get("AXDATA_DATA_DIR"),
        os.environ.get("AXDATA_DATA_ROOT"),
    ):
        if candidate and Path(candidate).is_dir():
            return candidate
    plugin_data = Path(__file__).resolve().parent / "data"
    if plugin_data.is_dir():
        return str(plugin_data)
    return None


class _CoreCaller:
    """axdata_core.request_interface 的薄封装。

    冻结/打包宿主（如 TSP 桌面版）没有 requests 时，直接走 axdata_core
    即可完成本地接口调度，避免把整个 SDK 依赖链搬进宿主环境。
    """

    def __init__(self, data_root: Path | None = None) -> None:
        self.data_root = data_root

    def call(
        self,
        interface: str,
        fields: list[str] | None = None,
        **params: Any,
    ) -> Any:
        from axdata_core import request_interface

        kwargs: dict[str, Any] = {}
        if self.data_root is not None:
            kwargs["data_root"] = str(self.data_root)
        result = request_interface(
            interface,
            params={key: value for key, value in params.items() if value is not None},
            fields=fields,
            persist=False,
            **kwargs,
        )
        return getattr(result, "records", result)

    def query(
        self,
        name: str,
        fields: str | list[str] | tuple[str, ...] | None = None,
        **params: Any,
    ) -> Any:
        """与 ``AxDataClient.query`` 同形，便于无缝替换 SDK 客户端。"""

        if isinstance(fields, str):
            fields = [fields]
        try:
            return self.call(name, fields=list(fields) if fields else None, **params)
        except Exception:
            # 本地 parquet 表（daily/adj_factor/stock_basic_exchange）不是接口，
            # 冻结宿主已设置 data_root 时改走 query_table。
            if self.data_root is None:
                raise
            from axdata_core import query_table

            frame = query_table(
                name,
                root=str(self.data_root),
                fields=list(fields) if fields else None,
                filters={key: value for key, value in params.items() if value is not None},
            )
            if hasattr(frame, "to_dict"):
                return frame.to_dict(orient="records")
            return frame

    def adj_factor(
        self,
        fields: str | list[str] | tuple[str, ...] | None = None,
        **params: Any,
    ) -> Any:
        """本地 ``adj_factor`` 表（累积复权因子）。"""

        return self.query("adj_factor", fields=fields, **params)

    def stock_basic_exchange(
        self,
        fields: str | list[str] | tuple[str, ...] | None = None,
        **params: Any,
    ) -> Any:
        """交易所口径股票列表。"""

        return self.query("stock_basic_exchange", fields=fields, **params)

    def close(self) -> None:  # pragma: no cover - 无持有连接
        return None


def get_client() -> Any:
    """进程内单例调用器（首次调用才建立连接）。

    优先 axdata_core.request_interface（纯 Python，无 requests 依赖）；
    宿主已装完整 SDK 时回退 AxDataClient。
    """

    with _client_lock:
        if "client" not in _client_holder:
            data_root = _discover_data_root()
            try:
                from axdata_core import request_interface  # noqa: F401
            except Exception:
                try:
                    from axdata import AxDataClient
                except Exception as exc:  # pragma: no cover - 部署缺依赖
                    raise _provider_error_class()(
                        "axdata_core 未安装：请在面板后端环境执行 pip install axdata"
                    ) from exc
                _client_holder["client"] = (
                    AxDataClient(data_root=data_root) if data_root else AxDataClient()
                )
                logger.info(
                    "axdata provider client ready via SDK (data_root=%s)",
                    data_root or "default",
                )
            else:
                _client_holder["client"] = _CoreCaller(data_root=data_root)
                logger.info(
                    "axdata provider client ready via axdata_core (data_root=%s)",
                    data_root or "default",
                )
        return _client_holder["client"]


def reset_client() -> None:
    """测试与热更新用：丢弃缓存的 SDK 客户端。"""

    with _client_lock:
        client = _client_holder.pop("client", None)
    with _name_lock:
        _name_cache["map"] = {}
        _name_cache["at"] = 0.0
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # pragma: no cover - 关闭失败不影响退出
            logger.debug("axdata client close failed", exc_info=True)


def _list_instruments_rows(client: Any, fields: list[str] | None = None) -> list[dict[str, Any]]:
    """股票列表：优先通达信全量代码表，回退本地 ``stock_basic_exchange`` 表。

    冻结宿主通常没有本地数据仓，``stock_basic_exchange`` 不可用；
    ``stock_codes_tdx`` 是 TDX 源包提供的接口，无仓也能枚举全市场。
    """

    try:
        return _records(client.call("stock_codes_tdx", fields=fields))
    except Exception:
        return _records(client.query("stock_basic_exchange", fields=fields))


def _run_parallel(
    symbols: list[str],
    fetch_one: Callable[[str], list[dict[str, Any]]],
    workers: int = _MAX_SNAPSHOT_WORKERS,
) -> tuple[list[dict[str, Any]], list[str]]:
    data: list[dict[str, Any]] = []
    failed: list[str] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fetch_one, symbol): symbol for symbol in symbols}
        for future, symbol in futures.items():
            try:
                rows = future.result()
            except Exception as exc:
                failed.append(symbol)
                logger.warning("axdata fetch failed for %s: %s", symbol, exc)
                continue
            if rows:
                data.extend(rows)
            else:
                failed.append(symbol)
    return data, failed


def _notify_chunk(
    callback: Callable[..., None] | None, done: int, total: int
) -> None:
    """进度回调兼容：面板期望 ``(done, total)``，也接受单参 ``(done)``。"""

    if callback is None:
        return
    try:
        arity = len(inspect.signature(callback).parameters)
    except (TypeError, ValueError):  # 内建/不可内省的 callable
        arity = 1
    if arity >= 2:
        callback(done, total)
    else:
        callback(done)


def _name_map(client: Any) -> dict[str, str]:
    """股票简称映射（``instrument_id -> name``），带进程内 TTL 缓存。

    通达信快照本身不带名称，面板列表要显示简称就得回填。``stock_codes_tdx``
    一次约 5000 行，按 1 小时复用；刷新失败时沿用旧缓存，不阻塞行情。
    """

    with _name_lock:
        cached: dict[str, str] = dict(_name_cache["map"])
        fresh = time.monotonic() - float(_name_cache["at"]) < _NAME_TTL_SECONDS
    if cached and fresh:
        return cached
    try:
        rows = _list_instruments_rows(client, ["instrument_id", "name"])
    except Exception as exc:  # pragma: no cover - 网络异常
        logger.debug("axdata 名称表刷新失败，沿用旧缓存：%s", exc)
        return cached
    names = {
        str(row.get("instrument_id")): str(row.get("name"))
        for row in rows
        if row.get("instrument_id") and row.get("name")
    }
    if names:
        with _name_lock:
            _name_cache["map"] = names
            _name_cache["at"] = time.monotonic()
        return names
    return cached


def _snapshot_row(
    row: dict[str, Any], *, fallback_symbol: str, name: str | None = None
) -> dict[str, Any] | None:
    """把快照行映射成面板 realtime 契约行（change_pct 转小数制）。

    开盘前/停牌时通达信快照的 last_price 为 0，此时 change_pct 会被算成
    -100%，属于无效报价：返回 None，由调用方丢弃，避免面板误报暴跌。
    """

    try:
        last_price = float(row.get("last_price") or 0.0)
    except (TypeError, ValueError):
        return None
    if last_price <= 0:
        return None
    change_pct = row.get("change_pct")
    change_pct = (
        None if change_pct is None else round(float(change_pct) / 100.0, 8)
    )
    amplitude = row.get("amplitude_pct")
    turnover = row.get("short_turnover")
    return {
        "symbol": row.get("instrument_id") or fallback_symbol,
        "name": row.get("name") or name,
        "last_price": row.get("last_price"),
        "prev_close": row.get("pre_close"),
        "open": row.get("open"),
        "high": row.get("high"),
        "low": row.get("low"),
        "volume": row.get("volume"),
        "amount": row.get("amount"),
        "change_pct": change_pct,
        "change_amount": row.get("change"),
        "amplitude": amplitude,
        "turnover_rate": (
            None if turnover is None else round(float(turnover) / 100.0, 8)
        ),
        "timestamp": int(datetime.now(UTC).timestamp() * 1000),
    }


def _minute_rows(bars: list[dict[str, Any]], symbol: str) -> list[dict[str, Any]]:
    """K 线行 → 面板 minute 契约行（datetime 用北京墙钟 naive）。"""

    out: list[dict[str, Any]] = []
    for bar in bars:
        stamp = _date_of(bar.get("trade_time"))
        if stamp is None:
            continue
        out.append(
            {
                "symbol": symbol,
                "datetime": stamp.replace(second=0, microsecond=0),
                "open": bar.get("open"),
                "high": bar.get("high"),
                "low": bar.get("low"),
                "close": bar.get("close"),
                "volume": bar.get("volume"),
                "amount": bar.get("amount"),
            }
        )
    return out


def _aggregate_minute_bars(
    ticks: list[dict[str, Any]], symbol: str, date_str: str
) -> list[dict[str, Any]]:
    """新浪逐笔 → 1 分钟 OHLC（沿用适配层算法，逐笔 volume 单位为股，转手）。"""

    buckets: dict[str, dict[str, Any]] = {}
    for tick in ticks:
        raw = str(tick.get("tick_time") or tick.get("time") or "")
        digits = "".join(ch for ch in raw if ch.isdigit())
        if len(digits) >= 6:
            key = date_str + digits[:4]
        elif len(digits) == 4:
            key = date_str + digits
        else:
            continue
        price = tick.get("price")
        if price is None:
            continue
        bucket = buckets.setdefault(key, {"prices": [], "volume": 0.0, "amount": 0.0})
        bucket["prices"].append(float(price))
        volume = float(tick.get("volume") or 0.0) / 100.0
        bucket["volume"] += volume
        bucket["amount"] += float(price) * volume * 100.0
    bars: list[dict[str, Any]] = []
    for key in sorted(buckets):
        bucket = buckets[key]
        prices = bucket["prices"]
        bars.append(
            {
                "symbol": symbol,
                "datetime": datetime(
                    int(key[:4]),
                    int(key[4:6]),
                    int(key[6:8]),
                    int(key[8:10]),
                    int(key[10:12]),
                ),
                "open": prices[0],
                "high": max(prices),
                "low": min(prices),
                "close": prices[-1],
                "volume": bucket["volume"],
                "amount": bucket["amount"],
            }
        )
    return bars


def _empty_frame(columns: list[str]) -> pl.DataFrame:
    dtypes: dict[str, Any] = {}
    for column in columns:
        if column == "date":
            dtypes[column] = pl.Date
        elif column == "datetime":
            dtypes[column] = pl.Datetime
        elif column in {"symbol"}:
            dtypes[column] = pl.Utf8
        else:
            dtypes[column] = pl.Float64
    return pl.DataFrame(schema=dtypes)


def _as_frame(rows: list[dict[str, Any]], columns: list[str]) -> pl.DataFrame:
    if not rows:
        return _empty_frame(columns)
    return pl.DataFrame(rows).select(columns)


class Provider:
    """tick-stock-panel 数据源插件实现。"""

    name = "axdata_tick"
    builtin = False
    #: 1 分钟 K 线源端覆盖约 90 个交易日
    minute_history_days = _MINUTE_HISTORY_DAYS
    config = SimpleNamespace(datasets=DEFAULT_DATASETS)

    def __init__(self, config: Any | None = None) -> None:
        if config is not None:
            self.config = config
        self._closed = False

    # ------------------------------------------------------------------ 生命周期
    def close(self) -> None:
        reset_client()
        self._closed = True

    # ------------------------------------------------------------------ 日线
    def get_daily(
        self,
        symbols: list[str],
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        asset_type: str = "stock",
        on_chunk_done: Callable[..., None] | None = None,
    ) -> pl.DataFrame:
        client = get_client()
        rows: list[dict[str, Any]] = []
        done = 0

        def fetch_one(symbol: str) -> list[dict[str, Any]]:
            code = _normalize_code(symbol)
            if asset_type == "index" or _is_index_code(code):
                return self._index_daily(client, code, start_time, end_time)
            result = client.call(
                "stock_kline_daily_tdx",
                code=code,
                adjust="none",
                fields=_DAILY_FIELDS,
            )
            out: list[dict[str, Any]] = []
            for bar in _records(result):
                trade_day = _to_date(bar.get("trade_time"))
                if trade_day is None:
                    continue
                if start_time is not None and trade_day < start_time.date():
                    continue
                if end_time is not None and trade_day > end_time.date():
                    continue
                out.append(
                    {
                        "symbol": code,
                        "date": trade_day,
                        "open": bar.get("open"),
                        "high": bar.get("high"),
                        "low": bar.get("low"),
                        "close": bar.get("close"),
                        "volume": bar.get("volume"),
                        "amount": bar.get("amount"),
                    }
                )
            return out

        for chunk in _chunks(symbols, _MAX_BATCH_SYMBOLS):
            chunk_rows, failed = _run_parallel(chunk, fetch_one)
            rows.extend(chunk_rows)
            if failed and len(failed) == len(chunk):
                raise _provider_error_class()(
                    f"axdata daily 全部失败：{', '.join(failed[:5])}"
                )
            done += len(chunk)
            _notify_chunk(on_chunk_done, done, len(symbols))
        return _as_frame(
            rows, ["symbol", "date", "open", "high", "low", "close", "volume", "amount"]
        )

    def _index_daily(
        self,
        client: Any,
        code: str,
        start_time: datetime | None,
        end_time: datetime | None,
    ) -> list[dict[str, Any]]:
        result = client.call("index_kline_tdx", code=code, period="day", count=800)
        out: list[dict[str, Any]] = []
        for bar in _records(result):
            trade_day = _to_date(bar.get("trade_time"))
            if trade_day is None:
                continue
            if start_time is not None and trade_day < start_time.date():
                continue
            if end_time is not None and trade_day > end_time.date():
                continue
            out.append(
                {
                    "symbol": code,
                    "date": trade_day,
                    "open": bar.get("open"),
                    "high": bar.get("high"),
                    "low": bar.get("low"),
                    "close": bar.get("close"),
                    "volume": bar.get("volume"),
                    "amount": bar.get("amount"),
                }
            )
        return out

    # ------------------------------------------------------------------ 复权因子
    def get_adj_factors(
        self,
        symbols: list[str],
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        asset_type: str = "stock",
        on_chunk_done: Callable[..., None] | None = None,
    ) -> pl.DataFrame:
        """本地 parquet ``adj_factor`` 累积因子 → 面板 ex_factor 事件行。

        AxData 的 ``adj_factor`` 表每个交易日一行、值为累积因子；面板契约要求
        每条记录代表一次除权除息事件，``ex_factor`` 是当日复权价格乘数，因此
        这里按相邻交易日的比值 (前值 / 当日值) 还原事件，比值等于 1 的平日记
        录丢弃。数据仓未就绪时返回空表，让面板跳过复权而不是整链失败。
        """

        client = get_client()
        rows: list[dict[str, Any]] = []
        done = 0
        for chunk in _chunks(symbols, _MAX_BATCH_SYMBOLS):
            for symbol in chunk:
                code = _normalize_code(symbol)
                try:
                    result = client.adj_factor(ts_code=code)
                except Exception as exc:
                    logger.warning("adj_factor 读取失败 %s：%s", code, exc)
                    continue
                events = self._adj_events(code, _records(result), start_time, end_time)
                rows.extend(events)
                done += 1
                _notify_chunk(on_chunk_done, done, len(symbols))
        return _as_frame(rows, ["symbol", "trade_date", "ex_factor"])

    @staticmethod
    def _adj_events(
        code: str,
        bars: list[dict[str, Any]],
        start_time: datetime | None,
        end_time: datetime | None,
    ) -> list[dict[str, Any]]:
        points: list[tuple[Any, float]] = []
        for bar in bars:
            factor = bar.get("adj_factor")
            if factor is None:
                continue
            trade_day = _to_date(bar.get("trade_date"))
            if trade_day is None:
                continue
            points.append((trade_day, float(factor)))
        points.sort(key=lambda item: item[0])
        events: list[dict[str, Any]] = []
        for index in range(1, len(points)):
            trade_day, factor = points[index]
            previous = points[index - 1][1]
            if factor == 0 or previous == 0 or factor == previous:
                continue
            if start_time is not None and trade_day < start_time.date():
                continue
            if end_time is not None and trade_day > end_time.date():
                continue
            events.append(
                {
                    "symbol": code,
                    "trade_date": trade_day,
                    "ex_factor": round(previous / factor, 8),
                }
            )
        return events

    # ------------------------------------------------------------------ 分钟
    def get_minute(
        self,
        symbols: list[str],
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        asset_type: str = "stock",
        on_chunk_done: Callable[..., None] | None = None,
        freq: str = "1m",
    ) -> pl.DataFrame:
        period = freq if freq in _FREQS else "1m"
        rows: list[dict[str, Any]] = []
        done = 0
        for chunk in _chunks(symbols, _MAX_BATCH_SYMBOLS):
            chunk_rows, failed = _run_parallel(
                chunk,
                lambda symbol: self._minute_for(
                    symbol, start_time, end_time, period
                ),
            )
            rows.extend(chunk_rows)
            if failed and len(failed) == len(chunk):
                raise _provider_error_class()(
                    f"axdata minute 全部失败：{', '.join(failed[:5])}"
                )
            done += len(chunk)
            _notify_chunk(on_chunk_done, done, len(symbols))
        return _as_frame(
            rows,
            [
                "symbol",
                "datetime",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "amount",
            ],
        )

    def _minute_for(
        self,
        symbol: str,
        start_time: datetime | None,
        end_time: datetime | None,
        period: str,
    ) -> list[dict[str, Any]]:
        client = get_client()
        code = _normalize_code(symbol)
        result = client.call(
            "stock_kline_minute_tdx",
            code=code,
            period=period,
            adjust="none",
            fields=_MINUTE_FIELDS,
        )
        bars = _minute_rows(_records(result), code)
        if start_time is not None:
            lower = start_time.replace(tzinfo=None)
            bars = [bar for bar in bars if bar["datetime"] >= lower]
        if end_time is not None:
            upper = end_time.replace(tzinfo=None)
            bars = [bar for bar in bars if bar["datetime"] <= upper]
        return bars

    def get_intraday_batch(
        self,
        symbols: list[str],
        count: int = 300,
        asset_type: str = "stock",
    ) -> pl.DataFrame:
        """full_minute 数据集：当日最后 count 根 1 分钟 K。"""

        rows: list[dict[str, Any]] = []
        for chunk in _chunks(symbols, _MAX_BATCH_SYMBOLS):
            chunk_rows, failed = _run_parallel(
                chunk, lambda symbol: self._intraday_for(symbol, count)
            )
            rows.extend(chunk_rows)
            if failed and len(failed) == len(chunk):
                raise _provider_error_class()(
                    f"axdata intraday 全部失败：{', '.join(failed[:5])}"
                )
        return _as_frame(
            rows,
            [
                "symbol",
                "datetime",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "amount",
            ],
        )

    def _intraday_for(self, symbol: str, count: int) -> list[dict[str, Any]]:
        client = get_client()
        code = _normalize_code(symbol)
        result = client.call(
            "stock_kline_minute_tdx",
            code=code,
            period="1m",
            adjust="none",
            fields=_MINUTE_FIELDS,
        )
        bars = _minute_rows(_records(result), code)
        if not bars:
            return []
        last_day = bars[-1]["datetime"].date()
        today = [bar for bar in bars if bar["datetime"].date() == last_day]
        return today[-count:] if count > 0 else today

    def get_intraday_latest(
        self, symbols: list[str] | None = None, count: int = 3
    ) -> pl.DataFrame:
        client = get_client()
        basics = _list_instruments_rows(client, ["instrument_id"])
        codes = [
            row["instrument_id"]
            for row in basics
            if row.get("instrument_id")
        ]
        if symbols:
            keep = {_normalize_code(symbol) for symbol in symbols}
            codes = [code for code in codes if code in keep]
        if not codes:
            return _empty_frame(
                ["symbol", "datetime", "open", "high", "low", "close", "volume", "amount"]
            )
        rows: list[dict[str, Any]] = []
        picked, _failed = _run_parallel(
            codes[: _MAX_SNAPSHOT_SYMBOLS],
            lambda symbol: self._intraday_for(symbol, count),
            workers=_MAX_SNAPSHOT_WORKERS,
        )
        rows.extend(picked)
        return _as_frame(
            rows,
            ["symbol", "datetime", "open", "high", "low", "close", "volume", "amount"],
        )

    # ------------------------------------------------------------------ 实时
    def get_realtime(self) -> list[dict[str, Any]]:
        try:
            client = get_client()
            basics = _list_instruments_rows(client, ["instrument_id"])
            codes = [row["instrument_id"] for row in basics if row.get("instrument_id")]
        except Exception as exc:
            logger.warning("axdata realtime 枚举股票列表失败：%s", exc)
            return []
        rows: list[dict[str, Any]] = []
        for chunk in _chunks(codes, _MAX_SNAPSHOT_SYMBOLS):
            try:
                chunk_rows = self._snapshot(chunk)
            except Exception as exc:
                logger.warning("axdata realtime 快照批次失败：%s", exc)
                continue
            rows.extend(chunk_rows)
        return rows

    def get_realtime_symbols(
        self, symbols: list[str], *, asset_type: str = "stock"
    ) -> list[dict[str, Any]] | None:
        try:
            codes = [_normalize_code(symbol) for symbol in symbols]
        except Exception:
            return None
        rows: list[dict[str, Any]] = []
        try:
            for chunk in _chunks(codes, _MAX_SNAPSHOT_SYMBOLS):
                chunk_rows = self._snapshot(chunk)
                if not chunk_rows:
                    continue
                rows.extend(chunk_rows)
        except Exception as exc:
            logger.warning("axdata realtime_symbols 失败：%s", exc)
            return None
        return rows

    def _snapshot(self, codes: list[str]) -> list[dict[str, Any]]:
        client = get_client()
        result = client.call(
            "stock_realtime_snapshot_tdx",
            code=codes if len(codes) > 1 else codes[0],
            fields=_SNAPSHOT_FIELDS,
        )
        name_map = _name_map(client)
        mapped = (
            _snapshot_row(
                row,
                fallback_symbol=str(row.get("instrument_id") or ""),
                name=name_map.get(str(row.get("instrument_id") or "")),
            )
            for row in _records(result)
        )
        return [row for row in mapped if row is not None]

    def get_realtime_indices(self, symbols: list[str]) -> list[dict[str, Any]] | None:
        try:
            client = get_client()
            codes = [_normalize_code(symbol) for symbol in symbols]
            result = client.call(
                "index_realtime_snapshot_tdx",
                code=codes if len(codes) > 1 else codes[0],
                fields=_INDEX_SNAPSHOT_FIELDS,
            )
        except Exception as exc:
            logger.warning("axdata 指数快照失败：%s", exc)
            return None
        mapped = (
            _snapshot_row(row, fallback_symbol=str(row.get("instrument_id") or ""))
            for row in _records(result)
        )
        return [row for row in mapped if row is not None]

    # ------------------------------------------------------------------ 五档
    def get_depth_batch(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        client = get_client()
        result: dict[str, dict[str, Any]] = {}
        for chunk in _chunks(symbols, _MAX_BATCH_SYMBOLS):
            try:
                books = _records(
                    client.call(
                        "stock_order_book_tdx",
                        code=chunk if len(chunk) > 1 else chunk[0],
                        fields=_ORDER_BOOK_FIELDS,
                    )
                )
            except Exception as exc:
                logger.warning("axdata 五档失败 %s：%s", chunk[:3], exc)
                continue
            grouped: dict[str, dict[int, dict[str, Any]]] = {}
            for row in books:
                code = str(row.get("instrument_id") or "")
                level = row.get("level")
                if not code or level is None:
                    continue
                grouped.setdefault(code, {})[int(level)] = row
            for code, levels in grouped.items():
                ordered = [levels[level] for level in sorted(levels)]
                if not any(
                    float(row.get("bid_price") or 0.0)
                    or float(row.get("ask_price") or 0.0)
                    for row in ordered
                ):
                    # 开盘前/停牌：盘口为空，不返回全零伪盘口
                    continue
                result[code] = {
                    "bid_prices": [row.get("bid_price") for row in ordered],
                    "bid_volumes": [row.get("bid_volume") for row in ordered],
                    "ask_prices": [row.get("ask_price") for row in ordered],
                    "ask_volumes": [row.get("ask_volume") for row in ordered],
                    "timestamp": int(datetime.now(UTC).timestamp() * 1000),
                }
        return result

    # ------------------------------------------------------------------ 财务
    def get_financials(
        self,
        table: str,
        symbols: list[str],
        latest_only: bool = False,
    ) -> pl.DataFrame:
        statement = _STATEMENTS.get(str(table).strip().lower(), str(table))
        limit = 1 if latest_only else 100
        rows: list[dict[str, Any]] = []
        for chunk in _chunks(symbols, _MAX_BATCH_SYMBOLS):
            chunk_rows, failed = _run_parallel(
                chunk, lambda symbol: self._financial_for(symbol, statement, limit)
            )
            rows.extend(chunk_rows)
            if failed and len(failed) == len(chunk):
                raise _provider_error_class()(
                    f"axdata financial 全部失败：{', '.join(failed[:5])}"
                )
        if not rows:
            return pl.DataFrame()
        return pl.DataFrame(rows)

    def _financial_for(
        self, symbol: str, statement: str, limit: int
    ) -> list[dict[str, Any]]:
        client = get_client()
        code = _normalize_code(symbol)
        try:
            result = client.call(
                "stock_financial_report_sina",
                stock=code,
                symbol=statement,
                limit=limit,
                item_limit=2000,
            )
        except Exception as exc:
            logger.warning("financial 报表类型 %s 不被支持，降级全量：%s", statement, exc)
            result = client.call("stock_financial_report_sina", stock=code)
        return _records(result)

    # ------------------------------------------------------------------ 标的
    def get_instruments(self, asset_type: str = "stock") -> list[dict[str, Any]]:
        client = get_client()
        fields = ["instrument_id", "name", "exchange", "list_date", "market"]
        try:
            rows = _list_instruments_rows(client, fields)
        except Exception:
            rows = _list_instruments_rows(client, ["instrument_id", "name"])
        out: list[dict[str, Any]] = []
        for row in rows:
            code = row.get("instrument_id")
            if not code:
                continue
            listed = _to_date(row.get("list_date") or row.get("listing_date"))
            out.append(
                {
                    "symbol": code,
                    "name": row.get("name"),
                    "exchange": row.get("exchange") or _exchange_of(code),
                    "asset_type": asset_type,
                    "list_date": listed,
                    # 面板标的信息契约（缺失字段显式 None，避免整表补全警告）
                    "listing_date": listed,
                    "total_shares": None,
                    "float_shares": None,
                    "tick_size": None,
                    "status": None,
                }
            )
        return out

    # ------------------------------------------------------------------ 自检
    def test_dataset(
        self, dataset: str, symbols: list[str] | None = None
    ) -> dict[str, Any]:
        symbol_list = list(symbols or ["000001.SZ"])
        result: dict[str, Any] = {
            "provider": self.name,
            "dataset": dataset,
            "rows": 0,
            "columns": [],
            "preview": [],
        }
        try:
            if dataset == "realtime":
                frame_rows = self.get_realtime_symbols(symbol_list[:5]) or []
                frame = pl.DataFrame(frame_rows) if frame_rows else pl.DataFrame()
            elif dataset == "daily":
                frame = self.get_daily(symbol_list)
            elif dataset == "adj_factor":
                frame = self.get_adj_factors(symbol_list)
            elif dataset == "minute":
                frame = self.get_minute(symbol_list)
            elif dataset == "depth5":
                depth = self.get_depth_batch(symbol_list)
                frame = pl.DataFrame(
                    [{"symbol": s, **payload} for s, payload in depth.items()]
                )
            elif dataset == "financial":
                frame = self.get_financials("balance", symbol_list, latest_only=True)
            else:
                raise ValueError(f"不支持的数据集：{dataset}")
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
            return result
        result["rows"] = frame.height
        result["columns"] = frame.columns
        result["preview"] = frame.head(3).to_dicts() if frame.height else []
        return result


def check() -> tuple[bool, str]:
    """plugin.yaml 的 availability 检查：只判断 axdata 是否可导入。"""

    try:
        from axdata_core import request_interface  # noqa: F401
    except Exception:
        try:
            import axdata  # noqa: F401
        except Exception as exc:
            return False, (
                f"未安装 axdata_core / axdata（{type(exc).__name__}）。"
                "请把 axdata_core 包复制进面板的 _internal 目录，"
                "或在面板后端环境执行 pip install axdata 后重启。"
            )
        return True, "axdata SDK 可导入"
    return True, "axdata_core 可导入（进程内直连接口调度）"
