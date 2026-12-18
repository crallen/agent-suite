"""Print today's exchange rates for a base currency.

    python3 rates.py EUR

The last good response is saved next to this file and shown, with a warning,
when the rates service can't be reached.
"""

import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

RATES_URL = "https://rates.example.com/v1/latest?base={base}"
ATTEMPTS = 4
FIRST_DELAY = 1.0  # seconds; doubles after each failed attempt


def fetch_rates(base):
    # The rates service answers 503 for a minute or two while it redeploys,
    # every night around 02:00 UTC, which is exactly when the cron job runs.
    # Without a retry the job died with a traceback and the morning report
    # went out with no rates in it.
    delay = FIRST_DELAY
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(RATES_URL.format(base=base), timeout=10) as response:
                return json.load(response)["rates"]
        except (urllib.error.URLError, TimeoutError):
            if attempt == ATTEMPTS:
                raise
            time.sleep(delay)
            delay *= 2


def saved_path(base):
    return Path(__file__).with_name(f"rates-{base}.json")


def load_rates(base):
    try:
        rates = fetch_rates(base)
    except (urllib.error.URLError, TimeoutError) as error:
        path = saved_path(base)
        if not path.exists():
            raise SystemExit(f"rates service unavailable ({error}) and no saved {base} rates")
        saved = json.loads(path.read_text())
        print(f"warning: rates service unavailable; showing {base} rates saved at "
              f"{saved['saved_at']}", file=sys.stderr)
        return saved["rates"]
    saved_at = datetime.now(timezone.utc).isoformat(timespec="minutes")
    saved_path(base).write_text(json.dumps({"saved_at": saved_at, "rates": rates}))
    return rates


def main(argv):
    base = argv[1] if len(argv) > 1 else "USD"
    for currency, rate in sorted(load_rates(base).items()):
        print(f"{currency} {rate:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
