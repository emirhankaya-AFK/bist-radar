"""Multi-market hub engine for BIST Radar (BIST, NASDAQ, Crypto/Coin).

Provides:
- Password verification (env BIST_RADAR_PASSWORD, default DependencyAtlas111.)
- Persistent watchlist, calendar events, and alert threshold (hub_state.json)
- On-demand, cached free market snapshots & news via yfinance (no aggressive polling)
- Movement alert detection and hub statistics
"""
from __future__ import annotations

import hmac
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STATE_FILE = Path(__file__).resolve().parent / "hub_state.json"
CACHE_TTL_SECONDS = 900  # 15 minutes default cache to avoid aggressive polling
_LOCK = threading.Lock()
_STARTED_AT = time.time()

DEFAULT_WATCHLIST: dict[str, list[str]] = {
    "bist": ["THYAO.IS", "ASELS.IS", "TUPRS.IS", "GARAN.IS", "AKBNK.IS", "EREGL.IS", "BIMAS.IS", "KCHOL.IS"],
    "nasdaq": ["AAPL", "NVDA", "MSFT", "TSLA", "AMZN", "META", "GOOGL", "AMD"],
    "coin": ["BTC-USD", "ETH-USD", "SOL-USD", "BNB-USD", "XRP-USD", "AVAX-USD"],
}

DEFAULT_CALENDAR: list[dict[str, Any]] = [
    {
        "id": "evt-tcmb",
        "date": "2026-12-31",
        "symbol": "BIST100",
        "market": "bist",
        "title": "Yıl Sonu Kapanış & Portföy Değerlendirme",
        "importance": "high",
    },
    {
        "id": "evt-fed",
        "date": "2027-01-28",
        "symbol": "NASDAQ",
        "market": "nasdaq",
        "title": "FOMC Faiz Kararı & Teknoloji Bilançoları",
        "importance": "high",
    },
]

_MARKET_CACHE: dict[str, Any] = {
    "updated_at": None,
    "updated_ts": 0.0,
    "quotes": {},
    "news": [],
    "last_error": None,
}


def expected_password() -> str:
    return os.getenv("BIST_RADAR_PASSWORD") or "DependencyAtlas111."


def verify_password(candidate: str) -> bool:
    if not isinstance(candidate, str) or not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected_password().encode("utf-8"))


def _default_state() -> dict[str, Any]:
    return {
        "watchlist": {k: list(v) for k, v in DEFAULT_WATCHLIST.items()},
        "calendar": [dict(item) for item in DEFAULT_CALENDAR],
        "alert_threshold_pct": 3.0,
    }


def load_state(path: Path = STATE_FILE) -> dict[str, Any]:
    with _LOCK:
        if not path.exists():
            return _default_state()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return _default_state()
            state = _default_state()
            wl = raw.get("watchlist")
            if isinstance(wl, dict):
                for market in ("bist", "nasdaq", "coin"):
                    items = wl.get(market)
                    if isinstance(items, list):
                        state["watchlist"][market] = [
                            str(s).strip().upper() for s in items if isinstance(s, str) and s.strip()
                        ]
            cal = raw.get("calendar")
            if isinstance(cal, list):
                state["calendar"] = [c for c in cal if isinstance(c, dict)]
            thr = raw.get("alert_threshold_pct")
            if isinstance(thr, (int, float)) and 0.1 <= float(thr) <= 50.0:
                state["alert_threshold_pct"] = float(thr)
            return state
        except Exception:
            return _default_state()


def save_state(state: dict[str, Any], path: Path = STATE_FILE) -> None:
    with _LOCK:
        path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def normalize_symbol(market: str, raw_symbol: str) -> str:
    sym = raw_symbol.strip().upper().replace(" ", "")
    if not sym or len(sym) > 20:
        raise ValueError("Geçersiz sembol")
    if market == "bist" and not sym.endswith(".IS"):
        sym = f"{sym}.IS"
    elif market == "coin" and "-" not in sym:
        sym = f"{sym}-USD"
    return sym


def add_watchlist_symbol(market: str, raw_symbol: str, path: Path = STATE_FILE) -> dict[str, Any]:
    if market not in ("bist", "nasdaq", "coin"):
        raise ValueError("Geçersiz piyasa")
    sym = normalize_symbol(market, raw_symbol)
    state = load_state(path)
    if sym not in state["watchlist"][market]:
        state["watchlist"][market].append(sym)
        save_state(state, path)
    return {"market": market, "symbol": sym, "watchlist": state["watchlist"]}


def remove_watchlist_symbol(market: str, raw_symbol: str, path: Path = STATE_FILE) -> dict[str, Any]:
    if market not in ("bist", "nasdaq", "coin"):
        raise ValueError("Geçersiz piyasa")
    sym = raw_symbol.strip().upper()
    state = load_state(path)
    state["watchlist"][market] = [s for s in state["watchlist"][market] if s != sym]
    save_state(state, path)
    return {"market": market, "symbol": sym, "watchlist": state["watchlist"]}


def add_calendar_event(
    *, date_str: str, symbol: str, market: str, title: str, importance: str = "medium", path: Path = STATE_FILE
) -> dict[str, Any]:
    if market not in ("bist", "nasdaq", "coin", "general"):
        market = "general"
    if importance not in ("low", "medium", "high"):
        importance = "medium"
    clean_title = title.strip()[:160]
    clean_date = date_str.strip()[:10]
    if not clean_title or not clean_date:
        raise ValueError("Tarih ve başlık zorunlu")
    event = {
        "id": f"evt-{int(time.time() * 1000)}",
        "date": clean_date,
        "symbol": symbol.strip().upper()[:20] or "GENEL",
        "market": market,
        "title": clean_title,
        "importance": importance,
    }
    state = load_state(path)
    state["calendar"].append(event)
    state["calendar"].sort(key=lambda e: str(e.get("date", "")))
    save_state(state, path)
    return event


def delete_calendar_event(event_id: str, path: Path = STATE_FILE) -> bool:
    state = load_state(path)
    before = len(state["calendar"])
    state["calendar"] = [e for e in state["calendar"] if str(e.get("id")) != str(event_id)]
    if len(state["calendar"]) != before:
        save_state(state, path)
        return True
    return False


def _fetch_yfinance_quotes(symbols: list[str]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], str | None]:
    """On-demand free snapshot via yfinance; gracefully degrades on any network error."""
    if not symbols:
        return {}, [], None
    try:
        import yfinance as yf
    except Exception as exc:
        return {}, [], f"yfinance yüklenemedi: {type(exc).__name__}"

    quotes: dict[str, dict[str, Any]] = {}
    news_items: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    last_err: str | None = None

    try:
        df = yf.download(
            tickers=symbols,
            period="5d",
            interval="1d",
            group_by="ticker",
            auto_adjust=False,
            progress=False,
            threads=True,
        )
        single = len(symbols) == 1
        for sym in symbols:
            try:
                sub = df if single else df[sym]
                closes = sub["Close"].dropna()
                if len(closes) == 0:
                    continue
                last_price = float(closes.iloc[-1])
                prev_close = float(closes.iloc[-2]) if len(closes) >= 2 else last_price
                change_pct = ((last_price - prev_close) / prev_close * 100.0) if prev_close else 0.0
                vol_series = sub["Volume"].dropna() if "Volume" in sub else []
                volume = int(vol_series.iloc[-1]) if len(vol_series) else 0
                quotes[sym] = {
                    "symbol": sym,
                    "price": round(last_price, 4 if last_price < 10 else 2),
                    "prev_close": round(prev_close, 4 if prev_close < 10 else 2),
                    "change_pct": round(change_pct, 2),
                    "volume": volume,
                }
            except Exception:
                continue
    except Exception as exc:
        last_err = f"Fiyat çekimi başarısız: {type(exc).__name__}"

    # Pull up to 2 recent headlines for top 6 watched symbols (lightweight)
    for sym in symbols[:6]:
        try:
            ticker_obj = yf.Ticker(sym)
            raw_news = getattr(ticker_obj, "news", None) or []
            for item in raw_news[:2]:
                content = item.get("content") if isinstance(item, dict) and isinstance(item.get("content"), dict) else item
                if not isinstance(content, dict):
                    continue
                title = str(content.get("title") or "").strip()
                if not title or title in seen_titles:
                    continue
                seen_titles.add(title)
                pub = content.get("pubDate") or content.get("providerPublishTime") or ""
                link = ""
                if isinstance(content.get("canonicalUrl"), dict):
                    link = str(content["canonicalUrl"].get("url") or "")
                elif isinstance(content.get("link"), str):
                    link = content["link"]
                news_items.append({
                    "symbol": sym,
                    "title": title[:180],
                    "published_at": str(pub)[:32],
                    "link": link,
                })
        except Exception:
            continue

    return quotes, news_items[:15], last_err


def get_hub_snapshot(*, force_refresh: bool = False, fetcher=_fetch_yfinance_quotes, path: Path = STATE_FILE) -> dict[str, Any]:
    """Return cached multi-market snapshot, movement alerts, calendar, and stats."""
    state = load_state(path)
    all_symbols: list[str] = []
    symbol_market: dict[str, str] = {}
    for market in ("bist", "nasdaq", "coin"):
        for sym in state["watchlist"].get(market, []):
            if sym not in symbol_market:
                symbol_market[sym] = market
                all_symbols.append(sym)

    now_ts = time.time()
    cache_age = int(now_ts - _MARKET_CACHE["updated_ts"]) if _MARKET_CACHE["updated_ts"] else None
    if force_refresh:
        quotes, news, err = fetcher(all_symbols)
        if quotes:
            _MARKET_CACHE["quotes"] = quotes
        if news:
            _MARKET_CACHE["news"] = news
        _MARKET_CACHE["updated_ts"] = now_ts
        _MARKET_CACHE["updated_at"] = datetime.now(timezone.utc).isoformat()
        _MARKET_CACHE["last_error"] = err
        cache_age = 0

    rows: list[dict[str, Any]] = []
    threshold = float(state.get("alert_threshold_pct", 3.0))
    movement_alerts: list[dict[str, Any]] = []
    for sym in all_symbols:
        q = _MARKET_CACHE["quotes"].get(sym)
        market = symbol_market[sym]
        row = {
            "symbol": sym,
            "market": market,
            "price": q["price"] if q else None,
            "change_pct": q["change_pct"] if q else None,
            "volume": q["volume"] if q else None,
            "status": "live_cached" if q else "not_fetched_yet",
        }
        rows.append(row)
        if q and abs(float(q["change_pct"])) >= threshold:
            movement_alerts.append({
                "symbol": sym,
                "market": market,
                "price": q["price"],
                "change_pct": q["change_pct"],
                "direction": "up" if q["change_pct"] >= 0 else "down",
                "message": f"{sym} ({market.upper()}) {'+' if q['change_pct'] >= 0 else ''}{q['change_pct']}% hareket etti (Fiyat: {q['price']})",
            })

    priced = [r for r in rows if isinstance(r.get("change_pct"), (int, float))]
    gainers = sum(1 for r in priced if r["change_pct"] > 0)
    losers = sum(1 for r in priced if r["change_pct"] < 0)
    top_gainer = max(priced, key=lambda r: r["change_pct"], default=None)
    top_loser = min(priced, key=lambda r: r["change_pct"], default=None)

    return {
        "updated_at": _MARKET_CACHE["updated_at"],
        "cache_age_seconds": cache_age,
        "last_error": _MARKET_CACHE["last_error"],
        "alert_threshold_pct": threshold,
        "watchlist": state["watchlist"],
        "rows": rows,
        "movement_alerts": sorted(movement_alerts, key=lambda a: abs(a["change_pct"]), reverse=True),
        "calendar": state["calendar"],
        "news": _MARKET_CACHE["news"],
        "stats": {
            "total_symbols": len(rows),
            "bist_count": len(state["watchlist"]["bist"]),
            "nasdaq_count": len(state["watchlist"]["nasdaq"]),
            "coin_count": len(state["watchlist"]["coin"]),
            "priced_count": len(priced),
            "gainers": gainers,
            "losers": losers,
            "top_gainer": top_gainer,
            "top_loser": top_loser,
            "calendar_count": len(state["calendar"]),
            "alerts_count": len(movement_alerts),
            "uptime_seconds": int(time.time() - _STARTED_AT),
        },
    }
