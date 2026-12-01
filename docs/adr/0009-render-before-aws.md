# 0009 · Package a single-service deployment for Stage 1

**Status** Deployment recipe included

The Stage 1 application needs a running Python process for HTTP requests, a database that persists across restarts and a public HTTPS endpoint if Stripe is to deliver events to a hosted server. It can run as one web service linked to PostgreSQL. The optional Render configuration describes that arrangement.

For local study, Swagger and the webhook lab run on the learner's own machine. Public deployment is a separate action that requires an account, database configuration and a webhook endpoint secret. GitHub Pages can display static files but cannot run this Python API.
