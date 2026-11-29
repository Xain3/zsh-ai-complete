#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=infra/gce/common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

prefix="${GCP_ENV_PREFIX}"
controller="${prefix}-controller"
worker="${prefix}-worker"
controller_disk="${prefix}-results"
worker_disk="${prefix}-scratch"
image_name=''
if [[ -f "${GCE_DIR}/.image-name" ]]; then
  image_name="$(<"${GCE_DIR}/.image-name")"
fi

cat <<EOF
This removes the ${prefix} controller and worker VMs, the controller results
disk, the worker scratch disk, the private network/firewall/address, and the
locally recorded custom image${image_name:+ (${image_name})} in project ${GCP_PROJECT_ID}.
Export and verify all result files before continuing.
EOF
read -r -p "Type DELETE ${prefix} to continue: " confirmation
[[ "${confirmation}" == "DELETE ${prefix}" ]] || { echo 'Cancelled.'; exit 1; }

gcp compute instances delete "${worker}" --zone="${GCP_ZONE}" --quiet
gcp compute instances delete "${controller}" --zone="${GCP_ZONE}" --quiet
# Worker scratch is auto-deleted with its VM. Delete controller results only
# at this explicit cleanup step, after the export check above.
gcp compute disks delete "${controller_disk}" --zone="${GCP_ZONE}" --quiet
gcp compute addresses delete "${prefix}-controller-ip" --region="${GCP_REGION}" --quiet
for rule in iap-ssh worker-controller-https worker-egress-controller worker-deny-egress controller-deny-egress; do
  gcp compute firewall-rules delete "${prefix}-${rule}" --quiet
done
gcp compute networks subnets delete "${GCP_SUBNET_NAME}" --region="${GCP_REGION}" --quiet
gcp compute networks delete "${GCP_NETWORK_NAME}" --quiet
if [[ -n "${image_name}" ]]; then
  gcp compute images delete "${image_name}" --quiet
fi
rm -f "${GCE_DIR}/.image-name"
echo "Removed the ${prefix} GCE environment. Local secrets in ${GCE_DIR}/secrets were retained; remove them separately after you no longer need them."
