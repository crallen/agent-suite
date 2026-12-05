# Store sessions in Redis

This replaces ADR-0001. We are scaling the API out to several replicas behind
the load balancer, and with in-process sessions a user is signed out whenever a
request lands on a replica that did not create their session. Sessions move to
Redis under `session:<id>`, with Redis expiring each key after
`SESSION_TTL_SECONDS`, so every replica reads the same sessions.

## Considered Options

- **Sticky sessions at the load balancer.** Rejected: a replica restart or a
  rebalance still signs users out, and the balancer config is owned by another
  team.
- **Signed cookies holding the whole session.** Rejected: we need to revoke a
  session server-side when a user signs out everywhere.
