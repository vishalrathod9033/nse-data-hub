"""
NSE EOD DATA HUB BUILDER (V1.0)
===============================
Runs once daily after market close (e.g., 18:30 IST Mon-Fri) in public repo
`nse-data-hub` and saves a compact `nse_eod_intel.json` that ALL bots can read
in <0.5s with zero API key:
  https://raw.githubusercontent.com/vishalrathod9033/nse-data-hub/main/nse_eod_intel.json

Data extracted from official NSE `sec_bhavdata_full_DDMMYYYY.csv` (series EQ):
  - prev_o, prev_h, prev_l, prev_c
  - turnover_cr, trades, avg_trade_inr
  - deliv_pct (Delivery %) & deliv_tag (INSTITUTIONAL / NORMAL / OPERATOR)

Safe fallback: NSE cloud IPs occasionally return 403. If blocked, this script
logs a clean warning and preserves the existing `nse_eod_intel.json` without
crashing the workflow.
"""

from __future__ import annotations

import csv
import io
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

import requests

IST = timezone(timedelta(hours=5, minutes=30))
OUT_FILE = "nse_eod_intel.json"
MIN_TURNOVER_CR = 1.0


def _make_nse_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "text/csv,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/",
    })
    return s


def _candidate_dates(now_ist: datetime, lookback_days: int = 5) -> list[datetime]:
    out = []
    d = now_ist
    for _ in range(lookback_days):
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out


def fetch_bhavdata_csv(session: requests.Session, dt: datetime) -> Optional[str]:
    ddmmyyyy = dt.strftime("%d%m%Y")
    url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv"
    try:
        r = session.get(url, timeout=25)
        if r.status_code == 200 and "SYMBOL" in r.text[:200] and "DELIV_PER" in r.text[:400]:
            return r.text
        print(f"Skip {ddmmyyyy}: HTTP {r.status_code}")
    except Exception as exc:
        print(f"Skip {ddmmyyyy}: {exc}")
    return None


def parse_bhavdata(csv_text: str) -> Dict[str, dict]:
    items: Dict[str, dict] = {}
    reader = csv.DictReader(io.StringIO(csv_text))
    for raw_row in reader:
        row = {str(k).strip(): str(v).strip() for k, v in raw_row.items() if k is not None}
        if row.get("SERIES") != "EQ":
            continue
        sym = row.get("SYMBOL", "").upper()
        if not sym:
            continue
        try:
            prev_o = float(row.get("OPEN_PRICE") or 0)
            prev_h = float(row.get("HIGH_PRICE") or 0)
            prev_l = float(row.get("LOW_PRICE") or 0)
            prev_c = float(row.get("CLOSE_PRICE") or 0)
            turnover_lacs = float(row.get("TURNOVER_LACS") or 0)
            turnover_cr = turnover_lacs / 100.0
            trades = int(float(row.get("NO_OF_TRADES") or 0))
            deliv_raw = row.get("DELIV_PER", "")
            deliv_pct = float(deliv_raw) if deliv_raw not in ("", "-", "NA") else 0.0
        except ValueError:
            continue

        if prev_c <= 0 or turnover_cr < MIN_TURNOVER_CR:
            continue

        if deliv_pct >= 50.0:
            deliv_tag = "INSTITUTIONAL"
        elif 0 < deliv_pct < 20.0:
            deliv_tag = "OPERATOR"
        elif deliv_pct > 0:
            deliv_tag = "NORMAL"
        else:
            deliv_tag = "N/A"

        avg_trade_inr = (turnover_cr * 1e7 / trades) if trades > 0 else 0.0
        items[sym] = {
            "o": round(prev_o, 2),
            "h": round(prev_h, 2),
            "l": round(prev_l, 2),
            "c": round(prev_c, 2),
            "t_cr": round(turnover_cr, 2),
            "trd": trades,
            "atv": round(avg_trade_inr, 0),
            "deliv": round(deliv_pct, 1),
            "dtag": deliv_tag,
        }
    return items


def build_hub() -> Tuple[bool, str]:
    now_ist = datetime.now(IST)
    session = _make_nse_session()

    # Warm up cookies silently (best effort)
    try:
        session.get("https://www.nseindia.com", timeout=10)
    except Exception:
        pass

    for dt in _candidate_dates(now_ist, lookback_days=6):
        csv_text = fetch_bhavdata_csv(session, dt)
        if not csv_text:
            continue
        items = parse_bhavdata(csv_text)
        if len(items) < 200:
            print(f"Parsed too few EQ rows ({len(items)}) for {dt.strftime('%Y-%m-%d')}")
            continue
        payload = {
            "source": "nse_sec_bhavdata_full",
            "bhav_date": dt.strftime("%Y-%m-%d"),
            "updated_ist": now_ist.strftime("%Y-%m-%d %H:%M IST"),
            "count": len(items),
            "items": items,
        }
        with open(OUT_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"))
        return True, f"Updated {OUT_FILE}: {len(items)} EQ stocks (date {payload['bhav_date']})"

    if os.path.exists(OUT_FILE):
        return False, f"NSE Bhavdata blocked/unavailable; kept existing {OUT_FILE}."
    # Create empty stub so consumer URL always returns valid JSON
    stub = {
        "source": "nse_sec_bhavdata_full",
        "bhav_date": "",
        "updated_ist": now_ist.strftime("%Y-%m-%d %H:%M IST"),
        "count": 0,
        "items": {},
    }
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(stub, f, separators=(",", ":"))
    return False, "NSE Bhavdata blocked on first run; wrote empty valid JSON stub."


def main() -> None:
    ok, msg = build_hub()
    print(msg)
    if not ok:
        print("Exiting 0 cleanly (safe fallback — no red failure spam).")


if __name__ == "__main__":
    main()