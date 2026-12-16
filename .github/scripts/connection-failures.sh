#!/usr/bin/env bash
# Collect the retried requests in a job's log: connections refused, reset or timed
# out, and 429/5xx responses, as bcdata logs them (WFS and catalogue requests, in the
# LOG_FORMAT of bcdata's CLI). Connections from GitHub-hosted runners to BC government
# servers are at times blocked for minutes (#264); this keeps a record, to show how
# often, to which hosts, and whether blocks follow runner IPs.
# Shared with bcgov/bc2parquet (.github/scripts/connection-failures.sh there).
#
# Writes connection-failures.json (the job, the runner's IP and each retried request,
# none if no request was retried: connection-failures-report.yml counts jobs too),
# and a count per host and kind of failure to the step summary.
#
#   connection-failures.sh <log file>
set -euo pipefail

log="$1"
out=connection-failures.json
lines="$(grep -E ':(WARNING|ERROR):.*(retrying|Request to DataBC failed)' "$log" || true)"
ip="$(curl -sS --max-time 20 https://api.ipify.org 2>/dev/null || echo unknown)"

# one JSON object per retried request: its time, host and kind of failure
requests="$(if [ -n "$lines" ]; then echo "$lines"; fi | while IFS= read -r line; do
  host="$(grep -oE "(https?://|host=\\\\?')[A-Za-z0-9.-]+" <<< "$line" | head -1 \
    | sed -E "s#^(https?://|host=\\\\?')##")"
  # bcdata's HTTP errors don't name the host: its logger does (bcdata.wfs, bcdata.bcdc)
  [ -n "$host" ] || host="$(grep -oE ':(WARNING|ERROR):[A-Za-z0-9_.]+' <<< "$line" | cut -d: -f3)"
  failure="$(grep -oE "Connection refused|Connection reset|timed out|Remote end closed|Path does not exist|Name or service not known|Network is unreachable|HTTP error: [0-9]+" <<< "$line" | head -1)"
  # GDAL reports any failed read over HTTP (/vsicurl/) as "Path does not exist",
  # whatever the cause: not a missing file
  if [ "$failure" = "Path does not exist" ]; then failure="GDAL read failed"; fi
  jq -cn --arg time "${line:0:19}" --arg host "${host:-unknown}" \
    --arg failure "${failure:-other}" --arg line "$line" '$ARGS.named'
done | jq -s .)"

jq -n \
  --arg timestamp "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --argjson run_id "${GITHUB_RUN_ID}" --argjson run_attempt "${GITHUB_RUN_ATTEMPT}" \
  --arg workflow "${GITHUB_WORKFLOW}" --arg job "${GITHUB_JOB}" --arg runner_ip "${ip}" \
  --argjson requests "$requests" \
  '$ARGS.named' > "$out"

n="$(jq '.requests | length' "$out")"
if [ "$n" -eq 0 ]; then
  echo "No retried requests (runner IP ${ip})." >> "$GITHUB_STEP_SUMMARY"
  exit 0
fi
jq -r '
  "### Retried requests (runner IP \(.runner_ip))",
  "",
  "| Requests | Host | Failure |",
  "|---|---|---|",
  (.requests | group_by([.host, .failure]) | sort_by(-length)[]
    | "| \(length) | \(.[0].host) | \(.[0].failure) |")
' "$out" >> "$GITHUB_STEP_SUMMARY"
echo "::warning::${n} request(s) retried, from runner IP ${ip}: see the job summary"
