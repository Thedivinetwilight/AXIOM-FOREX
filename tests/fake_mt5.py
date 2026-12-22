"""A fake ``MetaTrader5`` module.

No test in this repository may reach a real terminal, a real account, or the
installed package: every MT5 test builds :class:`FakeMT5` and injects it.  The
fake mirrors the official API's shapes (namedtuple-style results, ``None`` +
``last_error()`` on failure, retcodes) closely enough that the adapter's real
code paths run unchanged.

It also records everything the adapter did, which is how the tests prove the
safety properties: ``initialize_calls``, ``send_requests``, and the repository
state *observed at the instant* ``order_send`` was called.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Sequence


def _ns(**fields: Any) -> SimpleNamespace:
    return SimpleNamespace(**fields)


def _epoch(value: Any) -> float | None:
    """Fake MT5's UTC epoch conversion, including aware shifted timestamps."""

    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            value = value.replace(tzinfo=timezone.utc)
        else:
            value = value.astimezone(timezone.utc)
        return value.timestamp()
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


DEFAULT_SYMBOL = {
    "name": "EURUSD.pro",
    "description": "Euro vs US Dollar",
    "digits": 5,
    "point": 0.00001,
    "trade_contract_size": 100000.0,
    "volume_min": 0.01,
    "volume_max": 100.0,
    "volume_step": 0.01,
    "currency_base": "EUR",
    "currency_profit": "USD",
    "currency_margin": "EUR",
    "trade_mode": 4,
    "filling_mode": 1,
    "spread": 12,
    "trade_stops_level": 0,
    "trade_freeze_level": 0,
    "bid": 1.10000,
    "ask": 1.10020,
    "time": 1_772_000_000,
}


class FakeMT5:
    """Scriptable stand-in for the official MetaTrader5 module."""

    __version__ = "5.0.45"
    TIMEFRAME_M1 = 1
    TIMEFRAME_H1 = 16385
    COPY_TICKS_ALL = 0
    COPY_TICKS_INFO = 1
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    POSITION_TYPE_BUY = 0
    TRADE_RETCODE_DONE = 10009
    TRADE_RETCODE_REJECT = 10006
    TRADE_RETCODE_NO_CHANGES = 10025
    POSITION_TYPE_SELL = 1

    def __init__(
        self,
        *,
        account_login: int = 55500123,
        account_server: str = "Broker-Demo",
        currency: str = "USD",
        currency_digits: int = 2,
        leverage: int = 100,
        margin_mode: int = 2,  # RETAIL_HEDGING
        trade_allowed: bool = True,
        terminal_connected: bool = True,
        balance: float = 10_000.0,
        equity: float = 10_000.0,
        margin: float = 0.0,
        margin_free: float = 10_000.0,
        trade_mode: int = 0,  # DEMO
        symbols: Mapping[str, Mapping[str, Any]] | None = None,
        default_symbol: bool = True,
        ticks: Sequence[Mapping[str, Any]] | None = None,
        rates: Sequence[Mapping[str, Any]] | None = None,
        positions: Sequence[Mapping[str, Any]] | None = None,
        orders: Sequence[Mapping[str, Any]] | None = None,
        history_orders: Sequence[Mapping[str, Any]] | None = None,
        history_deals: Sequence[Mapping[str, Any]] | None = None,
        #: The process this terminal models, as the official ``terminal_info``
        #: reports it: the folder it runs from and its own process id.  Tests
        #: that choose among several running terminals set these so a session's
        #: answer can be compared with the choice.
        terminal_path: str = "C:/Terminal/terminal64.exe",
        terminal_pid: int = 4200,
        #: Explicit fixture evidence only.  The official MT5 module does not
        #: provide this field; tests can set it to None to prove fail-closed
        #: handling of an ambiguous timestamp domain.
        timestamp_basis: str | None = None,
        broker_offset_seconds: int = 0,
        stale_ticks: bool = False,
    ):
        self.account_login = account_login
        self.account_server = account_server
        self.currency = currency
        self.currency_digits = currency_digits
        self.leverage = leverage
        self.margin_mode = margin_mode
        self.trade_allowed = trade_allowed
        self.terminal_connected = terminal_connected
        self.balance = balance
        self.equity = equity
        self.margin = margin
        self.margin_free = margin_free
        self.trade_mode = trade_mode
        self.symbols: dict[str, dict[str, Any]] = {}
        if default_symbol:
            self.symbols["EURUSD.pro"] = dict(DEFAULT_SYMBOL)
        for name, override in (symbols or {}).items():
            # ``default_symbol=False`` means a completely explicit symbol
            # record.  An explicitly CFD/precious-metals override is standalone
            # too: inheriting EUR/USD legs would be a false FX specification.
            calculation = str(
                override.get("trade_calc_mode", override.get("calculation", ""))
            ).strip().upper()
            sector = str(
                override.get(
                    "sector_name",
                    override.get("sector", override.get("category", "")),
                )
            ).strip().upper()
            cfd_override = calculation in {
                "2", "3", "4", "CFD", "CFDINDEX", "CFD_INDEX",
                "CFDLEVERAGE", "CFD_LEVERAGE", "SYMBOL_CALC_MODE_CFD",
                "SYMBOL_CALC_MODE_CFDINDEX", "SYMBOL_CALC_MODE_CFDLEVERAGE",
            } or sector == "PRECIOUS METALS"
            base = dict(DEFAULT_SYMBOL) if default_symbol and not cfd_override else {}
            base.update(override)
            base["name"] = name
            self.symbols[name] = base
        self.ticks = [dict(item) for item in (ticks or [])]
        self.rates = [dict(item) for item in (rates or [])]
        #: Read-only history calls are recorded so importer tests can prove the
        #: exact symbol/window and that no lifecycle or order route was used.
        self.tick_history_calls: list[tuple[Any, ...]] = []
        self.symbol_info_tick_calls: list[str] = []
        self.rate_history_calls: list[tuple[Any, ...]] = []
        self.positions = [dict(item) for item in (positions or [])]
        #: Pending broker orders, distinct from order/deal history. Tests use
        #: these to prove AXIOM refuses unsafe actions rather than cancelling them.
        self.orders = [dict(item) for item in (orders or [])]
        self.history_orders = [dict(item) for item in (history_orders or [])]
        self.history_deals = [dict(item) for item in (history_deals or [])]
        self.history_deals_ticket_calls: list[int] = []
        self.terminal_path = str(terminal_path)
        self.terminal_pid = int(terminal_pid)
        # No implicit timestamp declaration: the official module does not
        # provide one. Tests requiring explicit UTC evidence must opt in.
        if timestamp_basis is not None:
            self.timestamp_basis = timestamp_basis
        self.broker_offset_seconds = int(broker_offset_seconds)
        self.stale_ticks = bool(stale_ticks)

        # -- scripted behaviour -----------------------------------------
        self.initialize_result = True
        self.initialize_calls: list[tuple[str, dict[str, Any]]] = []
        self.login_calls: list[dict[str, Any]] = []
        #: Any unexpected authentication call is recorded for safety assertions.
        #: This fixture never changes the terminal's existing signed-in identity.
        self.shutdown_calls = 0
        self.send_requests: list[dict[str, Any]] = []
        #: Each entry is a result dict, ``None`` (module returns None), or a
        #: callable receiving the request.
        self.send_script: list[Any] = []
        #: SL/TP actions have their own script because they do not fill volume.
        self.protection_script: list[Any] = []
        self.default_protection_result: Any = {
            "retcode": self.TRADE_RETCODE_DONE,
            "order": 0,
            "deal": 0,
            "volume": 0.0,
            "comment": "protection updated",
            "request_id": 1,
            "retcode_external": 0,
        }
        self.protection_requests: list[dict[str, Any]] = []
        self.mirror_protection_modifications = True
        self.fail_positions_get = False
        self.fail_orders_get = False
        self.default_send_result: Any = {
            "retcode": 10009,
            "order": 7001,
            "deal": 8001,
            "volume": None,  # filled in from the request
            "price": None,
            "bid": 1.1,
            "ask": 1.1002,
            "comment": "done",
            "request_id": 1,
            "retcode_external": 0,
        }
        self.check_result: dict[str, Any] | None = {
            "retcode": 0,
            "comment": "ok",
            "margin": 100.0,
        }
        #: Every request passed to ``order_check``.  This lets selection tests
        #: prove an unsafe process binding is refused before either broker order
        #: boundary is reached.
        self.check_requests: list[dict[str, Any]] = []
        self.history_available = True
        self.last_error_value = (0, "ok")
        self.fail_symbols_get = False
        #: Real ``symbols_get`` returns complete records; a wrapper in the wild may
        #: return bare names, which is what this switch models.
        self.symbols_get_names_only = False
        #: Every ``symbol_select`` call, so a test can prove reading a specification
        #: never writes to the operator's Market Watch.
        self.symbol_select_calls: list[tuple[str, bool]] = []
        self.fail_ticks = False
        self.fail_ticks_from = False
        self.copy_ticks_from_calls: list[tuple[Any, ...]] = []
        self.fail_history = False
        self.history_orders_calls: list[tuple[Any, ...]] = []
        self.history_deals_calls: list[tuple[Any, ...]] = []
        #: Called with the request inside ``order_send`` before answering.
        self.on_send: Callable[[Mapping[str, Any]], None] | None = None
        #: When true (the default), an accepted entry deal is mirrored into
        #: ``positions_get`` exactly as the request described it -- including the
        #: stop loss, so a caller that verifies the broker's echo has something
        #: real to verify.  Set it false to model a broker that reports positions
        #: it does not show (the unprotected case).
        self.mirror_sent_orders = True
        #: When false, an entry is mirrored *without* its requested stop loss --
        #: the broker accepted the order and silently ignored ``sl``.
        self.mirror_stop = True

    # -- session --------------------------------------------------------

    def initialize(self, path: str, **kwargs: Any) -> bool:
        self.initialize_calls.append((path, dict(kwargs)))
        return self.initialize_result

    def login(
        self,
        login: int,
        password: str | None = None,
        server: str | None = None,
        timeout: int | None = None,
    ) -> bool:
        # Deliberately never record the password. The method exists only as a
        # tripwire for tests proving AXIOM never asks the terminal to sign in.
        self.login_calls.append({"login": login, "server": server, "timeout": timeout})
        return False

    def shutdown(self) -> None:
        self.shutdown_calls += 1

    def last_error(self) -> tuple[int, str]:
        return self.last_error_value

    def terminal_info(self):
        return _ns(
            community_account=False,
            community_connection=False,
            connected=self.terminal_connected,
            dlls_allowed=False,
            trade_allowed=self.trade_allowed,
            tradeapi_disabled=False,
            build=4800,
            company="Broker Ltd",
            name="MetaTrader 5",
            path=self.terminal_path,
            process_id=self.terminal_pid,
        )

    def account_info(self):
        return _ns(
            login=self.account_login,
            trade_mode=self.trade_mode,
            leverage=self.leverage,
            limit_orders=200,
            margin_so_mode=0,
            trade_allowed=self.trade_allowed,
            trade_expert=True,
            margin_mode=self.margin_mode,
            currency_digits=self.currency_digits,
            fifo_close=False,
            balance=self.balance,
            credit=0.0,
            profit=0.0,
            equity=self.equity,
            margin=self.margin,
            margin_free=self.margin_free,
            margin_level=0.0,
            margin_so_call=50.0,
            margin_so_so=30.0,
            name="Operator Account",
            server=self.account_server,
            currency=self.currency,
            company="Broker Ltd",
        )

    # -- symbols --------------------------------------------------------

    def symbols_get(self, group: str | None = None):
        if self.fail_symbols_get:
            self.last_error_value = (1, "symbols unavailable")
            return None
        if self.symbols_get_names_only:
            return tuple(_ns(name=name) for name in sorted(self.symbols))
        # The official integration returns each symbol's whole record here.
        return tuple(_ns(**self.symbols[name]) for name in sorted(self.symbols))

    def symbol_select(self, symbol: str, enable: bool = True) -> bool:
        self.symbol_select_calls.append((symbol, bool(enable)))
        return symbol in self.symbols

    def symbol_info(self, symbol: str):
        entry = self.symbols.get(symbol)
        if entry is None:
            self.last_error_value = (4301, "unknown symbol")
            return None
        values = dict(entry)
        if "time_basis" not in values and hasattr(self, "timestamp_basis"):
            values["time_basis"] = self.timestamp_basis
        return _ns(**values)

    def symbol_info_tick(self, symbol: str):
        self.symbol_info_tick_calls.append(symbol)
        entry = self.symbols.get(symbol)
        if entry is None:
            return None
        source_time = _epoch(entry["time"])
        shifted_time = (
            entry["time"]
            if source_time is None
            else int(source_time + self.broker_offset_seconds - (600 if self.stale_ticks else 0))
        )
        values = {
            "time": shifted_time,
            "bid": entry["bid"],
            "ask": entry["ask"],
            "last": entry["bid"],
            "volume": 1,
            "time_msc": int((source_time + self.broker_offset_seconds - (600 if self.stale_ticks else 0) if source_time is not None else 0) * 1000),
            "flags": 6,
            "volume_real": 1.0,
        }
        if "time_basis" in entry:
            values["time_basis"] = entry["time_basis"]
        elif hasattr(self, "timestamp_basis"):
            values["time_basis"] = self.timestamp_basis
        return _ns(**values)

    def copy_ticks_from(self, symbol: str, date_from, count: int, flags):
        """Official-style copy API: fixture timestamps are returned in UTC."""
        self.copy_ticks_from_calls.append((symbol, date_from, count, flags))
        if self.fail_ticks_from:
            self.last_error_value = (4401, "tick copy unavailable")
            return None
        rows = [
            dict(item)
            for item in self.ticks
            if str(item.get("symbol", symbol)) == symbol
            and (_epoch(item.get("time")) or 0) >= date_from.timestamp()
        ]
        if not rows:
            info = self.symbols.get(symbol)
            if info is None:
                return ()
            stamp = _epoch(info.get("time"))
            if stamp is None:
                return ()
            rows = [{
                "time": int(stamp - (600 if self.stale_ticks else 0)),
                "bid": info.get("bid"),
                "ask": info.get("ask"),
                "last": info.get("bid"),
                "volume": 1,
                "volume_real": 1.0,
            }]
        rows.sort(key=lambda item: _epoch(item.get("time")) or 0)
        if hasattr(self, "timestamp_basis"):
            for row in rows:
                row.setdefault("time_basis", self.timestamp_basis)
        return tuple(_ns(**row) for row in rows[:max(0, int(count))])

    def copy_ticks_range(self, symbol: str, start, end, flags):
        self.tick_history_calls.append((symbol, start, end, flags))
        if self.fail_ticks:
            self.last_error_value = (4401, "history unavailable")
            return None
        rows = []
        for item in self.ticks:
            if str(item.get("symbol", symbol)) != symbol:
                continue
            seconds = _epoch(item.get("time"))
            if seconds is None or int(start.timestamp()) <= seconds < int(end.timestamp()):
                rows.append(_ns(**item))
        return rows

    def copy_rates_range(self, symbol: str, timeframe, start, end):
        self.rate_history_calls.append((symbol, timeframe, start, end))
        rows = []
        for item in self.rates:
            if str(item.get("symbol", symbol)) != symbol:
                continue
            if str(item.get("timeframe", timeframe)) not in {str(timeframe), "1m"}:
                continue
            seconds = _epoch(item.get("time"))
            if seconds is None or int(start.timestamp()) <= seconds < int(end.timestamp()):
                rows.append(_ns(**item))
        return rows

    # -- orders ---------------------------------------------------------

    def order_calc_margin(self, action, symbol, volume, price):
        entry = self.symbols.get(symbol)
        if entry is None:
            return None
        contract = float(entry["trade_contract_size"])
        return float(volume) * float(price) * contract / float(self.leverage)

    def order_calc_profit(self, action, symbol, volume, price_open, price_close):
        entry = self.symbols.get(symbol)
        contract = float(entry["trade_contract_size"])
        direction = 1 if int(action) == self.ORDER_TYPE_BUY else -1
        return (float(price_close) - float(price_open)) * float(volume) * contract * direction

    def order_check(self, request: Mapping[str, Any]):
        self.check_requests.append(dict(request))
        if self.check_result is None:
            self.last_error_value = (4756, "check failed")
            return None
        return _ns(**self.check_result)

    def order_send(self, request: Mapping[str, Any]):
        copied = dict(request)
        self.send_requests.append(copied)
        is_protection = copied.get("action") == self.TRADE_ACTION_SLTP
        if is_protection:
            self.protection_requests.append(copied)
        if self.on_send is not None:
            self.on_send(request)
        if is_protection:
            scripted = (
                self.protection_script.pop(0)
                if self.protection_script
                else self.default_protection_result
            )
        else:
            scripted = self.send_script.pop(0) if self.send_script else self.default_send_result
        if callable(scripted):
            scripted = scripted(request)
        if scripted == "raise":
            raise RuntimeError("terminal disconnected")
        if scripted is None:
            return None
        result = dict(scripted)
        result.setdefault("request_id", 1)
        result.setdefault("comment", "")
        if not is_protection and result.get("retcode") in (10008, 10009, 10010) and result.get("volume") is None:
            result["volume"] = request.get("volume", 0.0)
        if result.get("price") is None and "price" in request:
            result["price"] = request["price"]
        if is_protection:
            if (
                self.mirror_protection_modifications
                and result.get("retcode") in (self.TRADE_RETCODE_DONE, self.TRADE_RETCODE_NO_CHANGES)
            ):
                self._mirror_protection(copied)
        elif self.mirror_sent_orders and result.get("retcode") in (10008, 10009, 10010):
            self._mirror_entry(request, result)
            deal_ticket = int(result.get("deal") or 0)
            if deal_ticket and not any(int(row.get("ticket", 0) or 0) == deal_ticket for row in self.history_deals):
                stamp = self.symbols.get(str(request.get("symbol", "")), {}).get("time")
                deal = make_history_deal(
                    ticket=deal_ticket,
                    order=int(result.get("order") or 0),
                    position_id=int(result.get("position") or result.get("order") or 0),
                    symbol=str(request.get("symbol", "")),
                    side="BUY" if int(request.get("type", 0)) == self.ORDER_TYPE_BUY else "SELL",
                    entry=0,
                    volume=float(result.get("volume") or request.get("volume") or 0),
                    price=float(result.get("price") or request.get("price") or 0),
                    magic=int(request.get("magic") or 0),
                    comment=str(request.get("comment", "")),
                    time=stamp,
                )
                deal.update({"profit": 0.0, "swap": 0.0, "commission": 0.0})
                self.history_deals.append(deal)
        return _ns(**result)

    def _mirror_protection(self, request: Mapping[str, Any]) -> None:
        ticket = request.get("position")
        symbol = str(request.get("symbol") or "")
        matches = [
            row for row in self.positions
            if int(row.get("ticket", 0) or 0) == int(ticket or 0)
            and str(row.get("symbol") or "") == symbol
        ]
        if len(matches) != 1:
            return
        matches[0]["sl"] = float(request.get("sl", 0.0) or 0.0)
        matches[0]["tp"] = float(request.get("tp", 0.0) or 0.0)

    def _mirror_entry(self, request: Mapping[str, Any], result: Mapping[str, Any]) -> None:
        """Record the position an accepted entry deal would create.

        A close (``position`` set) removes nothing here on purpose: modelling
        settlement is the repository's job, and the fake only answers what the
        broker would answer about *this* request.  A caller that wants a closing
        broker position must say so with ``positions=``.
        """

        if request.get("action") != 1 or "position" in request:
            return
        symbol = str(request.get("symbol", ""))
        if not symbol:
            return
        self.positions.append(
            {
                "ticket": int(result.get("order") or 0),
                "symbol": symbol,
                "type": int(request.get("type", 0)),
                "volume": float(result.get("volume") or request.get("volume") or 0.0),
                "price_open": float(result.get("price") or request.get("price") or 0.0),
                "price_current": float(result.get("price") or request.get("price") or 0.0),
                "sl": float(request.get("sl") or 0.0) if self.mirror_stop else 0.0,
                "tp": float(request.get("tp") or 0.0),
                "swap": 0.0,
                "profit": 0.0,
                "magic": int(request.get("magic", 0) or 0),
                "comment": str(request.get("comment", "") or ""),
                "identifier": int(result.get("order") or 0),
                "time": 1_772_000_000,
            }
        )

    def positions_get(self, *, symbol: str | None = None, ticket: int | None = None):
        if self.fail_positions_get:
            self.last_error_value = (4401, "positions unavailable")
            return None
        rows = []
        for item in self.positions:
            if symbol is not None and item.get("symbol") != symbol:
                continue
            if ticket is not None and int(item.get("ticket", 0)) != int(ticket):
                continue
            rows.append(_ns(**item))
        return tuple(rows)

    def orders_get(self, **kwargs: Any):
        if self.fail_orders_get:
            self.last_error_value = (4401, "orders unavailable")
            return None
        return tuple(_ns(**item) for item in self.orders)

    # -- history --------------------------------------------------------

    @staticmethod
    def _in_window(item: Mapping[str, Any], args: Sequence[Any], kwargs: Mapping[str, Any]) -> bool:
        ticket = kwargs.get("ticket")
        position = kwargs.get("position")
        if ticket is not None:
            return int(item.get("ticket", 0)) == int(ticket)
        if position is not None:
            return int(item.get("position_id", 0)) == int(position)
        if len(args) >= 2:
            start, end = _epoch(args[0]), _epoch(args[1])
            if start is None or end is None:
                raise ValueError("invalid_fake_history_window")
            when = item.get(
                "time", item.get("time_setup", item.get("time_done", 0))
            )
            seconds = _epoch(when)
            # Keep malformed rows visible to the strict recovery parser; a
            # fake must not accidentally turn them into evidence of absence.
            if seconds is None:
                return True
            return start <= seconds <= end
        return True

    def _server_history_row(self, item: Mapping[str, Any]) -> dict[str, Any]:
        """Expose fixture UTC instants in the configured undocumented server frame."""
        row = dict(item)
        for field in ("time", "time_setup", "time_done"):
            if field not in row:
                continue
            seconds = _epoch(row[field])
            if seconds is not None:
                row[field] = int(seconds + self.broker_offset_seconds)
        if "time_basis" not in row and hasattr(self, "timestamp_basis"):
            row["time_basis"] = self.timestamp_basis
        return row

    def history_orders_get(self, *args: Any, **kwargs: Any):
        self.history_orders_calls.append(tuple(args))
        if self.fail_history:
            self.last_error_value = (4401, "no history")
            return None
        rows = []
        for item in self.history_orders:
            shifted = self._server_history_row(item)
            if self._in_window(shifted, args, kwargs):
                rows.append(_ns(**shifted))
        if not rows and kwargs.get("ticket"):
            return None
        return tuple(rows)

    def history_deals_get(self, *args: Any, **kwargs: Any):
        self.history_deals_calls.append(tuple(args))
        if kwargs.get("ticket") is not None:
            self.history_deals_ticket_calls.append(int(kwargs["ticket"]))
        if self.fail_history:
            self.last_error_value = (4401, "no history")
            return None
        rows = []
        for item in self.history_deals:
            shifted = self._server_history_row(item)
            if self._in_window(shifted, args, kwargs):
                rows.append(_ns(**shifted))
        if not rows and kwargs.get("ticket"):
            return None
        return tuple(rows)


def make_history_deal(
    *,
    ticket: int,
    order: int,
    position_id: int,
    symbol: str,
    side: str,
    entry: int,
    volume: float,
    price: float,
    magic: int,
    comment: str,
    time: datetime | int,
) -> dict[str, Any]:
    return {
        "ticket": ticket,
        "order": order,
        "position_id": position_id,
        "symbol": symbol,
        "type": 0 if side.upper() == "BUY" else 1,
        "entry": entry,
        "volume": volume,
        "price": price,
        "profit": 0.0,
        "swap": 0.0,
        "commission": -0.7,
        "magic": magic,
        "comment": comment,
        "time": time,
    }


def make_history_order(
    *,
    ticket: int,
    symbol: str,
    side: str,
    volume: float,
    state: int,
    magic: int,
    comment: str,
    time: datetime | int,
    price_open: float = 1.1,
) -> dict[str, Any]:
    return {
        "ticket": ticket,
        "symbol": symbol,
        "type": 0 if side.upper() == "BUY" else 1,
        "volume_initial": volume,
        "volume_current": volume,
        "price_open": price_open,
        "state": state,
        "magic": magic,
        "comment": comment,
        "time_setup": time,
        "time_done": time,
    }


def make_position(
    *,
    ticket: int,
    symbol: str,
    side: str,
    volume: float,
    price_open: float = 1.1,
    price_current: float = 1.1,
    magic: int = 26081001,
    comment: str = "",
    identifier: int | None = None,
    time: datetime | int = 1_772_000_000,
    sl: float | None = None,
    tp: float | None = None,
) -> dict[str, Any]:
    return {
        "ticket": ticket,
        "symbol": symbol,
        "type": 0 if side.upper() == "BUY" else 1,
        "volume": volume,
        "price_open": price_open,
        "price_current": price_current,
        "sl": 0.0 if sl is None else float(sl),
        "tp": 0.0 if tp is None else float(tp),
        "swap": 0.0,
        "profit": 0.0,
        "magic": magic,
        "comment": comment,
        "identifier": identifier if identifier is not None else ticket,
        "time": time,
    }


def make_tick(time: datetime, bid: float, ask: float, volume: float = 1.0) -> dict[str, Any]:
    return {
        "time": time,
        "bid": bid,
        "ask": ask,
        "last": bid,
        "volume": volume,
        "volume_real": volume,
    }
