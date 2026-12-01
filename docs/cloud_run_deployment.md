# Week 5: deploy the email assistant

Follows the deployment topic in the instructor's [Week 5 branch](https://github.com/lindseypeng/ai-personal-assistant/tree/week-5).
The application keeps your email schema and Week 4 RAG pipeline. No new Python dependencies are required.

## What runs where

| Entry point | Purpose |
| --- | --- |
| `docker compose up --build` | Existing local webhook receiver on 8000 and confirmation/review UI on 8001 |
| Docker image default / `uv run --env-file .env python -m app.api.cloud` | One HTTP server on `0.0.0.0:$PORT` (8080 by default), suitable for Cloud Run |
| `uv run --env-file .env python -m app.email.cloud_ingestion --retry-pending` | Retry durable cloud captures whose processing did not complete |

The cloud service exposes password-protected `/` and `/knowledge`, with semantic search and grounded answers.
`/analyses` shows category, priority, summary, and reply need for newly processed allowed emails.
`/spam` shows the existing spam classifier's label and model confidence for newly
processed allowed emails. It is read-only and has no delete controls.
Use any username and the `APP_PASSWORD` from Secret Manager. `/api/search` and `/api/ask` need the same
password, an Origin matching the service URL, and the `X-CSRF-Token` from the knowledge page.
`GET /health` reveals only readiness of the running HTTP process; it does not perform a database query.
`GET /events?challenge=...` echoes Nylas's verification challenge. `POST /events` requires the Nylas HMAC signature.

Only the configured grant and `message.created` events from `EMAIL` or optional
`SECOND_SENDER_EMAIL` are accepted for indexing.
Their complete signed JSON is committed to `webhook_inbox` before a 200 response. Background processing
normalizes, chunks, embeds, runs structured and spam analysis, and stores the email, then marks the capture processed. Failures leave the capture
pending. Duplicate deliveries share a capture; concurrent processors serialize with a database lock.
No cloud code writes email captures to the container filesystem. Container restarts therefore do not erase
accepted events or searchable emails. Retry processing is idempotent and never sends, deletes, or modifies mail.

The cloud service does not expose local classification/deletion action routes. Existing action approvals depend on
local in-memory state and remain on the local review server. You can continue to use that server independently.
Avoid running both webhook receivers for the same inbox; switch the Nylas webhook URL when moving to cloud.

## Local container check

Set a unique `APP_PASSWORD` with at least 16 characters in the local `.env` for this check, as well as the
existing database, OpenAI, sender, grant and webhook settings. Keep `.env` private.

```sh
docker build -t email-agent:week5 .
docker run --rm --env-file .env --network host -e PORT=8080 email-agent:week5
```

On Linux, host networking lets the image reach PostgreSQL through your local `DATABASE_URL`
(including your existing port 5433 setting). Visit `http://127.0.0.1:8080/knowledge` and enter the password.
This host-networking command is for local Linux testing; Cloud Run supplies networking and HTTPS itself.
Production traffic must use HTTPS because browser Basic authentication sends the credential on each request.

## Supabase

Create a Supabase project near your Cloud Run region, for example in Europe. Copy the **Session pooler** URI
(port 5432) from Connect and add `?sslmode=require` (or `&sslmode=require` if it already has options).
Use the pooler's exact hostname, username and password; URL-encode special characters in the password.
Do not use a Supabase anon/publishable key as the database password.

```text
postgresql://postgres.PROJECT_REF:ENCODED_PASSWORD@POOLER_HOST:5432/postgres?sslmode=require
```

Startup enables pgvector and creates missing tables: `email_documents`, `email_chunks`, `webhook_inbox`.
It also enables row-level security without public policies on these tables, preventing access through
Supabase's public Data API roles. Use the owning database connection for the application; an anon JWT
cannot access these tables. Existing rows and schema are not migrated or deleted by startup.
The hosted database starts empty: local PostgreSQL emails do not automatically move into Supabase.
To import existing local captures, run the Week 4 backfill command against the hosted database only
when you intend to copy those emails there. New signed events need no backfill.

## Google Cloud setup

You need the Google Cloud CLI, a signed-in account, a project with billing, and permission to deploy.
Choose the intended project explicitly; do not reuse the instructor's project ID or secrets.

```sh
gcloud auth login
gcloud config set project YOUR_PROJECT_ID
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com cloudscheduler.googleapis.com
gcloud iam service-accounts create email-agent-run
```

Create four secrets in Secret Manager. Use its console to enter the values so they do not appear in shell history:

| Secret | Value |
| --- | --- |
| `email-agent-database-url` | Supabase session pooler URI with TLS |
| `email-agent-openai-key` | Your OpenAI API key |
| `email-agent-app-password` | Unique random password of at least 16 characters |
| `email-agent-webhook-secret` | Nylas webhook secret, or a random placeholder during initial webhook setup |

Grant the runtime account access to only those four secrets:

```sh
project_id=YOUR_PROJECT_ID
for secret in email-agent-database-url email-agent-openai-key email-agent-app-password email-agent-webhook-secret; do
  gcloud secrets add-iam-policy-binding "$secret" --project "$project_id" \
    --role roles/secretmanager.secretAccessor \
    --member "serviceAccount:email-agent-run@${project_id}.iam.gserviceaccount.com"
done
```

Your deployment identity also needs Cloud Run source-deployment and service-account impersonation permissions,
and the build account needs its documented source-builder permissions. If an organization restricts public
invocation, resolve that policy before deployment: Nylas must reach the signed `/events` route.
No Nylas API key is required in the cloud service because it never performs inbox actions.

Copy `cloudrun.env.yaml.example` to `cloudrun.env.yaml` and fill in your grant
ID and up to two test-sender addresses.
The second address is another sender in the same connected inbox, not another Nylas grant.
This file is excluded from Git, Docker context and Cloud Build uploads. Credentials go only in Secret Manager.
Then explicitly deploy:

```sh
bash scripts/deploy_cloudrun.sh YOUR_PROJECT_ID europe-west1 email-agent
```

The script builds/deploys the service and creates an `email-agent-retry` job from the same image.
It caps the service at one instance with no minimum and keeps CPU allocated for background processing.
This setting changes billing; Google Cloud, Supabase and OpenAI usage can incur charges. The script is
manual and does not run on Git pushes. Database pool size is bounded for the personal-app workload.

Create/update the Nylas webhook to use the printed `https://...run.app/events` URL. If a new webhook has a
new secret, add it as a new version of `email-agent-webhook-secret` in Secret Manager, then refresh the service:

```sh
gcloud run services update email-agent --region europe-west1 \
  --update-secrets NYLAS_WEBHOOK_SECRET=email-agent-webhook-secret:latest
```

Wait for the new revision to be ready before retiring the old tunnel/webhook. Do not print secrets into logs.
Changing other secrets similarly requires a revision update; environment secrets are loaded at instance start.
After rotating `APP_PASSWORD`, browsers may need to re-enter credentials and reload their form token.

## Recovery job and scheduling

Run a bounded retry manually:

```sh
gcloud run jobs execute email-agent-retry --region europe-west1 --wait
```

To recover automatically after interruptions, use Cloud Scheduler with an authenticated Cloud Run job invocation.
Create a separate invoker account and grant it invocation access to this job only:

```sh
project_id=YOUR_PROJECT_ID
gcloud iam service-accounts create email-agent-scheduler --project "$project_id"
gcloud run jobs add-iam-policy-binding email-agent-retry --project "$project_id" --region europe-west1 \
  --role roles/run.invoker --member "serviceAccount:email-agent-scheduler@${project_id}.iam.gserviceaccount.com"
gcloud scheduler jobs create http email-agent-retry --project "$project_id" --location europe-west1 \
  --schedule '*/15 * * * *' --time-zone Europe/Berlin --http-method POST \
  --uri "https://run.googleapis.com/v2/projects/${project_id}/locations/europe-west1/jobs/email-agent-retry:run" \
  --oauth-service-account-email "email-agent-scheduler@${project_id}.iam.gserviceaccount.com" \
  --oauth-token-scope https://www.googleapis.com/auth/cloud-platform
```

The job processes up to 100 pending captures per invocation, performs paid embedding, structured analysis, and spam classification calls only for work
still required, and exits unsuccessfully if any attempted capture fails. No periodic news pipeline is added:
your app receives email events; the scheduled job is only for recovery. Schema initialization performs no
OpenAI calls. Monitor repeated failures rather than leaving an invalid capture retrying indefinitely.

## Verify and roll back

Check `/health` returns 200, `/knowledge`, `/analyses`, and `/spam` without a password return 401, and unsigned `POST /events`
returns 401. Send a fictional test email from the configured sender, inspect the durable capture and chunks
in Supabase, and ask a question with citations. Restart the service and verify the email is still searchable.
Try an unsupported question and an empty sender filter. Confirm `/delete/...` returns 404 after authentication.

```sh
gcloud run services logs read email-agent --region europe-west1
gcloud run revisions list --service email-agent --region europe-west1
gcloud run services update-traffic email-agent --region europe-west1 --to-revisions PREVIOUS_REVISION=100
```

Rollback changes the running code, not the stored database data. Keep the schema backward compatible.
Pause the Scheduler job and update the retry job too if reverting ingestion behavior.
Keep raw captures private; define retention/backups in Supabase before extended use.

## Sources

- [Instructor Week 5 README](https://github.com/lindseypeng/ai-personal-assistant/blob/week-5/README.md)
- [Cloud Run container port](https://docs.cloud.google.com/run/docs/configuring/services/containers)
- [Cloud Run secrets](https://docs.cloud.google.com/run/docs/configuring/services/secrets)
- [Supabase database connections](https://supabase.com/docs/guides/database/connecting-to-postgres)

Tests use fictional mail and mocked OpenAI. Run `uv run pytest`; database checks require an isolated
`TEST_DATABASE_URL` with pgvector, never your application database.
