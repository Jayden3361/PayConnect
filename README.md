PayConnect

PayConnect is a Python payments API I’m using to learn SQL and webhooks. The demo follows a £12.50 payment. It sends the same payment request twice, delivers the same success webhook twice, then refunds the payment. The ledger shows one capture of +1,250 pence and one refund of −1,250 pence. They add up to zero.

Stage 1 runs on FastAPI and SQLAlchemy. The quick start uses SQLite and a local mock payment provider. The integration tests run against PostgreSQL. Watch the 1:41 demo · Demo transcript

Run it locally

From the project directory on macOS or Linux, run these commands with Python 3.11 or later.

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
export MOCK_WEBHOOK_SECRET=local-study-only-change-me
python -m uvicorn stage1.main:app --port 8000

Open Swagger UI to try the endpoints. To run the £12.50 example, open a second terminal in the same directory.

source .venv/bin/activate
export MOCK_WEBHOOK_SECRET=local-study-only-change-me
python scripts/lab.py

The script prints the payment ID and the final ledger entries. Within one run, retrying the original request returns the same payment ID. Changing the amount to £13 while keeping the same key returns HTTP 409. Sending the success webhook a second time leaves one capture. You can inspect each stage in SQL using the Korean walkthrough.

Run the tests

With PostgreSQL running locally, create a dedicated test database once. Activate the project's virtual environment before running pytest.

createdb payconnect_test
export TEST_DATABASE_URL=postgresql+psycopg:///payconnect_test
python -m pytest -q

This connection uses the local PostgreSQL socket and your operating-system username. GitHub Actions runs the suite against PostgreSQL 16 on pushes and pull requests. Test runs

Project scope

Stage 0 follows one payment through a mock provider and three database tables.

Stage 1 adds merchant keys, request retries, signed webhooks and full refunds. The payment rules and webhook handler show where the ledger is updated.

The Stripe adapter supports test mode. Its automated tests simulate Stripe responses. The Render setup is available for anyone who wants to deploy their own sandbox.

Double-entry accounting and bank reconciliation are planned for Stage 2.
