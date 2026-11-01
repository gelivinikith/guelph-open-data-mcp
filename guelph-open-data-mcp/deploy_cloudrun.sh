#!/usr/bin/env bash
# Deploy the Guelph Open Data MCP server to Google Cloud Run.
# Run from this folder in Google Cloud Shell (nothing to install there):  bash deploy_cloudrun.sh
set -euo pipefail

SERVICE="${SERVICE:-guelph-open-data-mcp}"
REGION="${REGION:-northamerica-northeast2}"   # Toronto
PROJECT="$(gcloud config get-value project 2>/dev/null)"
if [ -z "$PROJECT" ]; then echo "No project selected. Run: gcloud config set project YOUR_PROJECT_ID"; exit 1; fi
echo "Deploying $SERVICE to project $PROJECT in $REGION ..."

gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com

# Let the build account read the uploaded code, build the container and deploy it.
NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
for ROLE in roles/run.builder roles/cloudbuild.builds.builder roles/storage.objectViewer \
            roles/artifactregistry.writer roles/logging.logWriter; do
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:${NUMBER}-compute@developer.gserviceaccount.com" \
    --role="$ROLE" --condition=None >/dev/null
done

# Chat settings. Set ANTHROPIC_API_KEY in this shell first to switch the chat on:
#   read -s ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
# MCP_TOKEN keeps /mcp private. To keep your existing token, run:  export MCP_TOKEN=your-saved-token
# Otherwise a new one is generated (and the old one stops working).
MCP_TOKEN="${MCP_TOKEN:-$(openssl rand -hex 24)}"
# Question limits: each visitor 20 per 24 hours; the whole site 100 per hour.
ENV_VARS="RATE_LIMIT_PER_MINUTE=60,CHAT_VISITOR_LIMIT=${CHAT_VISITOR_LIMIT:-20},CHAT_VISITOR_HOURS=${CHAT_VISITOR_HOURS:-24}"
ENV_VARS="$ENV_VARS,CHAT_SERVICE_LIMIT=${CHAT_SERVICE_LIMIT:-100},CHAT_SERVICE_HOURS=${CHAT_SERVICE_HOURS:-1},MCP_TOKEN=$MCP_TOKEN"
if [ -n "${ANTHROPIC_API_KEY:-}" ]; then
  ENV_VARS="$ENV_VARS,ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY"
else
  echo "Note: ANTHROPIC_API_KEY is not set, so the chat page will say it isn't switched on yet."
fi

gcloud run deploy "$SERVICE" \
  --source . \
  --region "$REGION" \
  --allow-unauthenticated \
  --memory 1Gi --cpu 1 \
  --min-instances 0 --max-instances 1 \
  --concurrency 20 --timeout 120 \
  --set-env-vars "$ENV_VARS"

URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"
echo
echo "Health check: $(curl -s "$URL/healthz")"
echo "Public chat page: $URL"
echo "MCP endpoint (private): $URL/mcp"
echo "MCP token (keep it safe; needed to use /mcp): $MCP_TOKEN"
