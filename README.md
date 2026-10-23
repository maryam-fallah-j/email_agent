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

This command starts the webhook server on port 8000 and the local review page
on port 8001. The webhook server exposes only `/events`. In a second terminal,
start the Serveo tunnel:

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
overrides the default `gpt-6-astra`. API usage may incur charges. This terminal
command only classifies; inbox actions are available through the local review
page described below. Prompts live in `prompts.py`.

The bundled sample uses `learner@example.com`; it will be skipped unless
`EMAIL` matches. There is no need to change your real account configuration
just to validate that sample.

Run the offline checks using the standard library (no new dependency):

```sh
uv run python -m unittest -v test_spam_workflow test_email_review
```

## Review results and confirm an action

Start the receiver as above, then open **http://127.0.0.1:8001**. Stop any old
receiver process with Ctrl+C before starting the updated one. Keep the tunnel
pointing to **port 8000**; do not tunnel the review port.

The two servers share one in-memory review workflow:

1. A signed, valid new email event is saved before classification starts.
2. Messages from the single sender matching `EMAIL` are classified in the
   background. Other senders are marked as skipped.
3. Refresh the page to see `spam` or `not_spam` and the confidence score.
4. For spam, choose **Delete…** to open the confirmation page. Check the
   approval box and choose **Confirm deletion** to send the Nylas request.
   **Cancel and return** leaves the message alone.

Older saved captures appear when the receiver starts. They wait for you to
choose **Classify email**, so restarting does not trigger paid API calls for
all historical email. Classification sends the message content to OpenAI.
Failed classifications can be retried from the page. Duplicate deliveries
do not trigger another classification for unchanged content.

The server requires a current spam result, a matching test sender and grant
ID, and a single-use confirmation tied to that email. Browser requests also
require a local origin and a form token. These checks prevent the public
webhook endpoint from being used to delete messages. The review page displays
email text as escaped text, never executable email HTML.

Deletion uses the Nylas SDK's ordinary `messages.destroy` operation, without
enabling hard delete. Nylas documents ordinary deletion as moving the message
to Trash: [Nylas delete-message reference](https://developer.nylas.com/docs/reference/api/messages/delete-message/).
Your local JSON capture is retained. If Nylas fails or times out, the page
reports that the result is unknown; inspect the inbox before trying further
actions. The app does not retry deletion automatically.

Review results and confirmations reset when the process restarts. This is a
local learning app; keep the review server on loopback and use a single
process. Sharing or deploying the review page needs proper user authentication
and persistent action tracking first.

To run the same receiver and review page in Docker:

```sh
docker compose up --build
```

Compose reads `.env`, binds both ports to the local machine only, and keeps
captures in your existing `requests/events/` folder through a bind mount. Run
the OAuth helper separately when connecting an account for the first time.

## Practice FastAPI with a fictional email

This exercise runs independently on port 8002, so it does not interrupt the
inbox app. No API key, tunnel, or email account is needed.

In one terminal:

```sh
uv run uvicorn fastapi_exercise:app --host 127.0.0.1 --port 8002 --reload
```

Open **http://127.0.0.1:8002/docs** and try `POST /summarize`, or send the bundled
fictional request from another terminal:

```sh
uv run python exercise_request.py
```

The response contains the subject and a word count:

```json
{"subject": "Project check-in", "word_count": 6}
```

Trace what happens: Uvicorn accepts the HTTP request; FastAPI finds the route;
Pydantic checks `subject` and `body`; the handler computes the count; FastAPI
returns the typed response as JSON. In the docs, omit `body` or send an empty
string to see a `422` validation response. The calculation is deliberately
simple so you can focus on how requests and responses work.
