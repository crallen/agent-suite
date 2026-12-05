# shortlink

## Language

**Link**:
A short URL that redirects to a target URL. Owned by one user.
_Avoid_: shortcut, alias

**Slug**:
The path segment that identifies a link, six characters from `[a-z0-9]`.
_Avoid_: code, key

**Owner**:
The user who created a link. Only the owner can edit or delete it.

**Session**:
A signed-in user's state, stored in Redis under `session:<id>` and expiring
after `SESSION_TTL_SECONDS`. Every replica reads the same sessions, so a user
stays signed in whichever replica serves the request.
_Avoid_: login, token

**Visit**:
One request that followed a link to its target. Counted per link.
