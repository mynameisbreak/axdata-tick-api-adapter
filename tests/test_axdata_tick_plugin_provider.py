"""axdata_tick 插件契约测试（全程离线，不依赖网络与真实 Key）。

覆盖面板插件文档要求的最小契约：
1. 字段映射与单位转换（change_pct 小数制、volume 手、amount 元）；
2. SDK 返回结构变体双兼容（pandas DataFrame / list[dict] / dict）；
3. 分页与批量上限（>100 只 symbol 分块，不重复请求）；
4. 软失败语义（realtime → []、realtime_symbols → None、全批失败抛错）；
5. 能力声明与 plugin.yaml 一致性；
6. 复权累积因子 → 除权事件还原；
7. 五档盘口组装；
8. test_dataset 自检结构。
"""

from __future__ import annotations

import importlib.util
import sys
import types
from datetime import date, datetime
from pathlib import Path

import polars as pl
import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = ROOT / "integrations" / "tick-panel" / "axdata_tick"


def _load_provider_module():
    provider_file = PLUGIN_DIR / "provider.py"
    spec = importlib.util.spec_from_file_location("axdata_tick_provider", provider_file)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def provider_mod():
    module = _load_provider_module()
    module._client_holder.clear()
    yield module
    module._client_holder.clear()


class FakeFrame:
    """模拟 pandas DataFrame 的最小 to_dict 面。"""

    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def to_dict(self, orient: str = "records"):  # noqa: ARG002
        return list(self._rows)

    def __len__(self) -> int:
        return len(self._rows)


class FakeClient:
    """记录调用次数的假 SDK 客户端。"""

    def __init__(
        self,
        *,
        payload: dict[str, object] | None = None,
        basics: list[dict] | None = None,
        adj: list[dict] | None = None,
        failures: tuple[str, ...] = (),
    ) -> None:
        self.payload = payload or {}
        self.basics = basics if basics is not None else []
        self.adj = adj if adj is not None else []
        self.failures = set(failures)
        self.calls: list[tuple[str, dict]] = []

    def call(self, interface: str, **params):
        self.calls.append((interface, params))
        if interface in self.failures:
            raise RuntimeError(f"{interface} unavailable")
        if interface == "stock_codes_tdx":
            # 通达信代码表：冻结宿主无本地仓时用它枚举全市场
            return FakeFrame(
                [
                    {
                        "instrument_id": row.get("instrument_id"),
                        "name": row.get("name"),
                    }
                    for row in self.basics
                ]
            )
        value = self.payload.get(interface)
        if value is None:
            return FakeFrame([])
        return value

    def stock_basic_exchange(self, fields=None, exchange=None):  # noqa: ARG002
        if "stock_basic_exchange" in self.failures:
            raise RuntimeError("stock list unavailable")
        return FakeFrame(self.basics)

    def adj_factor(self, ts_code=None, start=None, end=None):  # noqa: ARG002
        if "adj_factor" in self.failures:
            raise RuntimeError("adj_factor table missing")
        return FakeFrame(self.adj)


def _install(mod, client) -> None:
    mod._client_holder["client"] = client


def _daily_bars(count: int = 3) -> FakeFrame:
    return FakeFrame(
        [
            {
                "instrument_id": "600519.SH",
                "trade_time": f"2026-12-0{index + 1}T15:00:00+08:00",
                "open": 1480.0 + index,
                "high": 1495.0 + index,
                "low": 1470.0 + index,
                "close": 1485.0 + index,
                "volume": 39828.32,
                "amount": 5.897556e9,
            }
            for index in range(count)
        ]
    )


def _minute_bars() -> FakeFrame:
    return FakeFrame(
        [
            {
                "instrument_id": "600519.SH",
                "trade_time": "2026-12-03T14:59:00+08:00",
                "open": 1484.0,
                "high": 1485.0,
                "low": 1483.5,
                "close": 1485.0,
                "volume": 120.0,
                "amount": 17820000.0,
            },
            {
                "instrument_id": "600519.SH",
                "trade_time": "2026-12-03T15:00:00+08:00",
                "open": 1485.0,
                "high": 1485.0,
                "low": 1485.0,
                "close": 1485.0,
                "volume": 1895.0,
                "amount": 281407488.0,
            },
        ]
    )


class TestCapabilityDeclaration:
    def test_datasets_and_history_days(self, provider_mod) -> None:
        provider = provider_mod.Provider()
        assert provider.name == "axdata_tick"
        assert provider.builtin is False
        assert provider.minute_history_days >= 5
        for dataset in (
            "daily",
            "adj_factor",
            "minute",
            "realtime",
            "depth5",
            "financial",
        ):
            assert dataset in provider.config.datasets

    def test_plugin_yaml_matches_provider(self, provider_mod) -> None:
        import yaml

        manifest = yaml.safe_load(
            (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
        )
        assert manifest["name"] == provider_mod.Provider.name
        assert manifest["plugin_api_version"] == 1
        assert manifest["entry"] == "provider:Provider"
        assert manifest["runtime"] == "python"
        # TSP 的清单校验拒绝 ``api_key_env: null``（要求是文本），故该键整行省略
        assert manifest.get("api_key_env") is None
        provider = provider_mod.Provider()
        for dataset in manifest["datasets"]:
            assert dataset in provider.config.datasets

    def test_required_methods_present(self, provider_mod) -> None:
        provider = provider_mod.Provider()
        for method in (
            "close",
            "get_daily",
            "get_adj_factors",
            "get_minute",
            "get_intraday_batch",
            "get_realtime",
            "get_realtime_symbols",
            "get_realtime_indices",
            "get_depth_batch",
            "get_financials",
            "get_instruments",
            "test_dataset",
        ):
            assert callable(getattr(provider, method, None)), method


class TestCoreCaller:
    def test_prefers_axdata_core_over_sdk(self, provider_mod, monkeypatch) -> None:
        """冻结宿主没有 requests：应优先走 axdata_core.request_interface。"""

        called = {}

        def request_interface(interface, **kwargs):
            called["interface"] = interface
            called["kwargs"] = kwargs

            class Result:
                records = [{"trade_time": "2026-12-01T15:00:00+08:00", "close": 9.9}]

            return Result()

        module = types.ModuleType("axdata_core")
        module.request_interface = request_interface
        monkeypatch.setitem(sys.modules, "axdata_core", module)

        provider = provider_mod.Provider()
        frame = provider.get_daily(["600519.SH"])
        assert called["interface"] == "stock_kline_daily_tdx"
        assert frame["close"][0] == 9.9
        assert type(provider_mod._client_holder["client"]).__name__ == "_CoreCaller"

    def test_records_reads_source_result(self, provider_mod) -> None:
        class Result:
            records = [{"a": 1}, {"a": 2}]

        rows = provider_mod._records(Result())
        assert rows == [{"a": 1}, {"a": 2}]

    def test_query_shims_delegate_to_call(self, provider_mod, monkeypatch) -> None:
        """adj_factor / stock_basic_exchange 与 SDK 同名方法保持同形。"""

        seen: list[tuple[str, dict]] = []

        def request_interface(interface, **kwargs):
            seen.append((interface, kwargs))

            class Result:
                records = [{"instrument_id": "600519.SH"}]

            return Result()

        module = types.ModuleType("axdata_core")
        module.request_interface = request_interface
        monkeypatch.setitem(sys.modules, "axdata_core", module)

        caller = provider_mod._CoreCaller()
        caller.adj_factor(ts_code="600519.SH")
        assert seen[0][0] == "adj_factor"
        assert seen[0][1]["params"] == {"ts_code": "600519.SH"}

        caller.stock_basic_exchange(fields="instrument_id")
        assert seen[1][0] == "stock_basic_exchange"
        assert seen[1][1]["fields"] == ["instrument_id"]


class TestNameEnrichment:
    def test_realtime_rows_get_names_from_code_table(self, provider_mod) -> None:
        """通达信快照不带名称：回填后 rows 里应出现简称，且名称表只拉一次。"""

        codes = ["600519.SH"]
        snapshot = FakeFrame(
            [
                {
                    "instrument_id": "600519.SH",
                    "last_price": 1507.31,
                    "pre_close": 1485.0,
                    "open": 1489.88,
                    "high": 1508.66,
                    "low": 1472.8,
                    "volume": 18661,
                    "amount": 2.788e9,
                    "change_pct": 1.502357,
                    "change": 22.31,
                }
            ]
        )
        client = FakeClient(
            payload={"stock_realtime_snapshot_tdx": snapshot},
            basics=[{"instrument_id": "600519.SH", "name": "贵州茅台"}],
        )
        _install(provider_mod, client)
        provider_mod.reset_client()
        _install(provider_mod, client)

        rows = provider_mod.Provider().get_realtime_symbols(codes)
        assert rows and rows[0]["name"] == "贵州茅台"

        provider_mod.Provider().get_realtime_symbols(codes)
        code_calls = [
            name for name, _ in client.calls if name == "stock_codes_tdx"
        ]
        assert len(code_calls) == 1  # 第二次命中 TTL 缓存

    def test_missing_name_stays_none(self, provider_mod) -> None:
        provider_mod.reset_client()
        snapshot = FakeFrame(
            [
                {
                    "instrument_id": "000001.SZ",
                    "last_price": 10.1,
                    "pre_close": 10.0,
                    "open": 10.0,
                    "high": 10.2,
                    "low": 9.9,
                    "volume": 100,
                }
            ]
        )
        client = FakeClient(
            payload={"stock_realtime_snapshot_tdx": snapshot}, basics=[]
        )
        _install(provider_mod, client)
        rows = provider_mod.Provider().get_realtime_symbols(["000001.SZ"])
        assert rows and rows[0]["name"] is None


class TestDailyMapping:
    def test_columns_and_units(self, provider_mod) -> None:
        client = FakeClient(payload={"stock_kline_daily_tdx": _daily_bars()})
        _install(provider_mod, client)
        frame = provider_mod.Provider().get_daily(["600519.SH"])

        assert frame.columns == [
            "symbol",
            "date",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "amount",
        ]
        assert frame.schema["date"] == pl.Date
        # volume 保持「手」，amount 保持「元」（不做千元换算）
        assert frame["volume"][0] == pytest.approx(39828.32)
        assert frame["amount"][0] == pytest.approx(5.897556e9)
        assert frame["symbol"][0] == "600519.SH"
        assert frame["date"][0] == date(2026, 12, 1)

    def test_time_filter_and_bare_symbol(self, provider_mod) -> None:
        client = FakeClient(payload={"stock_kline_daily_tdx": _daily_bars()})
        _install(provider_mod, client)
        frame = provider_mod.Provider().get_daily(
            ["600519"],
            start_time=datetime(2026, 12, 2),
            end_time=datetime(2026, 12, 3, 23, 59),
        )

        assert frame.height == 2
        assert frame["symbol"][0] == "600519.SH"
        assert client.calls[0][1]["adjust"] == "none"

    def test_structure_variants(self, provider_mod) -> None:
        for payload in (
            FakeFrame([{"trade_time": "2026-12-01T15:00:00+08:00", "close": 1485.0}]),
            [{"trade_time": "2026-12-01T15:00:00+08:00", "close": 1485.0}],
            {"trade_time": "2026-12-01T15:00:00+08:00", "close": 1485.0},
        ):
            client = FakeClient(payload={"stock_kline_daily_tdx": payload})
            _install(provider_mod, client)
            frame = provider_mod.Provider().get_daily(["600519.SH"])
            assert frame.height == 1
            assert frame["close"][0] == 1485.0


class TestChunkCallback:
    def test_two_arg_callback_receives_done_and_total(self, provider_mod) -> None:
        """面板的 on_chunk_done 是 (done, total)：必须按两参调用，否则日常同步会崩。"""

        frame = FakeFrame(
            [
                {
                    "instrument_id": "600519.SH",
                    "trade_time": "2026-01-05T00:00:00+08:00",
                    "open": 1,
                    "high": 2,
                    "low": 1,
                    "close": 2,
                    "volume": 10,
                    "amount": 1000,
                }
            ]
        )
        client = FakeClient(payload={"stock_kline_daily_tdx": frame})
        _install(provider_mod, client)
        calls: list[tuple[int, int]] = []

        provider_mod.Provider().get_daily(
            ["600519.SH", "000001.SZ"],
            on_chunk_done=lambda done, total: calls.append((done, total)),
        )

        assert calls == [(2, 2)]

    def test_single_arg_callback_still_works(self, provider_mod) -> None:
        frame = FakeFrame(
            [
                {
                    "instrument_id": "600519.SH",
                    "trade_time": "2026-01-05T00:00:00+08:00",
                    "open": 1,
                    "high": 2,
                    "low": 1,
                    "close": 2,
                    "volume": 10,
                    "amount": 1000,
                }
            ]
        )
        client = FakeClient(payload={"stock_kline_daily_tdx": frame})
        _install(provider_mod, client)
        seen: list[int] = []
        provider_mod.Provider().get_daily(
            ["600519.SH"], on_chunk_done=seen.append
        )
        assert seen == [1]


class TestRealtimeMapping:
    def test_change_pct_is_decimal(self, provider_mod) -> None:
        snapshot = FakeFrame(
            [
                {
                    "instrument_id": "000001.SZ",
                    "last_price": 10.14,
                    "pre_close": 10.28,
                    "open": 10.13,
                    "high": 10.2,
                    "low": 10.08,
                    "volume": 1000,
                    "amount": 1014000.0,
                    "change_pct": -1.361868,
                    "change": -0.14,
                    "amplitude_pct": 1.167315,
                    "short_turnover": 0.08,
                }
            ]
        )
        client = FakeClient(payload={"stock_realtime_snapshot_tdx": snapshot})
        _install(provider_mod, client)

        rows = provider_mod.Provider().get_realtime_symbols(["000001.SZ"])
        assert rows is not None and len(rows) == 1
        row = rows[0]
        assert row["symbol"] == "000001.SZ"
        assert row["change_pct"] == pytest.approx(-0.01361868, abs=1e-8)
        assert row["change_amount"] == pytest.approx(-0.14)
        assert row["volume"] == 1000
        assert row["amount"] == pytest.approx(1014000.0)
        assert row["turnover_rate"] == pytest.approx(0.0008)
        assert isinstance(row["timestamp"], int)
        assert set(row) >= {
            "symbol",
            "last_price",
            "prev_close",
            "open",
            "high",
            "low",
            "volume",
            "amount",
            "change_pct",
            "change_amount",
            "timestamp",
        }

    def test_full_market_batches(self, provider_mod) -> None:
        basics = [{"instrument_id": f"00000{index}.SZ"} for index in range(1, 6)]
        snapshot = FakeFrame(
            [
                {
                    "instrument_id": "000002.SZ",
                    "last_price": 10.0,
                    "pre_close": 10.0,
                    "open": 10.0,
                    "high": 10.1,
                    "low": 9.9,
                    "volume": 100,
                    "amount": 100000.0,
                    "change_pct": 1.0,
                    "change": 0.1,
                }
            ]
        )
        client = FakeClient(
            payload={"stock_realtime_snapshot_tdx": snapshot}, basics=basics
        )
        _install(provider_mod, client)

        rows = provider_mod.Provider().get_realtime()
        assert rows
        assert all(row["change_pct"] == pytest.approx(0.01) for row in rows)
        sent = [
            params["code"]
            for interface, params in client.calls
            if interface == "stock_realtime_snapshot_tdx"
        ]
        assert len(sent) == 1  # 5 只 symbol 合并为一次批量快照请求

    def test_large_symbol_list_is_chunked(self, provider_mod) -> None:
        symbols = [f"{index:06d}.SZ" for index in range(120)]
        client = FakeClient(payload={"stock_realtime_snapshot_tdx": FakeFrame([])})
        _install(provider_mod, client)

        provider_mod.Provider().get_realtime_symbols(symbols)
        snapshots = [
            params for interface, params in client.calls
            if interface == "stock_realtime_snapshot_tdx"
        ]
        assert len(snapshots) == 2  # 100 + 20

    def test_soft_failure_shapes(self, provider_mod) -> None:
        client = FakeClient(failures=("stock_basic_exchange",))
        _install(provider_mod, client)
        assert provider_mod.Provider().get_realtime() == []

        client = FakeClient(
            failures=("stock_realtime_snapshot_tdx", "index_realtime_snapshot_tdx")
        )
        _install(provider_mod, client)
        assert provider_mod.Provider().get_realtime_symbols(["000001.SZ"]) is None
        assert provider_mod.Provider().get_realtime_indices(["000001.SH"]) is None

    def test_preopen_zero_quote_dropped(self, provider_mod) -> None:
        """开盘前 last_price=0 时 change_pct 会被算成 -100%，必须丢弃。"""

        payload = FakeFrame(
            [
                {
                    "instrument_id": "000001.SZ",
                    "last_price": 0.0,
                    "pre_close": 12.1,
                    "open": 0.0,
                    "high": 0.0,
                    "low": 0.0,
                    "volume": 0,
                    "amount": 0.0,
                    "change_pct": -100.0,
                    "change": -12.1,
                }
            ]
        )
        client = FakeClient(payload={"stock_realtime_snapshot_tdx": payload})
        _install(provider_mod, client)

        assert provider_mod.Provider().get_realtime_symbols(["000001.SZ"]) == []
        assert provider_mod.Provider().get_realtime() == []

    def test_index_snapshot_decimal(self, provider_mod) -> None:
        payload = FakeFrame(
            [
                {
                    "instrument_id": "000001.SH",
                    "last_price": 3664.0,
                    "pre_close": 3664.02,
                    "change_pct": -0.000546,
                    "volume": 0,
                    "amount": 0.0,
                }
            ]
        )
        client = FakeClient(payload={"index_realtime_snapshot_tdx": payload})
        _install(provider_mod, client)
        rows = provider_mod.Provider().get_realtime_indices(["000001.SH"])
        assert rows is not None
        assert rows[0]["change_pct"] == pytest.approx(-0.00000546, abs=1e-10)


class TestMinuteMapping:
    def test_datetime_naive_and_units(self, provider_mod) -> None:
        client = FakeClient(payload={"stock_kline_minute_tdx": _minute_bars()})
        _install(provider_mod, client)
        frame = provider_mod.Provider().get_minute(["600519.SH"])

        assert frame.height == 2
        assert frame["datetime"][0] == datetime(2026, 12, 3, 14, 59)
        assert frame["datetime"][0].tzinfo is None
        assert frame["volume"][1] == pytest.approx(1895.0)
        assert frame["amount"][1] == pytest.approx(281407488.0)

    def test_freq_normalized(self, provider_mod) -> None:
        client = FakeClient(payload={"stock_kline_minute_tdx": _minute_bars()})
        _install(provider_mod, client)
        provider_mod.Provider().get_minute(["600519.SH"], freq="15m")
        assert client.calls[0][1]["period"] == "15m"

        client = FakeClient(payload={"stock_kline_minute_tdx": _minute_bars()})
        _install(provider_mod, client)
        provider_mod.Provider().get_minute(["600519.SH"], freq="3m")
        assert client.calls[0][1]["period"] == "1m"

    def test_intraday_batch_keeps_last_day(self, provider_mod) -> None:
        client = FakeClient(payload={"stock_kline_minute_tdx": _minute_bars()})
        _install(provider_mod, client)
        frame = provider_mod.Provider().get_intraday_batch(["600519.SH"], count=1)
        assert frame.height == 1
        assert frame["datetime"][0] == datetime(2026, 12, 3, 15, 0)

    def test_all_failed_raises(self, provider_mod) -> None:
        client = FakeClient(failures=("stock_kline_minute_tdx",))
        _install(provider_mod, client)
        with pytest.raises(Exception) as excinfo:
            provider_mod.Provider().get_minute(["600519.SH"])
        assert "全部失败" in str(excinfo.value)


class TestAdjFactors:
    def test_cumulative_factor_to_event(self, provider_mod) -> None:
        adj = [
            {"ts_code": "600519.SH", "trade_date": "20260104", "adj_factor": 1.0},
            {"ts_code": "600519.SH", "trade_date": "20260105", "adj_factor": 1.0},
            {"ts_code": "600519.SH", "trade_date": "20260106", "adj_factor": 2.0},
        ]
        client = FakeClient(adj=adj)
        _install(provider_mod, client)
        frame = provider_mod.Provider().get_adj_factors(["600519.SH"])

        assert frame.columns == ["symbol", "trade_date", "ex_factor"]
        assert frame.height == 1
        assert frame["trade_date"][0] == date(2026, 1, 6)
        assert frame["ex_factor"][0] == pytest.approx(0.5)

    def test_missing_table_returns_empty(self, provider_mod) -> None:
        client = FakeClient(failures=("adj_factor",))
        _install(provider_mod, client)
        frame = provider_mod.Provider().get_adj_factors(["600519.SH"])
        assert frame.height == 0
        assert frame.columns == ["symbol", "trade_date", "ex_factor"]


class TestDepth5:
    def test_empty_book_skipped(self, provider_mod) -> None:
        payload = FakeFrame(
            [
                {
                    "instrument_id": "600519.SH",
                    "level": level,
                    "bid_price": 0.0,
                    "bid_volume": 0,
                    "ask_price": 0.0,
                    "ask_volume": 0,
                }
                for level in (1, 2, 3, 4, 5)
            ]
        )
        client = FakeClient(payload={"stock_order_book_tdx": payload})
        _install(provider_mod, client)
        assert provider_mod.Provider().get_depth_batch(["600519.SH"]) == {}

    def test_five_levels_assembled(self, provider_mod) -> None:
        payload = FakeFrame(
            [
                {
                    "instrument_id": "600519.SH",
                    "level": level,
                    "bid_price": 1480.0 - level,
                    "bid_volume": 100 * level,
                    "ask_price": 1481.0 + level,
                    "ask_volume": 200 * level,
                }
                for level in (1, 2, 3, 4, 5)
            ]
        )
        client = FakeClient(payload={"stock_order_book_tdx": payload})
        _install(provider_mod, client)

        depth = provider_mod.Provider().get_depth_batch(["600519.SH"])
        book = depth["600519.SH"]
        assert len(book["bid_prices"]) == 5
        assert len(book["ask_volumes"]) == 5
        assert book["bid_prices"][0] == pytest.approx(1479.0)
        assert book["bid_volumes"][4] == 500
        assert isinstance(book["timestamp"], int)


class TestFinancials:
    def test_statement_alias_and_limit(self, provider_mod) -> None:
        payload = FakeFrame(
            [
                {
                    "instrument_id": "600600.SH",
                    "report_date": "20260331",
                    "item_name": "流动资产",
                    "item_value": None,
                    "report_type": "合并期末",
                }
            ]
        )
        client = FakeClient(payload={"stock_financial_report_sina": payload})
        _install(provider_mod, client)
        frame = provider_mod.Provider().get_financials(
            "balance", ["600600.SH"], latest_only=True
        )
        assert frame.height == 1
        params = client.calls[0][1]
        assert params["symbol"] == "资产负债表"
        assert params["limit"] == 1
        assert frame["item_name"][0] == "流动资产"


class TestInstrumentsAndSelfCheck:
    def test_instruments_shape(self, provider_mod) -> None:
        basics = [
            {"instrument_id": "000001.SZ", "name": "平安银行", "exchange": "SZSE"},
            {"instrument_id": "600519.SH", "name": "贵州茅台"},
        ]
        client = FakeClient(basics=basics)
        _install(provider_mod, client)
        items = provider_mod.Provider().get_instruments()

        assert [item["symbol"] for item in items] == ["000001.SZ", "600519.SH"]
        assert items[0]["exchange"] == "SZSE"
        assert items[1]["exchange"] == "SSE"

    def test_test_dataset_ok_and_error(self, provider_mod) -> None:
        client = FakeClient(payload={"stock_kline_daily_tdx": _daily_bars()})
        _install(provider_mod, client)
        result = provider_mod.Provider().test_dataset("daily")
        assert result["provider"] == "axdata_tick"
        assert result["rows"] == 3
        assert "date" in result["columns"]
        assert result["preview"]

        client = FakeClient(failures=("stock_kline_daily_tdx",))
        _install(provider_mod, client)
        result = provider_mod.Provider().test_dataset("daily")
        assert result["rows"] == 0
        assert "error" in result
