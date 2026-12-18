# rates

Prints today's exchange rates for a base currency, one per line. The finance
team's nightly cron job runs it at 02:00 UTC and pastes the output into the
morning report.

    python3 rates.py EUR

With no argument the base is USD.
