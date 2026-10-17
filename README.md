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

## Parse and classify saved emails

`email_models.py` validates the event and its nested email fields. The receiver
now validates signed events before saving them. Restart the receiver to load
this change; the existing tunnel and webhook URL can stay as they are.

First, validate the fictional sample locally (no API call):

```sh
uv run --env-file .env python spam_workflow.py sample_email.json --validate-only
```

You can use the same command with a JSON path from `requests/events/`.
Validation does not print the email's private contents.

To classify one of your own test messages:

```sh
uv run --env-file .env python spam_workflow.py requests/events/<filename>.json
```

Replace `<filename>` with an actual saved filename. Only events of type
`message.created` with a single sender matching `EMAIL` are classified; other
senders are skipped without an API call. This is a testing guard, not sender
authentication. Send yourself fictional test messages for this exercise.

The command sends the sender, subject, body, and snippet to OpenAI and prints
`category` (`spam` or `not_spam`) and `confidence` (0–1). Confidence is the
model's self-assessment, not a calibrated probability. `OPENAI_MODEL` optionally
overrides the default `gpt-6-astra`. API usage may incur charges. No inbox
actions are implemented, and classification does not run automatically on
incoming webhooks yet. Prompts live in `prompts.py`.

The bundled sample uses `learner@example.com`; it will be skipped unless
`EMAIL` matches. There is no need to change your real account configuration
just to validate that sample.

Run the offline checks using the standard library (no new dependency):

```sh
uv run python -m unittest -v test_spam_workflow
```
