#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=infra/gce/common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

if [[ $# -gt 1 ]]; then
  echo "Usage: $0 [custom-image-name]" >&2
  exit 2
fi
image_name="${1:-}"
if [[ -z "${image_name}" && -f "${GCE_DIR}/.image-name" ]]; then
  image_name="$(<"${GCE_DIR}/.image-name")"
fi
if [[ -z "${image_name}" ]]; then
  echo 'Build an image first with ./infra/gce/build-image.sh, or pass its image name.' >&2
  exit 2
fi

controller="${GCP_ENV_PREFIX}-controller"
worker="${GCP_ENV_PREFIX}-worker"
controller_disk="${GCP_ENV_PREFIX}-results"
worker_disk="${GCP_ENV_PREFIX}-scratch"
ssh_tag="${GCP_ENV_PREFIX}-iap-ssh"
controller_tag="${GCP_ENV_PREFIX}-controller"
worker_tag="${GCP_ENV_PREFIX}-worker"

gcp compute images describe "${image_name}" >/dev/null
printf 'This creates two VMs with boot disks, a results disk, a scratch disk, a private VPC, and firewall rules in project %s.\n' "${GCP_PROJECT_ID}"
read -r -p "Type CREATE ${GCP_ENV_PREFIX} to continue: " confirmation
[[ "${confirmation}" == "CREATE ${GCP_ENV_PREFIX}" ]] || { echo 'Cancelled.'; exit 1; }

gcp services enable compute.googleapis.com
gcp compute networks create "${GCP_NETWORK_NAME}" --subnet-mode=custom --bgp-routing-mode=regional
gcp compute networks subnets create "${GCP_SUBNET_NAME}" \
  --network="${GCP_NETWORK_NAME}" --region="${GCP_REGION}" --range="${GCP_SUBNET_RANGE}"

gcp compute firewall-rules create "${GCP_ENV_PREFIX}-iap-ssh" \
  --network="${GCP_NETWORK_NAME}" --direction=INGRESS --priority=1000 --action=ALLOW \
  --rules=tcp:22 --source-ranges=35.235.240.0/20 --target-tags="${ssh_tag}"
gcp compute firewall-rules create "${GCP_ENV_PREFIX}-worker-controller-https" \
  --network="${GCP_NETWORK_NAME}" --direction=INGRESS --priority=800 --action=ALLOW \
  --rules=tcp:8443 --source-tags="${worker_tag}" --target-tags="${controller_tag}"
gcp compute firewall-rules create "${GCP_ENV_PREFIX}-worker-egress-controller" \
  --network="${GCP_NETWORK_NAME}" --direction=EGRESS --priority=800 --action=ALLOW \
  --rules=tcp:8443 --destination-ranges="${GCP_CONTROLLER_IP}/32" --target-tags="${worker_tag}"
gcp compute firewall-rules create "${GCP_ENV_PREFIX}-worker-deny-egress" \
  --network="${GCP_NETWORK_NAME}" --direction=EGRESS --priority=900 --action=DENY \
  --rules=all --destination-ranges=0.0.0.0/0 --target-tags="${worker_tag}"
gcp compute firewall-rules create "${GCP_ENV_PREFIX}-controller-deny-egress" \
  --network="${GCP_NETWORK_NAME}" --direction=EGRESS --priority=900 --action=DENY \
  --rules=all --destination-ranges=0.0.0.0/0 --target-tags="${controller_tag}"

gcp compute addresses create "${GCP_ENV_PREFIX}-controller-ip" \
  --region="${GCP_REGION}" --subnet="${GCP_SUBNET_NAME}" \
  --addresses="${GCP_CONTROLLER_IP}"
gcp compute disks create "${controller_disk}" --zone="${GCP_ZONE}" \
  --size="${GCP_CONTROLLER_RESULTS_DISK_GB}GB" --type=pd-balanced
gcp compute disks create "${worker_disk}" --zone="${GCP_ZONE}" \
  --size="${GCP_WORKER_SCRATCH_DISK_GB}GB" --type=pd-balanced

gcp compute instances create "${controller}" \
  --zone="${GCP_ZONE}" --machine-type="${GCP_CONTROLLER_MACHINE_TYPE}" \
  --subnet="${GCP_SUBNET_NAME}" --private-network-ip="${GCP_CONTROLLER_IP}" --no-address \
  --image="${image_name}" --image-project="${GCP_PROJECT_ID}" \
  --boot-disk-size="${GCP_BOOT_DISK_GB}GB" --boot-disk-type=pd-balanced \
  --disk="name=${controller_disk},device-name=controller-results,mode=rw,boot=no,auto-delete=no" \
  --tags="${ssh_tag},${controller_tag}" \
  --metadata=enable-oslogin=TRUE,disable-legacy-endpoints=true \
  --metadata-from-file="startup-script=${GCE_DIR}/controller-mount-disk.sh" \
  --no-service-account --no-scopes --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring

gcp compute instances create "${worker}" \
  --zone="${GCP_ZONE}" --machine-type="${GCP_WORKER_MACHINE_TYPE}" \
  --subnet="${GCP_SUBNET_NAME}" --no-address \
  --image="${image_name}" --image-project="${GCP_PROJECT_ID}" \
  --boot-disk-size="${GCP_BOOT_DISK_GB}GB" --boot-disk-type=pd-balanced \
  --disk="name=${worker_disk},device-name=worker-scratch,mode=rw,boot=no,auto-delete=yes" \
  --tags="${ssh_tag},${worker_tag}" \
  --metadata=enable-oslogin=TRUE,disable-legacy-endpoints=true \
  --metadata-from-file="startup-script=${GCE_DIR}/worker-mount-disk.sh" \
  --no-service-account --no-scopes --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring

cat <<EOF

Created private controller ${controller} (${GCP_CONTROLLER_IP}) and worker ${worker}.
Both VMs have no external IP and no attached service account. The worker can reach
only ${GCP_CONTROLLER_IP}:8443; its scratch disk is deleted with the worker VM.

Use IAP for SSH, for example:
  gcloud compute ssh ${controller} --project=${GCP_PROJECT_ID} --zone=${GCP_ZONE} --tunnel-through-iap
  gcloud compute ssh ${worker} --project=${GCP_PROJECT_ID} --zone=${GCP_ZONE} --tunnel-through-iap

Wait for the startup scripts to mount /mnt/test-results and /mnt/command-scratch
before staging runs or starting either runner.
EOF
