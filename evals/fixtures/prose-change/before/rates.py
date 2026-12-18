"""Print today's exchange rates for a base currency.

    python3 rates.py EUR
"""

import json
import sys
import urllib.request

RATES_URL = "https://rates.example.com/v1/latest?base={base}"


def fetch_rates(base):
    with urllib.request.urlopen(RATES_URL.format(base=base), timeout=10) as response:
        return json.load(response)["rates"]


def main(argv):
    base = argv[1] if len(argv) > 1 else "USD"
    for currency, rate in sorted(fetch_rates(base).items()):
        print(f"{currency} {rate:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
