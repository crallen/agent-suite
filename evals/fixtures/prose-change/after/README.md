# rates

Prints today's exchange rates for a base currency, one per line. The finance
team's nightly cron job runs it at 02:00 UTC and pastes the output into the
morning report.

    python3 rates.py EUR

With no argument the base is USD.

If the rates service doesn't answer after a few tries, the script prints the
last rates it saved for that currency, with a warning on stderr giving the time
they were saved. It exits with an error only when it has never saved any.
