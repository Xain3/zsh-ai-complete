#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=infra/gce/common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

secret_dir="${GCE_DIR}/secrets"
for file in controller-ca.crt controller.crt controller.key worker.token; do
  [[ -f "${secret_dir}/${file}" ]] || { echo "Missing ${secret_dir}/${file}; run prepare-secrets.sh first." >&2; exit 2; }
done
controller="${GCP_ENV_PREFIX}-controller"
worker="${GCP_ENV_PREFIX}-worker"

gcp compute scp --zone="${GCP_ZONE}" --tunnel-through-iap \
  "${secret_dir}/controller.crt" "${secret_dir}/controller.key" "${secret_dir}/worker.token" \
  "${controller}:~/"
gcp compute ssh "${controller}" --zone="${GCP_ZONE}" --tunnel-through-iap \
  --command='sudo install -d -m 0700 /etc/test-runner && sudo install -m 0644 ~/controller.crt /etc/test-runner/controller.crt && sudo install -m 0600 ~/controller.key /etc/test-runner/controller.key && sudo install -m 0600 ~/worker.token /etc/test-runner/worker.token && rm -f ~/controller.crt ~/controller.key ~/worker.token'

gcp compute scp --zone="${GCP_ZONE}" --tunnel-through-iap \
  "${secret_dir}/controller-ca.crt" "${secret_dir}/worker.token" \
  "${worker}:~/"
gcp compute ssh "${worker}" --zone="${GCP_ZONE}" --tunnel-through-iap \
  --command='sudo install -d -m 0700 /etc/test-runner && sudo install -m 0644 ~/controller-ca.crt /etc/test-runner/controller-ca.crt && sudo install -m 0600 ~/worker.token /etc/test-runner/worker.token && rm -f ~/controller-ca.crt ~/worker.token'

echo 'Installed controller/worker TLS material. The CA private key remains local.'
