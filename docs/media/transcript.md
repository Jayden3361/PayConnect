# PayConnect Stage 1 walkthrough

This walkthrough presents a recorded HTTP lab run with the local mock provider and a PostgreSQL database. Times refer to the accompanying video.

## 00:00 Follow a £12.50 payment

This walkthrough follows a twelve pound fifty payment through PayConnect. The local API talks to a mock payment provider and stores its records in PostgreSQL. The payment ID on screen comes from the captured run. We will follow it from the first request to the final refund.

## 00:17 Retrying the payment request

Suppose a merchant sends a payment request and misses the reply. Retrying with the same amount and key returns the original response, including the same payment ID. The lab then changes the amount to thirteen pounds and reuses that key. The API rejects the conflicting request.

## 00:34 Changing one signed byte

Next, the provider reports that the payment succeeded. We first append a single space after signing the message. The JSON still means the same thing, but the signature no longer matches the bytes. The API returns four hundred. The payment, event history and ledger are unchanged.

## 00:51 Delivering the event twice

Now we send the original signed bytes twice. Both deliveries get a successful response. The inbox query finds one processed event with one processing attempt. The first delivery captured the payment. Acknowledging the duplicate left the ledger with just one capture.

## 01:07 Reading the refund in SQL

We request a full refund and replay that request. Querying the ledger by payment ID gives two rows. The capture is positive twelve hundred and fifty pence. The refund is negative twelve hundred and fifty. The two entries sum to zero, and the original capture is still available for review.

## 01:25 Checking the merchant boundary

Finally, the second merchant tries to read the first payment. The API returns four oh four. That merchant can still use the same key for a separate payment and gets its own payment ID. Run the lab with the pause option to inspect the records yourself.
