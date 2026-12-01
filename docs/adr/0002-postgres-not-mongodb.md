# 0002 · Store payment records in PostgreSQL

**Date** 2026-12-01  
**Status** Accepted for Stage 0

A payment has one current state and can accumulate several events and ledger entries. When a full refund succeeds, the status change, event and reversing ledger entry must commit together. Otherwise a client might see a refunded payment while the ledger still shows the original amount.

We chose PostgreSQL. Foreign keys tie both histories to their payment, and a single transaction groups each operation’s writes. SQL also makes it straightforward to look up a payment and inspect its related rows. Amounts use integer minor units alongside the currency and its decimal scale, so £12.50 is stored as 1250 with a scale of 2.

MongoDB could group related data in a document or use multi-document transactions. Our three record types already have stable relationships, and we want to query entries across payments. A relational schema fits those queries directly. The trade-off is that changes to the record layout require explicit schema changes.
