# Follow a Stage 1 payment to Stripe

Start with the local mock if you want to read the ledger after each step. Switch to Stripe when you want to see a test PaymentIntent appear in your own Stripe sandbox.

| Path | What runs | What you can observe |
| --- | --- | --- |
| Local mock | Python returns a repeatable result based on the request. No Stripe account is used. | Try a captured or declined payment, or deliver a signed mock event to complete a processing payment. |
| Automated Stripe adapter tests | The actual adapter builds HTTP requests. An in-memory HTTP transport returns synthetic Stripe-shaped responses. | Inspect request parameters, response handling and how a timeout reuses the same idempotency key. |
| Stripe sandbox | PayConnect sends HTTPS requests to Stripe using your test secret key. Stripe can separately send signed events to PayConnect. | Compare the local payment ID with the PaymentIntent and refund in the Stripe Dashboard and watch the event arrive independently. |

## Run the adapter tests

From the repository root, run `python -m pytest tests/stage1/test_stripe_provider.py`. Open [providers.py](../stage1/providers.py) and follow the two IDs used to identify the same payment. PayConnect sends its own payment ID in Stripe metadata and stores the returned `pi_…` as the provider ID.

The adapter pins the `Stripe-Version` header to `2026-11-18.endive`. The example requests in Stripe's PaymentIntents and Refunds references document this version. The code calls the REST API through HTTPX. [Create a PaymentIntent](https://docs.stripe.com/api/payment_intents/create) · [Retrieve a PaymentIntent](https://docs.stripe.com/api/payment_intents/retrieve) · [Create a refund](https://docs.stripe.com/api/refunds/create) · [API versioning](https://docs.stripe.com/upgrades)

## Run a payment in your sandbox

1. Get a sandbox secret key from Stripe. In the environment for the Stage 1 server, set `PAYCONNECT_PROVIDER=stripe` and set `STRIPE_SECRET_KEY` to that key. The adapter accepts the `sk_test_` prefix. Keep the key in your shell or untracked local configuration.
2. To receive Stripe events locally, sign into the same sandbox with the Stripe CLI, then run the listener below. Copy its `whsec_…` signing secret into the server's `STRIPE_WEBHOOK_SECRET` setting and start or restart the Stage 1 server. Configure a deployed endpoint with the signing secret for that specific endpoint. [Stripe CLI](https://docs.stripe.com/cli) · [Webhook setup](https://docs.stripe.com/webhooks)
3. In `/docs`, create a GBP payment for `1250` minor units with a merchant key and a new idempotency key. Choose the `succeeded` outcome. Find the £12.50 PaymentIntent in the sandbox and compare its metadata with your local payment ID.
4. Request a full refund using a new refund idempotency key. Inspect the `re_…` refund in Stripe, then read the local payment history and the webhook inbox. Even when Stripe sends an event for an operation the synchronous API already confirmed, the ledger should record just one financial effect.
5. Try the same experiment with the failed outcome and a fresh payment key. Stripe's declined test card can return HTTP 402 with a PaymentIntent. PayConnect records the decline. A timeout is a different case: the adapter returns an upstream error and the same request key can be used to recover the original operation. [Stripe test payment methods](https://docs.stripe.com/testing) · [Idempotent requests](https://docs.stripe.com/api/idempotent_requests)

```sh
stripe login
stripe listen --events payment_intent.processing,payment_intent.succeeded,payment_intent.payment_failed,payment_intent.canceled,refund.created,refund.updated,refund.failed --forward-to http://127.0.0.1:8000/webhooks/stripe
```

In Stripe mode the exercise uses fixed Stripe test payment methods for success, decline and additional authentication. The last method can remain in `processing` in PayConnect while Stripe requires customer action. Stage 1 has no customer authentication UI. The Stripe card adapter supports GBP, USD and EUR. Stripe also applies its own currency-specific minimum amounts. The Stage 1 card API uses two decimal places for each of these currencies.

## Trace a webhook

Stripe signs the timestamp and the exact bytes of the request. Re-serialising the JSON can change those bytes. PayConnect checks the original body and the `Stripe-Signature` header before accepting the event. The test fixture helper can sign a local mock event for `/webhooks/mock` using the separate `MOCK_WEBHOOK_SECRET`. A Stripe CLI listener forwards actual sandbox events to `/webhooks/stripe`. Create the test payment through PayConnect so that its provider ID and payment metadata refer to a local order. [Stripe webhook signatures](https://docs.stripe.com/webhooks#verify-signatures)

A PaymentIntent reports its current state. A refund is a separate object with its own ID and state. Only a confirmed successful refund should reverse the captured amount. When debugging, compare both IDs, the amount, currency and the sequence of local events before retrying a write. [Refund object](https://docs.stripe.com/api/refunds/object)

### Recover a missing provider reply

A network timeout or a Stripe HTTP 500 leaves the remote outcome uncertain. Keep the original PayConnect request key. When the Stripe Dashboard shows an object that your local payment has not linked, look it up by the local payment ID in its metadata. In Swagger, call `POST /operations/recover` with the original merchant and idempotency keys and a body such as `{"provider_id":"pi_…"}` (use `re_…` for a refund). PayConnect retrieves the object from Stripe and matches its ID, metadata, amount and currency before updating the ledger. For a refund it also compares the original PaymentIntent and the refund operation recorded in metadata. Recovery uses a GET to Stripe. Stripe can prune old idempotency keys, which is why an old unresolved charge needs a provider lookup before sending another create request. [Stripe error handling](https://docs.stripe.com/error-low-level) · [Idempotency key retention](https://docs.stripe.com/api/idempotent_requests)
