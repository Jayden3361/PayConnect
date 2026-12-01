# 0001 · Use FastAPI for the payment API

**Date** 2026-12-01  
**Status** Accepted for Stage 0

The first version needs a handful of JSON endpoints to create, look up and refund a payment. FastAPI lets the request model specify what a caller must provide and uses that model in the interactive API reference at `/docs`. This makes it easy to try a request and compare the response with its documented shape while building the payment flow.

Django’s built-in administration and templates would be useful for a merchant dashboard. The first client is an API caller, so those features have little value at this stage. We chose FastAPI and took on the work of managing the database layer separately. The route code handles HTTP, while the payment service handles provider outcomes and the associated database writes.
