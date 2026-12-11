"""
Élő / friss 5 perces piaci adatforrás (Yahoo Finance via yfinance).
SPX (^GSPC) és ES futures (ES=F) lekérdezése, spread-számítás és utolsó 5p gyertyák.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple
import pandas as pd


@dataclass
class LiveMarketSnapshot:
    ok: bool = False
    error: str = ""
    spx_price: Optional[float] = None
    es_price: Optional[float] = None
    spread: Optional[float] = None
    last_bar_time_hu: str = ""
    closes_5m_spx: List[float] = field(default_factory=list)
    bars_preview: List[dict] = field(default_factory=list)


def fetch_live_spx_es(bars_count: int = 12) -> LiveMarketSnapshot:
    snap = LiveMarketSnapshot()
    try:
        import yfinance as yf
    except ImportError:
        snap.error = "A 'yfinance' csomag nincs telepítve."
        return snap

    try:
        spx_df = yf.download("^GSPC", period="2d", interval="5m", progress=False, auto_adjust=False)
        es_df = yf.download("ES=F", period="2d", interval="5m", progress=False, auto_adjust=False)

        if spx_df is None or spx_df.empty:
            snap.error = "Nem érkezett 5 perces SPX (^GSPC) adat (zárt piac vagy átmeneti korlátozás)."
            return snap

        # MultiIndex oszlopok lapítása újabb yfinance verziókhoz
        if isinstance(spx_df.columns, pd.MultiIndex):
            spx_df.columns = spx_df.columns.get_level_values(0)
        if es_df is not None and not es_df.empty and isinstance(es_df.columns, pd.MultiIndex):
            es_df.columns = es_df.columns.get_level_values(0)

        spx_df = spx_df.dropna(subset=["Close"])
        snap.spx_price = round(float(spx_df["Close"].iloc[-1]), 2)

        if es_df is not None and not es_df.empty:
            es_df = es_df.dropna(subset=["Close"])
            if not es_df.empty:
                snap.es_price = round(float(es_df["Close"].iloc[-1]), 2)
                snap.spread = round(snap.es_price - snap.spx_price, 2)

        # Időzóna magyar időre (Europe/Budapest)
        idx = spx_df.index
        if idx.tz is None:
            idx_hu = idx.tz_localize("UTC").tz_convert("Europe/Budapest")
        else:
            idx_hu = idx.tz_convert("Europe/Budapest")

        snap.last_bar_time_hu = idx_hu[-1].strftime("%Y-%m-%d %H:%M")

        tail = spx_df.tail(bars_count)
        tail_idx = idx_hu[-len(tail) :]
        snap.closes_5m_spx = [round(float(v), 2) for v in tail["Close"].tolist()]
        for ts, (_, row) in zip(tail_idx, tail.iterrows()):
            snap.bars_preview.append(
                {
                    "Idő (HU)": ts.strftime("%H:%M"),
                    "Open": round(float(row["Open"]), 2),
                    "High": round(float(row["High"]), 2),
                    "Low": round(float(row["Low"]), 2),
                    "Close": round(float(row["Close"]), 2),
                }
            )
        snap.ok = True
        return snap

    except Exception as exc:
        snap.error = f"Adatlekérési hiba: {exc}"
        return snap
