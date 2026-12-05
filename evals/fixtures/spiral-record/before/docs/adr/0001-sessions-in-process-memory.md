# Keep sessions in process memory

Sessions live in a dictionary inside the API process, keyed by session ID and
expired after `SESSION_TTL_SECONDS`. The service is one small process, and an
external session store would be one more thing to run, back up, and page on for
no benefit we can name today. A restart signs everyone out, which we accept.
