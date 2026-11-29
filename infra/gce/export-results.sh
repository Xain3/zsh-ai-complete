#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=infra/gce/common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

if [[ $# -ne 2 ]]; then
  echo "Usage: $0 result-basename destination-directory" >&2
  echo 'Example: $0 remote-results.jsonl ./exported-results' >&2
  exit 2
fi
basename="$1"
destination="$(mkdir -p -- "$2" && cd -- "$2" && pwd)"
if [[ "${basename}" != *.jsonl || "${basename}" == */* ]]; then
  echo 'result-basename must be a plain .jsonl filename.' >&2
  exit 2
fi
controller="${GCP_ENV_PREFIX}-controller"
for suffix in '' '.summary.json' '.environment.json' '.attempts.jsonl'; do
  source_path="/mnt/test-results/${basename}${suffix}"
  target_path="${destination}/${basename}${suffix}"
  [[ ! -e "${target_path}" ]] || { echo "Refusing to overwrite ${target_path}" >&2; exit 2; }
  gcp compute scp --zone="${GCP_ZONE}" --tunnel-through-iap \
    "${controller}:${source_path}" "${target_path}"
done
echo "Exported result journal and metadata to ${destination}"
