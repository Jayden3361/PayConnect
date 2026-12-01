# The first payment flow

This is the Stage 0 teaching app. Start here to trace a single request through a provider and a database transaction.

With local PostgreSQL running, create the database once with `createdb payconnect`. Start the app with `DATABASE_URL=postgresql+psycopg://localhost/payconnect python -m uvicorn backend.main:app --port 8001`. Open <http://localhost:8001/docs>. Send a payment of 1,250 minor units in GBP, look it up, then request a refund.

Read [routes and services](payments/README.md), [the mock provider](providers/README.md) and [the ledger](ledger/README.md) in that order. The English [architecture diagram](../docs/architecture/stage-0.svg) shows the three tables affected by this flow.
