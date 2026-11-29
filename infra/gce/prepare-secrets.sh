#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=infra/gce/common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

command -v openssl >/dev/null 2>&1 || { echo 'openssl is required locally.' >&2; exit 2; }
secret_dir="${GCE_DIR}/secrets"
mkdir -p "${secret_dir}"
chmod 0700 "${secret_dir}"
for file in controller-ca.key controller-ca.crt controller.key controller.crt worker.token; do
  if [[ -e "${secret_dir}/${file}" ]]; then
    echo "Refusing to overwrite existing secret: ${secret_dir}/${file}" >&2
    exit 2
  fi
done

openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "${secret_dir}/controller-ca.key"
openssl req -x509 -new -sha256 -days 365 \
  -key "${secret_dir}/controller-ca.key" \
  -subj '/CN=command-runner-local-ca' \
  -addext 'basicConstraints=critical,CA:TRUE' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -out "${secret_dir}/controller-ca.crt"

openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "${secret_dir}/controller.key"
openssl req -new -sha256 -key "${secret_dir}/controller.key" \
  -subj "/CN=${GCP_CONTROLLER_IP}" -out "${secret_dir}/controller.csr"
cat > "${secret_dir}/controller.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=IP:${GCP_CONTROLLER_IP}
EOF
openssl x509 -req -sha256 -days 90 \
  -in "${secret_dir}/controller.csr" \
  -CA "${secret_dir}/controller-ca.crt" \
  -CAkey "${secret_dir}/controller-ca.key" \
  -CAcreateserial -extfile "${secret_dir}/controller.ext" \
  -out "${secret_dir}/controller.crt"
openssl rand -hex 32 > "${secret_dir}/worker.token"

chmod 0600 "${secret_dir}/controller-ca.key" "${secret_dir}/controller.key" "${secret_dir}/worker.token"
chmod 0644 "${secret_dir}/controller-ca.crt" "${secret_dir}/controller.crt"
rm -f "${secret_dir}/controller.csr" "${secret_dir}/controller.ext" "${secret_dir}/controller-ca.srl"
printf 'Generated controller TLS certificate and shared token in %s\n' "${secret_dir}"
printf 'Keep controller-ca.key local. The server key is for the controller; only the CA certificate goes to the worker.\n'
