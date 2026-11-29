# GCE two-VM command runner

This scaffold creates a private Compute Engine controller and worker for
[`benchmarks/test_commands_remote.py`](../../benchmarks/test_commands_remote.py).
The controller keeps the source runs and durable result journals. The worker
gets one leased suggestion at a time and sends the result to the controller.

## Requirements

- The Google Cloud CLI (`gcloud`) installed and authenticated on the local
  machine.
- Permission in the selected project to enable Compute Engine, create VMs,
  disks, networks and firewall rules, and use IAP/OS Login. The account used for
  SSH needs `roles/iap.tunnelResourceAccessor` and `roles/compute.osAdminLogin`
  (the latter grants the `sudo` access used by the runner), plus permissions to
  create the listed resources and enable APIs.
- `openssl` on the local machine to create the short-lived HTTPS certificate
  and shared worker token.

No Terraform or Packer installation is required. `build-image.sh` uses a
temporary Ubuntu VM to install and bake the runner dependencies into a custom
image, then deletes that VM. The image build VM has an ephemeral external IP
for apt downloads, no service account, and a temporary VPC whose SSH ingress is
limited to IAP. It never receives or executes corpus suggestions.

## Configure and deploy

From the repository root:

```sh
cp infra/gce/config.env.example infra/gce/config.env
```

Set `GCP_PROJECT_ID` in `infra/gce/config.env`. Review the region, zone, machine
types, disk sizes, network range, controller private IP, and unique resource
prefix. Use a project where the configured region/zone is available. The
default is Paris (`europe-west9-a`).

Build the custom image, then create the isolated network and VMs. Each script
shows the project and asks for a typed confirmation before creating resources:

```sh
bash infra/gce/build-image.sh
bash infra/gce/deploy.sh
```

The build command records the image name locally in an ignored file. The
deployment creates a custom VPC, an internal controller address, a controller
results disk, a worker scratch disk, and two VMs without external IP addresses
or attached service accounts. The controller results disk is separate and is
not auto-deleted with the controller VM. The worker scratch disk is
auto-deleted with the worker VM.

The baked image installs Python 3, zsh, bubblewrap, Git, and systemd. The
worker's `.environment.json` records the installed package inventory and
versions of the runner tools when it registers with the controller.

Worker egress is denied except TCP 8443 to the controller private IP. The
controller also has no general egress. Ingress permits IAP SSH and worker HTTPS
to the controller; no public SSH rule is created. The command sandbox itself
continues to use its unshared network namespace. The VM firewall cannot protect
against a worker OS compromise, so keep the exported results and worker outcome
claims under review.

## Add TLS credentials and the runs

Generate a local CA, a controller certificate whose IP SAN matches the
configured controller address, and a random bearer token. The CA private key
stays local:

```sh
bash infra/gce/prepare-secrets.sh
bash infra/gce/install-secrets.sh
```

The install script sends the controller certificate/key and token to the
controller, and only the CA certificate plus token to the worker. Secret files
are ignored by Git and use restrictive local permissions.

Copy the corpus runs to the controller through IAP (repeat after removing the
remote staging directory if you deliberately need to stage it again):

```sh
gcloud compute ssh cmdtest-controller --project=YOUR_PROJECT --zone=europe-west9-a \
  --tunnel-through-iap --command='sudo install -d -m 0755 /opt/zsh-ai-complete/benchmarks'
gcloud compute scp --project=YOUR_PROJECT --zone=europe-west9-a --tunnel-through-iap \
  --recurse benchmarks/runs cmdtest-controller:~/runs-stage
gcloud compute ssh cmdtest-controller --project=YOUR_PROJECT --zone=europe-west9-a \
  --tunnel-through-iap --command='sudo test ! -e /opt/zsh-ai-complete/benchmarks/runs && sudo cp -a ~/runs-stage /opt/zsh-ai-complete/benchmarks/runs && sudo chown -R root:root /opt/zsh-ai-complete/benchmarks/runs && rm -rf -- ~/runs-stage'
```

Replace `cmdtest-controller`, project, and zone if you changed the defaults.
The last command refuses to overwrite an existing staged corpus.

## Run

Wait for the startup scripts to mount the disks. Start the controller in one
terminal and leave it running:

```sh
gcloud compute ssh cmdtest-controller --project=YOUR_PROJECT --zone=europe-west9-a \
  --tunnel-through-iap --command='sudo python3 /opt/zsh-ai-complete/benchmarks/test_commands_remote.py controller --runs-root /opt/zsh-ai-complete/benchmarks/runs --output /mnt/test-results/remote-results.jsonl --bind 10.42.0.10 --port 8443 --tls-cert /etc/test-runner/controller.crt --tls-key /etc/test-runner/controller.key --token-file /etc/test-runner/worker.token'
```

Run the worker in another terminal:

```sh
gcloud compute ssh cmdtest-worker --project=YOUR_PROJECT --zone=europe-west9-a \
  --tunnel-through-iap --command='sudo python3 /opt/zsh-ai-complete/benchmarks/test_commands_remote.py worker --controller https://10.42.0.10:8443 --worker-id worker-01 --scratch-root /mnt/command-scratch --token-file /etc/test-runner/worker.token --ca-cert /etc/test-runner/controller-ca.crt --vm-label e2-standard-2 --vm-image command-runner-image'
```

Replace `command-runner-image` with the image name printed by `build-image.sh`.
The worker's HTTPS request is the only permitted egress. The controller
acknowledges a result only after its result journal is flushed to the persistent
disk. If a worker is lost, the in-flight lease can be retried; completed
controller records survive worker replacement.

## Export, then clean up

After the worker reports completion, stop the controller with Ctrl+C. Export
the result journal and its three companion files before deleting the cloud
resources:

```sh
bash infra/gce/export-results.sh remote-results.jsonl ./exported-results
```

Verify the exported files, then remove the VMs, disks, network, firewall rules,
reserved address, and the locally recorded custom image:

```sh
bash infra/gce/destroy.sh
```

The destroy script requires typing `DELETE <prefix>` and removes the controller
results disk. It retains local TLS/token files under the ignored `secrets/`
directory; delete those separately after they are no longer needed. The
Compute Engine API remains enabled in the project.
