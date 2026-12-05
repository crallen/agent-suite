# shortlink

A small link shortener. Signed-in users create short links under
`https://sho.example.com/<slug>`; anyone can follow them.

## Running locally

```sh
export SESSION_SECRET=dev-only-secret
export DATABASE_URL=sqlite:///shortlink.db
python src/app.py
```

The server listens on port 8080 unless `PORT` says otherwise.

## Tests

```sh
python -m pytest
```

## Design

Domain terms are in `CONTEXT.md`, decisions in `docs/adr/`. The chart values for
production are in `deploy/values.yaml`.
