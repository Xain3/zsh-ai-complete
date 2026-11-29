#!/usr/bin/env bash
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  bubblewrap \
  ca-certificates \
  coreutils \
  git \
  procps \
  python3 \
  systemd \
  systemd-sysv \
  util-linux \
  zsh

install -d -m 0755 /opt/zsh-ai-complete/benchmarks
install -m 0644 /tmp/test_commands.py /opt/zsh-ai-complete/benchmarks/test_commands.py
install -m 0644 /tmp/test_commands_remote.py /opt/zsh-ai-complete/benchmarks/test_commands_remote.py
chown -R root:root /opt/zsh-ai-complete

if ! command -v systemd-run >/dev/null 2>&1 || ! command -v bwrap >/dev/null 2>&1 || ! command -v zsh >/dev/null 2>&1; then
  echo 'Image setup did not install all required runner tools.' >&2
  exit 1
fi
