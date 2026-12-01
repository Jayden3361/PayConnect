# Payments

`POST /payments` validates a positive integer amount and currency. The service invokes the mock provider and records a payment row and its events in one transaction. A successful capture adds a positive ledger entry. A decline leaves a failed payment and its history, with no money posted.

Use `GET /payments/{id}` for the payment, events and ledger entries. Use `GET /payments/{id}/status` for just the current status. `POST /payments/{id}/refund` performs a full refund of a successful payment. Concurrent submissions for the same refund must produce one reversal.

Try a decline with `{"amount_minor":1250,"currency":"GBP","mock_outcome":"failed"}`. Look up the returned ID and compare the events and ledger entries with a successful attempt.
