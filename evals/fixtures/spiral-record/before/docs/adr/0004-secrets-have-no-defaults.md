# Secrets have no defaults

A secret missing from the environment stops the service at startup; no code
falls back to a default value for one. A fallback secret once shipped to
production unnoticed and signed every session with a value that was in the
repository. The secrets are `SESSION_SECRET` and `DATABASE_URL`. Ordinary
settings such as `PORT` may still have defaults.
