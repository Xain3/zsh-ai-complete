#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=infra/gce/common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

suffix="$(date -u +%Y%m%d-%H%M%S)-${RANDOM}"
builder="${GCP_ENV_PREFIX}-build-${suffix}"
builder_tag="${GCP_ENV_PREFIX}-image-builder"
build_network="${GCP_ENV_PREFIX}-img-vpc-${suffix}"
build_subnet="${GCP_ENV_PREFIX}-img-subnet-${suffix}"
firewall="${GCP_ENV_PREFIX}-build-iap-${suffix}"
image_name="${GCP_ENV_PREFIX}-runner-${suffix}"
firewall_created=0
builder_may_exist=0
subnet_may_exist=0
network_may_exist=0

cleanup() {
  local status=$?
  trap - EXIT
  if (( builder_may_exist )); then
    gcp compute instances delete "${builder}" --zone="${GCP_ZONE}" --quiet >/dev/null 2>&1 || \
      echo "Warning: could not delete temporary builder ${builder}." >&2
  fi
  if (( firewall_created )); then
    gcp compute firewall-rules delete "${firewall}" --quiet >/dev/null 2>&1 || \
      echo "Warning: could not delete temporary firewall ${firewall}." >&2
  fi
  if (( subnet_may_exist )); then
    gcp compute networks subnets delete "${build_subnet}" --region="${GCP_REGION}" --quiet >/dev/null 2>&1 || \
      echo "Warning: could not delete temporary subnet ${build_subnet}." >&2
  fi
  if (( network_may_exist )); then
    gcp compute networks delete "${build_network}" --quiet >/dev/null 2>&1 || \
      echo "Warning: could not delete temporary VPC ${build_network}." >&2
  fi
  exit "${status}"
}
trap cleanup EXIT

printf 'This builds a runner image in project %s using a temporary VM with apt egress.\n' "${GCP_PROJECT_ID}"
read -r -p "Type BUILD ${GCP_ENV_PREFIX} to continue: " confirmation
[[ "${confirmation}" == "BUILD ${GCP_ENV_PREFIX}" ]] || { echo 'Cancelled.'; exit 1; }

gcp services enable compute.googleapis.com

# Use a temporary VPC so an existing default-allow-ssh rule cannot expose the
# builder. The builder has an ephemeral external IP only for apt downloads.
network_may_exist=1
gcp compute networks create "${build_network}" --subnet-mode=custom --bgp-routing-mode=regional
subnet_may_exist=1
gcp compute networks subnets create "${build_subnet}" \
  --network="${build_network}" --region="${GCP_REGION}" --range="${GCP_BUILD_SUBNET_RANGE}"
firewall_created=1
gcp compute firewall-rules create "${firewall}" \
  --network="${build_network}" \
  --direction=INGRESS --priority=1000 --action=ALLOW \
  --rules=tcp:22 --source-ranges=35.235.240.0/20 \
  --target-tags="${builder_tag}"

builder_may_exist=1
create_args=(
  compute instances create "${builder}"
  --zone="${GCP_ZONE}"
  --machine-type=e2-medium
  --subnet="${build_subnet}"
  --image-family=ubuntu-2404-lts-amd64
  --image-project=ubuntu-os-cloud
  --boot-disk-size=20GB
  --boot-disk-type=pd-balanced
  --tags="${builder_tag}"
  --metadata=disable-legacy-endpoints=true
  --no-service-account
  --no-scopes
  --quiet
)
gcp "${create_args[@]}"

repo_root="$(cd -- "${GCE_DIR}/../.." && pwd)"
gcp compute scp --zone="${GCP_ZONE}" --tunnel-through-iap \
  "${repo_root}/benchmarks/test_commands.py" \
  "${repo_root}/benchmarks/test_commands_remote.py" \
  "${GCE_DIR}/image-bootstrap.sh" \
  "${builder}:/tmp/"

ready=0
for attempt in $(seq 1 30); do
  if gcp compute ssh "${builder}" --zone="${GCP_ZONE}" --tunnel-through-iap \
      --command='sudo bash /tmp/image-bootstrap.sh' --quiet; then
    ready=1
    break
  fi
  sleep 5
done
if (( ! ready )); then
  echo 'Could not finish image setup over IAP SSH. Check IAP access and Compute Engine SSH-key permissions.' >&2
  exit 1
fi

gcp compute instances stop "${builder}" --zone="${GCP_ZONE}" --quiet
gcp compute images create "${image_name}" \
  --source-disk="${builder}" --source-disk-zone="${GCP_ZONE}" \
  --family="${GCP_ENV_PREFIX}-runner" \
  --description='Ubuntu 24.04 image for the isolated command-test worker and controller.' \
  --labels=purpose=command-test-runner

printf '%s\n' "${image_name}" > "${GCE_DIR}/.image-name.tmp"
mv "${GCE_DIR}/.image-name.tmp" "${GCE_DIR}/.image-name"
printf '\nCreated image: %s\n' "${image_name}"
printf 'The temporary builder VM and its IAP firewall rule will now be removed.\n'
