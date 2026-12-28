#!/bin/bash
# Brings the server to the state it should be in. deploy.sh runs it there before every release,
# so it must be safe to run again: a change here needs no new server.
set -Eeuo pipefail
trap 'echo "Server setup failed at line $LINENO" >&2' ERR
export DEBIAN_FRONTEND=noninteractive
cloud-init status --wait >/dev/null || true

# ---------- data disk ----------
# Formats the disk only if nothing is on it. Looks for signatures of any file system, partition
# table or volume manager; a new encrypted disk is not all zeros, so its bytes say nothing.
format_if_empty() { # disk
  local found
  found=$(wipefs --no-act "$1") || return 1 # cannot be read
  if [ -z "$found" ]; then
    echo "Formatting the empty data disk"
    mkfs.ext4 -q -L reader-data "$1"
    udevadm trigger --settle "$1"
  elif [ "$(blkid -p -s LABEL -o value "$1")" != reader-data ]; then
    echo "The data disk holds something else; not touching it" >&2
    return 1
  fi
}

fstab() { # mount point, line
  grep -qF " $1 " /etc/fstab || echo "$2" >> /etc/fstab
}

volume="@VOLUME_ID@"
disk="/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_${volume/-/}"
if ! mountpoint -q /data; then
  if [ -n "$(find /data -type f -print -quit 2>/dev/null)" ]; then
    echo "/data holds files but is not the data disk; look at them first" >&2
    exit 1
  fi
  for _ in $(seq 60); do [ -e "$disk" ] && break; sleep 5; done # attached a little after boot
  format_if_empty "$disk"
  if mountpoint -q /var/lib/tailscale; then umount /var/lib/tailscale; fi
  mkdir -p /data
  fstab /data "LABEL=reader-data /data ext4 defaults,nofail,x-systemd.device-timeout=60 0 2"
  systemctl daemon-reload
  mount /data
  mountpoint -q /data # with "nofail", mount reports success even without the disk
fi
install -d -o 1000 -g 1000 -m 700 /data/reader
install -d -m 700 /data/tailscale /var/lib/tailscale
if ! mountpoint -q /var/lib/tailscale; then # keeps its identity if the server is replaced
  fstab /var/lib/tailscale "/data/tailscale /var/lib/tailscale none bind,nofail,x-systemd.requires-mounts-for=/data 0 0"
  systemctl daemon-reload
  mount /var/lib/tailscale
  mountpoint -q /var/lib/tailscale
fi

# ---------- memory: 1 GB is enough, but leave room for spikes ----------
if [ ! -e /swapfile ]; then fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null; fi
fstab none "/swapfile none swap sw 0 0"
swapon -a

# ---------- never start without the data disk ----------
for unit in docker tailscaled; do
  mkdir -p "/etc/systemd/system/$unit.service.d"
  printf '[Unit]\nRequiresMountsFor=/data /var/lib/tailscale\n' > "/etc/systemd/system/$unit.service.d/data.conf"
done
systemctl daemon-reload

# ---------- packages ----------
mkdir -p /etc/docker
echo '{"log-driver": "json-file", "log-opts": {"max-size": "10m", "max-file": "3"}}' > /etc/docker/daemon.json
packages=(docker.io docker-compose-v2 tailscale jq sqlite3 unattended-upgrades python3-boto3)
if ! dpkg -s "${packages[@]}" >/dev/null 2>&1; then
  curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.tailscale-keyring.list -o /etc/apt/sources.list.d/tailscale.list
  apt-get -qq -o DPkg::Lock::Timeout=300 update
  apt-get -qq -o DPkg::Lock::Timeout=300 install -y --no-upgrade "${packages[@]}" >/dev/null
fi

# Security updates install themselves; reboot at 11:00 UTC (night in Seattle) when one needs it.
cat > /etc/apt/apt.conf.d/52reader <<'APT'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Origins-Pattern { "origin=Tailscale"; };
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "11:00";
APT
systemctl start docker tailscaled

# ---------- logs and monitoring ----------
mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=persistent\nSystemMaxUse=300M\nMaxRetentionSec=21day\n' > /etc/systemd/journald.conf.d/reader.conf
systemctl restart systemd-journald
echo "@WATCH@" | base64 -d > /usr/local/bin/reader-watch
chmod 755 /usr/local/bin/reader-watch
cat > /etc/systemd/system/reader-watch.service <<'UNIT'
[Unit]
Description=Tell CloudWatch how the reader is doing
[Service]
Type=oneshot
ExecStart=/usr/local/bin/reader-watch
TimeoutStartSec=120
UNIT
cat > /etc/systemd/system/reader-watch.timer <<'UNIT'
[Timer]
OnCalendar=*:0/5
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable -q --now reader-watch.timer

# ---------- run once by hand, over SSM ----------
cat > /usr/local/bin/reader-join <<'JOIN'
#!/bin/bash
# Join the tailnet (prints a link to open) and serve the reader there over https.
set -euo pipefail
tailscale up --hostname=reader
tailscale serve --bg 8000
tailscale serve status
JOIN
chmod 755 /usr/local/bin/reader-join
install -d -m 700 /opt/reader
