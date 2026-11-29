#!/usr/bin/env bash
set -euo pipefail

DEVICE=/dev/disk/by-id/google-worker-scratch
MOUNT_POINT=/mnt/command-scratch

for attempt in $(seq 1 60); do
  [[ -b "${DEVICE}" ]] && break
  sleep 2
done
[[ -b "${DEVICE}" ]] || { echo "Missing scratch disk: ${DEVICE}" >&2; exit 1; }

filesystem="$(blkid -s TYPE -o value "${DEVICE}" 2>/dev/null || true)"
if [[ -z "${filesystem}" ]]; then
  signatures="$(wipefs --no-act --noheadings "${DEVICE}" 2>/dev/null | tr -d '[:space:]' || true)"
  [[ -z "${signatures}" ]] || { echo 'Refusing to format a scratch disk with an unrecognized signature.' >&2; exit 1; }
  mkfs.ext4 -F -m 0 -L command-scratch "${DEVICE}"
  filesystem=ext4
fi
[[ "${filesystem}" == ext4 ]] || { echo "Expected ext4 scratch disk; found ${filesystem}." >&2; exit 1; }

uuid="$(blkid -s UUID -o value "${DEVICE}")"
mkdir -p "${MOUNT_POINT}"
if ! grep -Fq "UUID=${uuid} ${MOUNT_POINT} " /etc/fstab; then
  printf 'UUID=%s %s ext4 defaults,nofail,x-systemd.device-timeout=60 0 2\n' "${uuid}" "${MOUNT_POINT}" >> /etc/fstab
fi
mountpoint -q "${MOUNT_POINT}" || mount "${MOUNT_POINT}"
# This disk contains disposable per-command work only; clear leftovers after a reboot.
find "${MOUNT_POINT}" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
chmod 0700 "${MOUNT_POINT}"
