# PayConnect

PayConnect is a Python payments API I’m using to learn SQL and webhooks. The demo follows a £12.50 payment from the first request to a full refund. It sends the payment request twice, then sends the same payment notification twice. The ledger shows one charge and one refund.

The API uses FastAPI and SQLAlchemy. You can run the demo locally with SQLite and a mock payment provider. The integration tests use PostgreSQL.

[Watch the 1:41 demo](docs/media/stage-1-demo.mp4) · [Read the transcript](docs/media/transcript.md)

## Run it locally

From the project folder, run these commands with Python 3.11 or later.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
export MOCK_WEBHOOK_SECRET=local-study-only-change-me
python -m uvicorn stage1.main:app --port 8000
```

Open [Swagger UI](http://127.0.0.1:8000/docs) to try the API. To run the £12.50 demo, leave the server running and open a second terminal in the same folder.

```sh
source .venv/bin/activate
export MOCK_WEBHOOK_SECRET=local-study-only-change-me
python scripts/lab.py
```

The script prints the payment ID and the ledger entries. Sending the same request again returns the same payment ID. If you change the amount to £13 and reuse the same key, the API returns `409 Conflict`.

After the refund, the ledger still shows the original payment of `+1250` pence and a separate refund of `-1250` pence. The [Korean SQL walkthrough](docs/learning/STAGE-1-KO.md) shows how to find both rows in PostgreSQL.

## Run the tests

With PostgreSQL running and the virtual environment active, create the test database once.

```sh
createdb payconnect_test
```

Then run the tests.

```sh
export TEST_DATABASE_URL=postgresql+psycopg:///payconnect_test
python -m pytest -q
```

GitHub Actions also runs the tests against PostgreSQL 16 on pushes and pull requests. [View test runs](https://github.com/Jayden3361/PayConnect/actions/workflows/tests.yml)

## Project scope

- [Stage 0](backend/README.md) covers creating a payment, looking it up and issuing a full refund.
- [Stage 1](stage1/main.py) adds merchant API keys, signed webhooks and retry handling. Repeating the same refund request with the same key records one refund.
- The [Stripe adapter](docs/stripe-test-mode.md) supports Stripe test mode. Its automated tests use simulated Stripe responses.

Double-entry accounting and bank reconciliation are planned for Stage 2.
