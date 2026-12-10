#!/usr/bin/env bash
set -euo pipefail

metadata() {
  curl -fsS -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/instance/attributes/$1"
}

DISK="$(metadata radio-data-disk 2>/dev/null || echo roadassist-radio-data)"
REGION="$(metadata radio-region 2>/dev/null || echo asia-southeast1)"
PROJECT="$(metadata radio-project 2>/dev/null || true)"
DATA_MOUNT="${RADIO_CLOUD_DATA_MOUNT:-/data}"
RADIO_UID="${RADIO_UID:-1000}"
RADIO_GID="${RADIO_GID:-1000}"

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y \
  apt-transport-https \
  ca-certificates \
  curl \
  gnupg \
  lsb-release

install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg |
  gpg --dearmor -o /etc/apt/keyrings/docker.gpg
chmod a+r /etc/apt/keyrings/docker.gpg
. /etc/os-release
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/debian %s stable\n' \
  "$(dpkg --print-architecture)" "$VERSION_CODENAME" \
  > /etc/apt/sources.list.d/docker.list

curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg |
  gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg
printf 'deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main\n' \
  > /etc/apt/sources.list.d/google-cloud-sdk.list

apt-get update
apt-get install -y \
  docker-ce \
  docker-ce-cli \
  containerd.io \
  docker-buildx-plugin \
  docker-compose-plugin \
  google-cloud-cli

systemctl enable --now docker

DEVICE="/dev/disk/by-id/google-$DISK"
if [ ! -e "$DEVICE" ]; then
  echo "data disk not found: $DEVICE" >&2
  exit 1
fi
if ! blkid "$DEVICE" >/dev/null 2>&1; then
  mkfs.ext4 -F "$DEVICE"
fi
mkdir -p "$DATA_MOUNT"
if ! grep -q "$DEVICE $DATA_MOUNT " /etc/fstab; then
  printf '%s %s ext4 defaults,nofail 0 2\n' "$DEVICE" "$DATA_MOUNT" >> /etc/fstab
fi
mountpoint -q "$DATA_MOUNT" || mount "$DATA_MOUNT"
install -d -m 0775 -o "$RADIO_UID" -g "$RADIO_GID" \
  "$DATA_MOUNT/runtime" "$DATA_MOUNT/models"
install -d -m 0755 /opt/radio
ln -sfn "$DATA_MOUNT/runtime" /opt/radio/runtime
ln -sfn "$DATA_MOUNT/models" /opt/radio/models
