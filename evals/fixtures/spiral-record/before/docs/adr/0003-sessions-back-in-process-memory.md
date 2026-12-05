# Return sessions to process memory

This reverses ADR-0002 and restores the in-process session store from ADR-0001.
Redis caused most of our pages this quarter: connection storms after failovers,
and two incidents where an eviction policy change dropped every session. We run
one replica, so a shared store buys us nothing, and the operational cost is
real. Sessions go back to a dictionary in the API process, expired after
`SESSION_TTL_SECONDS`.

## Consequences

The Redis instance can be decommissioned once this ships. A deploy or restart
signs users out again, as it did under ADR-0001.
