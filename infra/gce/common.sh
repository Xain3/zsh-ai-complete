#!/usr/bin/env bash
set -euo pipefail

GCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="${GCE_DIR}/config.env"
if [[ ! -f "${CONFIG_FILE}" ]]; then
  printf 'Missing %s. Copy config.env.example to config.env and set GCP_PROJECT_ID.\n' "${CONFIG_FILE}" >&2
  exit 2
fi
# config.env is a local shell config file. Keep it private and do not source
# files supplied by untrusted users.
# shellcheck source=/dev/null
source "${CONFIG_FILE}"

: "${GCP_PROJECT_ID:?Set GCP_PROJECT_ID in infra/gce/config.env}"
if [[ "${GCP_PROJECT_ID}" == 'your-project-id' ]]; then
  printf 'Replace the sample GCP_PROJECT_ID in infra/gce/config.env before continuing.\n' >&2
  exit 2
fi
GCP_REGION="${GCP_REGION:-europe-west9}"
GCP_ZONE="${GCP_ZONE:-europe-west9-a}"
GCP_ENV_PREFIX="${GCP_ENV_PREFIX:-cmdtest}"
GCP_BUILD_SUBNET_RANGE="${GCP_BUILD_SUBNET_RANGE:-10.254.0.0/28}"
GCP_NETWORK_NAME="${GCP_NETWORK_NAME:-${GCP_ENV_PREFIX}-vpc}"
GCP_SUBNET_NAME="${GCP_SUBNET_NAME:-${GCP_ENV_PREFIX}-subnet}"
GCP_SUBNET_RANGE="${GCP_SUBNET_RANGE:-10.42.0.0/24}"
GCP_CONTROLLER_IP="${GCP_CONTROLLER_IP:-10.42.0.10}"
GCP_CONTROLLER_MACHINE_TYPE="${GCP_CONTROLLER_MACHINE_TYPE:-e2-standard-2}"
GCP_WORKER_MACHINE_TYPE="${GCP_WORKER_MACHINE_TYPE:-e2-standard-2}"
GCP_BOOT_DISK_GB="${GCP_BOOT_DISK_GB:-30}"
GCP_CONTROLLER_RESULTS_DISK_GB="${GCP_CONTROLLER_RESULTS_DISK_GB:-100}"
GCP_WORKER_SCRATCH_DISK_GB="${GCP_WORKER_SCRATCH_DISK_GB:-20}"

if ! command -v gcloud >/dev/null 2>&1; then
  printf 'gcloud is required on the local machine. Install the Google Cloud CLI and authenticate first.\n' >&2
  exit 2
fi
if [[ ! "${GCP_ENV_PREFIX}" =~ ^[a-z][a-z0-9-]{0,19}$ ]]; then
  printf 'GCP_ENV_PREFIX must start with a lowercase letter and contain at most 20 lowercase letters, digits, or hyphens.\n' >&2
  exit 2
fi

gcp() {
  gcloud --project="${GCP_PROJECT_ID}" "$@"
}
