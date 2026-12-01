# 0003 · Start with an in-process mock provider

**Date** 2026-12-01  
**Status** Accepted for Stage 0

The first milestone is a complete payment flow that can be tested locally. We need to reach success and decline outcomes on demand and check what each outcome writes to the database.

The payment service calls a `PaymentProvider` interface. Its first implementation, `MockProvider`, returns a simulated result in the same Python process. Running the flow requires neither provider credentials nor a network connection to a payment company. The service can then apply its ordinary business rules. A declined attempt must be visible in the payment history without adding money to the ledger.

A Stripe test-mode integration would also avoid moving real money and would teach us more about the provider API. It introduces provider-specific configuration and failure modes before the local payment lifecycle is established. The mock keeps this milestone repeatable. Timeouts, webhook delivery and provider-specific responses will need separate testing when a networked provider is added.
