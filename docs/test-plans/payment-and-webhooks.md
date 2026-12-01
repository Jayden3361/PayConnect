# Tests to reproduce

| Experiment | Observation to verify |
| --- | --- |
| Replay a create request with the same merchant, key and body | The response points to the same payment ID. The capture appears at most once. |
| Reuse the key with a different amount | The API returns a conflict. The original amount remains unchanged. |
| Look up another merchant's payment | The response does not disclose the payment. |
| Deliver the same valid signed success event twice | The payment succeeds and the ledger contains one capture. |
| Send a body with an invalid signature | The server rejects it before recording the event or changing the balance. |
| Refund a captured payment and inspect the history | There is a separate reversal, and the capture is still visible. |
| Deliver a late event | Check the stored state transition and the ledger. An old delivery must not recreate money. |

A 200 status by itself does not establish that the ledger is correct. For each experiment compare the payment ID, the events and the signed money entries. In the Korean lab, run the matching SQL query and explain which table answers each question.
