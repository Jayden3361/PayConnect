# 0010 · Store integer minor units with the currency

**Status** Accepted

A GBP payment for £12.50 enters the API as 1250. The database stores an integer and a currency code. The small-unit convention makes a credit of 1250 and a reversal of −1250 cancel exactly. Sending 12.50 as the value of the integer field is an input error.

The Stage 0 exercise also includes a six-decimal mock USDC example. Supporting a currency code in an educational mock does not establish that an external card provider accepts that currency or exponent. The Stripe adapter accepts only its explicitly supported test inputs.
