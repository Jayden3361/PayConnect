# 0004 · Let the caller identify a payment attempt

**Status** Accepted for Stage 1

A merchant can lose the HTTP response after the provider accepts a payment. Generating a new key on every network retry would turn that interruption into two independent purchase attempts.

Generate a unique key, such as a UUIDv4, when the merchant starts the operation. Keep the same key and request body when retrying. PayConnect scopes the key to the merchant, fingerprints the operation and request content, and replays the stored response for an exact retry. Reusing a key with different content produces a conflict. A separate refund operation has its own key.

An idempotency key identifies an attempt. The payment ID identifies the payment created by that attempt. A webhook event ID identifies a subsequent provider notification. They remain separate because all three have different retry patterns.
