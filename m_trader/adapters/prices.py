"""Load candles from a local JSON or CSV file. This module never fetches anything.

CSV needs a header row with ``ts, open, high, low, close`` and may add ``symbol``.
JSON may be a list of objects with those keys, a list of ``[ts, open, high, low,
close]`` arrays, or an object that maps a symbol to either list.

``ts`` may be epoch seconds, epoch milliseconds, or an ISO 8601 string. A naive
ISO string is read as UTC. Rows that cannot be read are skipped and counted.
"""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_SYMBOL = "*"
_TS_KEYS = ("ts", "timestamp", "time", "t", "date")
_MS_CUTOFF = 1e11


class PriceFileError(ValueError):
    """The price file is missing, unreadable, or has no usable shape."""


@dataclass(frozen=True)
class Candle:
    ts: float
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class Candles:
    series: Mapping[str, tuple[Candle, ...]]
    skipped: int
    symbolless: bool

    @property
    def count(self) -> int:
        return sum(len(rows) for rows in self.series.values())

    def symbols(self) -> list[str]:
        return sorted(self.series)

    def for_symbol(self, symbol: str) -> tuple[Candle, ...] | None:
        """The symbol's own series, else the symbol-less series, else ``None``."""
        if symbol in self.series:
            return self.series[symbol]
        return self.series.get(DEFAULT_SYMBOL)


def parse_ts(value: Any) -> float | None:
    """Epoch seconds as a float, or ``None`` when the value is not a time."""
    if value is None or isinstance(value, bool):
        return None
    number: float | None = None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            try:
                moment = datetime.fromisoformat(text)
            except ValueError:
                return None
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return moment.timestamp()
    else:
        return None
    if not math.isfinite(number):
        return None
    return number / 1000.0 if abs(number) > _MS_CUTOFF else number


def _price(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _candle(ts: Any, open_: Any, high: Any, low: Any, close: Any) -> Candle | None:
    stamp = parse_ts(ts)
    prices = [_price(value) for value in (open_, high, low, close)]
    if stamp is None or any(price is None for price in prices):
        return None
    o, h, lo, c = prices
    if h < lo or h < max(o, c) or lo > min(o, c):
        return None
    return Candle(stamp, o, h, lo, c)


def load_candles(path: str | Path) -> Candles:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise PriceFileError(f"cannot read price file: {exc}") from exc
    if path.suffix.lower() == ".json":
        rows = _json_rows(text)
    else:
        rows = _csv_rows(text)
    grouped: dict[str, dict[float, Candle]] = {}
    skipped = 0
    symbolless = True
    for symbol, parts in rows:
        candle = _candle(*parts)
        if candle is None:
            skipped += 1
            continue
        if symbol is not None:
            symbolless = False
        bucket = grouped.setdefault(symbol or DEFAULT_SYMBOL, {})
        if candle.ts in bucket:
            skipped += 1
        bucket[candle.ts] = candle
    series = {
        symbol: tuple(bucket[ts] for ts in sorted(bucket)) for symbol, bucket in grouped.items()
    }
    return Candles(series, skipped, symbolless)


def _csv_rows(text: str) -> list[tuple[str | None, tuple]]:
    reader = csv.DictReader(text.splitlines())
    fields = {(name or "").strip().lower(): name for name in (reader.fieldnames or [])}
    ts_key = next((key for key in _TS_KEYS if key in fields), None)
    missing = [name for name in ("open", "high", "low", "close") if name not in fields]
    if ts_key is None:
        missing.insert(0, "ts")
    if missing:
        raise PriceFileError("price file is missing columns: " + ", ".join(missing))
    out = []
    for row in reader:
        symbol = (row.get(fields["symbol"]) or "").strip() if "symbol" in fields else ""
        out.append(
            (
                symbol or None,
                tuple(row.get(fields[key]) for key in (ts_key, "open", "high", "low", "close")),
            )
        )
    return out


def _json_rows(text: str) -> list[tuple[str | None, tuple]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PriceFileError(f"price file is not valid JSON: {exc}") from exc
    if isinstance(data, list):
        return _json_list(data, None)
    if isinstance(data, dict):
        out: list[tuple[str | None, tuple]] = []
        for symbol, items in data.items():
            if not isinstance(items, list):
                raise PriceFileError(f"candles for {symbol!r} must be a list")
            out.extend(_json_list(items, str(symbol)))
        return out
    raise PriceFileError("JSON price file must be a list or an object of lists")


def _json_list(items: list, symbol: str | None) -> list[tuple[str | None, tuple]]:
    out: list[tuple[str | None, tuple]] = []
    for item in items:
        if isinstance(item, dict):
            lowered = {str(key).strip().lower(): value for key, value in item.items()}
            ts = next((lowered[key] for key in _TS_KEYS if key in lowered), None)
            own = lowered.get("symbol")
            out.append(
                (
                    str(own) if own else symbol,
                    (ts, lowered.get("open"), lowered.get("high"), lowered.get("low"),
                     lowered.get("close")),
                )
            )
        elif isinstance(item, list) and len(item) == 5:
            out.append((symbol, tuple(item)))
        else:
            out.append((symbol, (None, None, None, None, None)))
    return out
