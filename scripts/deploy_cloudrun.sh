#!/usr/bin/env bash
# Explicit deployment only: bash scripts/deploy_cloudrun.sh PROJECT_ID [REGION] [SERVICE]
set -euo pipefail
cd "$(dirname "$0")/.."

project_id=${1:?Usage: bash scripts/deploy_cloudrun.sh PROJECT_ID [REGION] [SERVICE]}
region=${2:-europe-west1}
service=${3:-email-agent}
runtime_account="email-agent-run@${project_id}.iam.gserviceaccount.com"

command -v gcloud >/dev/null || { echo "Install the Google Cloud CLI first." >&2; exit 1; }
test -f cloudrun.env.yaml || { echo "Copy cloudrun.env.yaml.example to cloudrun.env.yaml and fill in your settings." >&2; exit 1; }

# Preflight reads only. The setup in docs/cloud_run_deployment.md creates these secrets and their grants.
for secret in email-agent-database-url email-agent-openai-key email-agent-app-password email-agent-webhook-secret; do
  gcloud secrets describe "$secret" --project "$project_id" >/dev/null
done
gcloud iam service-accounts describe "$runtime_account" --project "$project_id" >/dev/null

gcloud run deploy "$service" --project "$project_id" --region "$region" \
  --source . --port 8080 --allow-unauthenticated --no-cpu-throttling \
  --min-instances 0 --max-instances 1 --concurrency 4 --timeout 300 \
  --service-account "$runtime_account" --env-vars-file cloudrun.env.yaml \
  --set-secrets "DATABASE_URL=email-agent-database-url:latest,OPENAI_API_KEY=email-agent-openai-key:latest,APP_PASSWORD=email-agent-app-password:latest,NYLAS_WEBHOOK_SECRET=email-agent-webhook-secret:latest"

service_url=$(gcloud run services describe "$service" --project "$project_id" --region "$region" --format='value(status.url)')
gcloud run services update "$service" --project "$project_id" --region "$region" \
  --update-env-vars "APP_ORIGIN=$service_url"

# Reuse the exact deployed image for durable-capture recovery, without another build.
image=$(gcloud run services describe "$service" --project "$project_id" --region "$region" --format='value(spec.template.spec.containers[0].image)')
gcloud run jobs deploy "${service}-retry" --project "$project_id" --region "$region" \
  --image "$image" --command uv --args run,--no-sync,python,-m,app.email.cloud_ingestion,--retry-pending \
  --tasks 1 --parallelism 1 --max-retries 0 --task-timeout 900 \
  --service-account "$runtime_account" --env-vars-file cloudrun.env.yaml \
  --set-secrets "DATABASE_URL=email-agent-database-url:latest,OPENAI_API_KEY=email-agent-openai-key:latest"

echo "Search: $service_url/knowledge"
echo "Nylas webhook: $service_url/events"
echo "Retry job: ${service}-retry (see docs/cloud_run_deployment.md to schedule it)"
