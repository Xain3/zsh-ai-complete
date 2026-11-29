#!/usr/bin/env bash
set -euo pipefail

DEVICE=/dev/disk/by-id/google-controller-results
MOUNT_POINT=/mnt/test-results

for attempt in $(seq 1 60); do
  [[ -b "${DEVICE}" ]] && break
  sleep 2
done
[[ -b "${DEVICE}" ]] || { echo "Missing results disk: ${DEVICE}" >&2; exit 1; }

filesystem="$(blkid -s TYPE -o value "${DEVICE}" 2>/dev/null || true)"
if [[ -z "${filesystem}" ]]; then
  signatures="$(wipefs --no-act --noheadings "${DEVICE}" 2>/dev/null | tr -d '[:space:]' || true)"
  [[ -z "${signatures}" ]] || { echo 'Refusing to format a results disk with an unrecognized signature.' >&2; exit 1; }
  mkfs.ext4 -F -m 0 -L command-results "${DEVICE}"
  filesystem=ext4
fi
[[ "${filesystem}" == ext4 ]] || { echo "Expected ext4 results disk; found ${filesystem}." >&2; exit 1; }

uuid="$(blkid -s UUID -o value "${DEVICE}")"
mkdir -p "${MOUNT_POINT}"
if ! grep -Fq "UUID=${uuid} ${MOUNT_POINT} " /etc/fstab; then
  printf 'UUID=%s %s ext4 defaults,nofail,x-systemd.device-timeout=60 0 2\n' "${uuid}" "${MOUNT_POINT}" >> /etc/fstab
fi
mountpoint -q "${MOUNT_POINT}" || mount "${MOUNT_POINT}"
chmod 0700 "${MOUNT_POINT}"
