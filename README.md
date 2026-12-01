# PayConnect

PayConnect is a small payments backend for learning how an HTTP request turns into a payment, a provider event and a ledger entry. The main example is a £12.50 payment. Send the request twice, deliver the success event twice and then refund it. You can check every change with SQL.

**Version:** Stage 1 learning reference. Stage 0 is included as a separate three-table baseline. The default provider is local. An optional adapter uses Stripe test mode. Double-entry accounting and bank reconciliation belong to Stage 2.

[Start here in Korean](docs/learning/STAGE-1-KO.md) · [Watch the 1:41 walkthrough](docs/media/stage-1-demo.mp4) · [Transcript](docs/media/transcript.md) · [Architecture](docs/architecture/stage-1.svg) · [Stage 0 walkthrough](docs/learning/START-HERE-KO.md) · [Stripe sandbox setup](docs/stripe-test-mode.md) · [Optional deployment](docs/deployment.md)

## Start the Stage 1 API

Use Python 3.11 or later. In Terminal, open the directory containing this README and run:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
export MOCK_WEBHOOK_SECRET=local-study-only-change-me
python -m uvicorn stage1.main:app --port 8000
```

Open [Swagger UI](http://127.0.0.1:8000/docs). The default database is a local SQLite file. Use the PostgreSQL instructions below to study transactions and run the full suite. Only use the published demo merchant keys (`pc_demo_01`, `pc_demo_02`) on your own machine.

In a second Terminal window, open the same directory and run:

```sh
source .venv/bin/activate
export MOCK_WEBHOOK_SECRET=local-study-only-change-me
python scripts/lab.py
```

The lab creates fresh synthetic payment data. It prints the payment ID to use in Swagger and SQL. Run it a second time for a new example. Within each run, it deliberately repeats requests using the same keys and event ID.

## Follow a single payment

| Action | Look for |
| --- | --- |
| Create a payment while acting as a merchant | HTTP 201, payment ID, provider reference |
| Repeat the request with the same idempotency key | Same original response |
| Change the amount while reusing that key | HTTP 409 |
| Deliver the signed provider success event twice | One captured amount on the ledger |
| Try a different merchant's key | The payment stays scoped to its owner |
| Request a full refund | Original capture and a separate, negative reversal |

[Download the editable architecture diagram](docs/architecture/stage-1.drawio). To follow the code, start with the [HTTP entry point](stage1/main.py), then open the [payment rules](stage1/core.py), [SQL tables](stage1/db.py), [provider adapter](stage1/providers.py) and [webhook handler](stage1/webhooks.py).

## Use PostgreSQL

With a running PostgreSQL server and a local user who can create databases, create these once:

```sh
createdb payconnect_stage1
createdb payconnect_test
```

Restart the API in the same shell as these variables:

```sh
export PAYCONNECT_DATABASE_URL=postgresql+psycopg://localhost/payconnect_stage1
export TEST_DATABASE_URL=postgresql+psycopg://localhost/payconnect_test
export MOCK_WEBHOOK_SECRET=local-study-only-change-me
python -m uvicorn stage1.main:app --port 8000
```

Run the lab again against the new database. Then open `psql payconnect_stage1` to look up your payment. For local PostgreSQL installation on macOS, see the [Korean setup guide](docs/learning/START-HERE-KO.md).

## Tests

```sh
# From an activated virtual environment, with PostgreSQL running:
export TEST_DATABASE_URL=postgresql+psycopg://localhost/payconnect_test
python -m pytest -q
```

The tests use isolated temporary schemas for PostgreSQL. The [local test run](docs/media/test-run.png) records the verified PostgreSQL result. See [test scenarios](docs/test-plans/payment-and-webhooks.md). The GitHub Actions workflow runs the suite against PostgreSQL on push and pull requests after you upload the project and enable Actions.

## Learn it in stages

- **Stage 0** has no merchant API keys or webhooks. Follow [the request, provider and three database tables](backend/README.md) to understand a successful charge, a decline and a full refund.
- **Stage 1** adds per-merchant access, replayable requests, signed provider events, refund handling and a retry inbox. Work through [the SQL and webhook lab](docs/learning/STAGE-1-KO.md).
- **Beyond this version** are double-entry bookkeeping, settlement reconciliation, AWS infrastructure and stablecoin transfers. The mock USDC precision example in Stage 0 does not perform a transfer.

If a provider later reports failure for a refund already entered in the ledger, the payment and webhook inbox flag it for manual review; Stage 1 preserves the booked entries.

The included Stripe adapter is for test accounts. Its automated tests use controlled HTTP responses. Exercising your own Stripe account and publishing a hosted endpoint are separate steps. No live payment credentials are needed to run the lab.
