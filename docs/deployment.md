# Run and deploy Stage 1

The Stage 1 service is `stage1.main:app`. The Render Blueprint runs a sandbox API with a mock payment provider and a private PostgreSQL database. A Render account and a connected Git repository are needed to create the hosted service. This repository contains a deployment configuration; a live Render deployment has not been verified.

## Run the integration tests locally

From the repository root with Python 3.12 and a running local PostgreSQL instance, create a disposable database owned by your development user. The role needs permission to create and drop schemas. These commands use the current operating-system user and a local PostgreSQL socket.

```sh
createdb payconnect_test
python -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
export TEST_DATABASE_URL='postgresql+psycopg:///payconnect_test'
python -m pytest -q
```

If your installation uses a TCP login, set `TEST_DATABASE_URL` to your local test database connection string instead. Keep this variable separate from an application database URL. GitHub Actions runs the same installation and test commands against a fresh PostgreSQL 16 service. The CI workflow reads source code and needs no Stripe or Render credentials. [Test workflow](../.github/workflows/tests.yml)

## Optional Render sandbox

1. In Render, choose **New → Blueprint**, select your repository and review the preview. The Blueprint requests a free web service and free PostgreSQL instance in Frankfurt. Check workspace eligibility and current usage allowances before applying it. The free database expires after 30 days and the web service can sleep when idle. A paid upgrade is optional and incurs charges. [Render free plans](https://render.com/docs/free)
2. Generate two independent merchant keys on your own machine using the command below. Paste the resulting single JSON object into Render’s **PAYCONNECT_MERCHANT_KEYS** prompt. Keep the values private. The API uses each key to identify its merchant. Render generates a separate mock webhook signing secret.

   ```sh
   python -c 'import json, secrets; print(json.dumps({m: secrets.token_urlsafe(32) for m in ("m_01", "m_02")}))'
   ```

3. Apply the Blueprint when ready to create the resources. Render sets `PAYCONNECT_DATABASE_URL` from the database’s internal connection string. Database access from the public internet is disabled. `PGSSLMODE=require` requires TLS on that private database connection. Render terminates public HTTPS for the web service. [Blueprint](../render.yaml) · [Render database connections](https://render.com/docs/postgresql-creating-connecting) · [Render TLS](https://render.com/docs/tls)
4. Open the service’s assigned HTTPS URL with `/ready` to check database access, then `/docs` to try the API. Use a merchant key in the `X-API-Key` header for merchant-scoped requests. The default provider is `mock`. Database rows and provider events represent test data. Commits trigger tests; application redeploys are manual.

## Optional Stripe test mode

To try Stripe separately, configure `STRIPE_SECRET_KEY` with a Stripe test key beginning `sk_test_`, set `PAYCONNECT_PROVIDER=stripe` in Render, and redeploy. Register the deployed `/webhooks/stripe` URL as a Stripe **sandbox** webhook endpoint and store that endpoint’s `whsec_` signing secret in `STRIPE_WEBHOOK_SECRET`. The mock webhook endpoint is `/webhooks/mock` and uses its own `MOCK_WEBHOOK_SECRET`. Keep each credential in the service environment.
