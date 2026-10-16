# AI Personal Assistant

## Connect an inbox through Nylas

Before starting, make sure `.env` has `NYLAS_CLIENT_ID`, `NYLAS_API_KEY`, `NYLAS_API_URI`, and `EMAIL` set. In the Nylas Dashboard, register this callback URI:

```text
http://localhost:5010/oauth/exchange
```

Start the local authentication helper:

```sh
uv sync
uv run --env-file .env python main.py
```

Then open `http://localhost:5010/nylas/auth` in your browser and approve access with your email provider. The helper exchanges Nylas's one-time authorization code for a grant ID and displays it. Add that ID as `NYLAS_GRANT_ID` in `.env`, then restart the helper.

If `NYLAS_GRANT_ID` is already set, `/nylas/auth` displays the configured ID instead of starting another login.

To view a preview of the five most recent emails, open `http://localhost:5010/nylas/recent-emails`. The response includes each email's sender, subject, received time, unread status, and snippet.

## Receive email webhooks

Start the isolated webhook receiver from the project folder:

```sh
uv run --env-file .env python webhook_receiver.py
```

It listens on port 8000 and exposes only `/events`. In a second terminal, start the Serveo tunnel:

```sh
ssh -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -R 80:localhost:8000 serveo.net
```

Copy the public HTTPS URL printed by Serveo into `SERVER_URL` in `.env`. In the Nylas Dashboard, create a webhook for `message.created` with this URL:

```text
SERVER_URL/events
```

Nylas first calls `GET /events` with a challenge; the receiver echoes it to confirm the endpoint. After the webhook is created, copy its secret into `NYLAS_WEBHOOK_SECRET` in `.env` and restart the receiver. Each `POST /events` is checked against its `X-Nylas-Signature` before the raw JSON is saved under `requests/events/`. Those files are ignored by Git because they can contain email data.

## Try an OpenAI API call

Set `OPENAI_API_KEY` in `.env`, then run the standalone quickstart:

```sh
uv run --env-file .env python week2/openai_quickstart.py
```

It sends a short prompt to the OpenAI Responses API and prints the model's reply. API usage may incur charges.

To classify a fictional email into Pydantic-validated fields, run:

```sh
uv run --env-file .env python week2/structured_output.py
```
