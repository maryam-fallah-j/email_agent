# Email Agent

An AI email assistant that turns new messages into **searchable evidence, structured
summaries, and spam review results**. I built it with Python and FastAPI, Nylas
webhooks, OpenAI, PostgreSQL with pgvector, and Docker. The cloud version runs on
Google Cloud Run with Supabase-hosted PostgreSQL.

The current scope is deliberately small: one connected inbox and up to two exact
test senders. The cloud pages are read-only. A separate local review workflow
requires explicit confirmation before deleting an email.

## What it does

- Verifies Nylas webhook signatures, validates email events with Pydantic, and
  stores accepted events durably before processing them.
- Extracts each allowed email's category, priority, summary, and reply need;
  separately labels it `spam` or `not_spam` with a model confidence estimate.
- Embeds email passages for meaning-based search and answers questions with
  cited passages from saved emails.

```mermaid
flowchart LR
    Inbox[Email inbox] --> Nylas[Nylas webhook]
    Nylas --> API[FastAPI: signature + sender checks]
    API --> DB[(Supabase PostgreSQL)]
    DB --> AI[OpenAI: extraction, spam, embeddings]
    AI --> DB
    DB --> Views[Read-only search and results pages]
```

## Demo

These screenshots are rendered from the app's templates with **fictional email
data**. They contain no real messages or credentials.

| Structured email result | Spam result |
| --- | --- |
| ![Fictional meeting email with category, priority, summary, and reply need](docs/demo-structured.png) | ![Fictional spam email with label and model confidence](docs/demo-spam.png) |

To try the code locally, copy `.env.example` to `.env`, supply your own credentials,
and run `docker compose up --build`. The setup steps below explain Nylas, local
review, and optional Cloud Run deployment. Run offline tests with `uv run pytest -q`;
database integration tests require a separate `TEST_DATABASE_URL`.

This project grew from a seven-week AI engineering exercise. I used the
[instructor's reference project](https://github.com/lindseypeng/ai-personal-assistant)
to guide the weekly topics; the app in this repository has its own implementation.
See [LICENSE](LICENSE) for reuse terms.

## Project structure

```text
email_agent/
├── app/
│   ├── api/
│   │   ├── auth.py                  # Nylas login helper
│   │   ├── local_webhook.py         # Local signed webhook server
│   │   ├── local_review.py          # Local review and knowledge pages
│   │   └── cloud.py                 # Cloud Run routes
│   ├── email/
│   │   ├── models.py                # Typed email events
│   │   ├── repository.py            # Store and search email passages
│   │   ├── spam_classifier.py       # Spam classification
│   │   ├── structured_output.py      # Category, priority, summary, reply flag
│   │   └── cloud_ingestion.py       # Durable cloud webhook processing
│   ├── knowledge/
│   │   ├── models.py                # Search and answer types
│   │   └── service.py               # Embedding, retrieval, cited answers
│   ├── inbox_review/
│   │   └── workflow.py              # Review results and confirm actions
│   ├── storage/
│   │   └── database.py              # PostgreSQL schema and connection
│   ├── templates/
│   │   ├── email_review.html
│   │   ├── email_knowledge.html
│   │   ├── email_analyses.html       # Cloud structured results
│   │   └── email_spam.html           # Cloud read-only spam results
│   └── prompts.py                   # Prompts in one place
├── scripts/
│   ├── inbox_import.py              # Manual; never runs on startup
│   └── deploy_cloudrun.sh
├── tests/                            # Fictional emails and mocked APIs
│   ├── test_cloud.py
│   ├── test_email_review.py
│   ├── test_inbox_import.py
│   ├── test_rag.py
│   ├── test_structured_output.py
│   └── test_spam_workflow.py
├── exercises/                        # Standalone learning examples
│   ├── fastapi_exercise.py
│   └── exercise_request.py
├── samples/
│   └── sample_email.json
├── docs/
│   ├── cloud_run_deployment.md
│   ├── demo-structured.png          # Fictional template screenshot
│   └── demo-spam.png                # Fictional template screenshot
├── requests/
│   └── events/                      # Local captures; ignored by Git
├── .env                             # Local secrets; ignored by Git
├── .env.example
├── .dockerignore
├── .gcloudignore
├── .gitignore
├── AGENTS.md
├── LICENSE
├── README.md
├── Dockerfile
├── compose.yaml
├── cloudrun.env.yaml.example
├── pyproject.toml
└── uv.lock
```

Package `__init__.py` files are omitted from this overview. Keep real credentials
only in `.env`. The manual Inbox importer is separate from normal app startup;
running it reads Inbox content and sends passages to OpenAI for embeddings.

## Cloud deployment

The Cloud Run entry point adds password-protected email search, signed Nylas webhooks,
Supabase-compatible storage and durable processing recovery. See
[the Cloud Run deployment guide](docs/cloud_run_deployment.md)
for the deployment setup and verification. Local Docker Compose keeps the existing
two-port review workflow. The cloud service exposes read-only search, answers, and structured results.

New allowed emails are also classified as `spam` or `not_spam` by the existing
spam classifier. The result and model confidence are saved in `spam_analyses` and
shown on the password-protected `/spam` page. The cloud page has no delete action.
Only new webhook captures are classified automatically; previous messages are
not processed again just by deploying this feature. Classification uses OpenAI
and may incur API charges.

New, signed `message.created` events from the configured grant and either allowed
sender are also sent to the OpenAI model for four structured fields: category
(meeting, task, information, other), priority (low, normal, high), a short summary,
and whether a reply is needed. Results are saved in the `email_analyses` table and
shown at `/analyses`, linked from `/knowledge`. The page uses the same password.
Analysis does not send or change email. It runs for new webhook captures; already
processed messages are not automatically reprocessed. This is separate from spam
classification and does not grant access to the whole Inbox.

## Connect an inbox through Nylas

Before starting, make sure `.env` has `NYLAS_CLIENT_ID`, `NYLAS_API_KEY`,
`NYLAS_API_URI`, and `EMAIL` set. Optional `SECOND_SENDER_EMAIL` allows one more
exact sender within the same connected inbox; it does not connect another
account. In the Nylas Dashboard, register this callback URI:

```text
http://localhost:5010/oauth/exchange
```

Start the local authentication helper:

```sh
uv sync
uv run --env-file .env python -m app.api.auth
```

Then open `http://localhost:5010/nylas/auth` in your browser and approve access with your email provider. The helper exchanges Nylas's one-time authorization code for a grant ID and displays it. Add that ID as `NYLAS_GRANT_ID` in `.env`, then restart the helper.

If `NYLAS_GRANT_ID` is already set, `/nylas/auth` displays the configured ID instead of starting another login.

To view a preview of the five most recent emails, open `http://localhost:5010/nylas/recent-emails`. The response includes each email's sender, subject, received time, unread status, and snippet.

## Email search and grounded answers

To import every message currently in your connected Inbox into local search, run
`docker compose exec app uv run --no-sync python -m scripts.inbox_import` after Compose is up.
The command reads the Inbox through Nylas, stores passages in PostgreSQL, and sends
those passages to OpenAI for embeddings. It prints counts without email content and
can be rerun to resume failed embeddings. It does not change messages in the inbox.
Unlike automatic webhook indexing, this explicit import includes all Inbox senders.

The [Week 4 reference](https://github.com/lindseypeng/ai-personal-assistant/tree/week-4)
inspired the RAG design; this implementation searches captured emails rather than apartment listings. The sender testing
filter and explicit inbox-action approval remain in place.

`docker compose up --build` starts PostgreSQL 17 with pgvector and the two-port app.
Set `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, and `DATABASE_URL` in `.env`
(see `.env.example`). Compose supplies the container database hostname automatically;
local `uv` commands use the `localhost` URL. The database has a persistent named volume
and binds only to localhost. Startup enables pgvector and creates missing tables and
the HNSW cosine index. `create_all` does not migrate existing tables; future schema
changes will require a migration.

If port 5432 is already occupied, set `POSTGRES_PORT=5433` and use port 5433 in
the local `DATABASE_URL`; the container's internal database port stays 5432.

Open **http://127.0.0.1:8001/knowledge** to search by meaning or ask with sources.
The JSON endpoints `POST /api/search` and `POST /api/ask` accept `question`, `limit`
(1–10), optional exact `sender`, and `min_similarity` (0–1, default 0.3).
Requests require `Origin: http://127.0.0.1:8001` (or localhost) and an
`X-CSRF-Token` matching the token in the local knowledge page's hidden form field.
Search returns numbered passages, email/chunk IDs, subjects, senders, and similarity.
Ask returns `answer` with inline `[n]` references and the corresponding `sources`.
These routes exist only on the local review server, never on public port 8000.

Verified, typed `message.created` events are captured on disk and saved to PostgreSQL
before embedding. Only the configured `NYLAS_GRANT_ID` and senders matching `EMAIL`
or optional `SECOND_SENDER_EMAIL` are indexed. HTML is converted to plain text,
split into bounded overlapping passages, and embedded with
`text-embedding-3-small` (1536 dimensions).
Embedding uses OpenAI; the retrieved passages and question are sent to the answer
model configured by `OPENAI_MODEL`. Generation uses `store=False`. There are no new
data sources or automatic email/calendar actions.

Duplicate events reuse stored vectors. Changed content replaces old passages.
Failed embeddings remain pending and are excluded from search. Database failures
return 503 after retaining the raw capture, allowing Nylas retries. Startup does not
make paid calls or automatically replay captures. To explicitly index existing captures
or retry pending embeddings, run `uv run --env-file .env python -m app.knowledge.service --backfill`
(inside Docker: `docker compose exec app uv run --no-sync python -m app.knowledge.service --backfill`).
Backfill uses the same account/sender filter and reports counts without private content.

No retrieved evidence produces a fixed abstention without calling the answer model.
The model is instructed to abstain for unsupported questions. Invalid or mismatched
citations fail closed instead of returning an answer with fabricated sources. Citation
validation checks source references; factual support still depends on the model, so
the complete retrieved passages are shown for review. Similarity is a retrieval score,
not factual confidence, and its threshold may need tuning on your own sample questions.

Tests: `uv run pytest`. The offline suite uses fictional emails and mocked OpenAI.
Set `TEST_DATABASE_URL` to an isolated PostgreSQL database with pgvector to also run
the integration checks for persistence, cosine ranking, filters, failure recovery, and
RAG citation mapping. Each integration test creates and removes its own schema.
Without that variable the four database checks are skipped. No tests call real OpenAI
or perform inbox actions.

## Receive email webhooks

Start the isolated webhook receiver from the project folder:

```sh
uv run --env-file .env python -m app.api.local_webhook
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

## Parse and classify saved emails

`app/email/models.py` validates the event and its nested email fields. The receiver
now validates signed events before saving them. Restart the receiver to load
this change; the existing tunnel and webhook URL can stay as they are.

First, validate the fictional sample locally (no API call):

```sh
uv run --env-file .env python -m app.email.spam_classifier samples/sample_email.json --validate-only
```

You can use the same command with a JSON path from `requests/events/`.
Validation does not print the email's private contents.

To classify one of your own test messages:

```sh
uv run --env-file .env python -m app.email.spam_classifier requests/events/<filename>.json
```

Replace `<filename>` with an actual saved filename. Only events of type
`message.created` with one sender matching `EMAIL` or `SECOND_SENDER_EMAIL` are
classified; other senders are skipped without an API call. This is a testing
guard, not sender authentication. Send yourself fictional test messages for
this exercise.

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
uv run python -m unittest -v tests.test_spam_workflow tests.test_email_review
```

## Review results and confirm an action

Start the receiver as above, then open **http://127.0.0.1:8001**. Stop any old
receiver process with Ctrl+C before starting the updated one. Keep the tunnel
pointing to **port 8000**; do not tunnel the review port.

The two servers share one in-memory review workflow:

1. A signed, valid new email event is saved before classification starts.
2. Messages from either configured test sender are classified in the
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

Deleting requires a current spam result, a matching primary `EMAIL` sender and
grant ID, and a single-use confirmation tied to that email. Browser requests also
require a local origin and a form token. These checks prevent the public
webhook endpoint from being used to delete messages. The review page displays
email text as escaped text, never executable email HTML.
The second sender can be classified but is not eligible for local deletion.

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
uv run uvicorn exercises.fastapi_exercise:app --host 127.0.0.1 --port 8002 --reload
```

Open **http://127.0.0.1:8002/docs** and try `POST /summarize`, or send the bundled
fictional request from another terminal:

```sh
uv run python exercises/exercise_request.py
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
