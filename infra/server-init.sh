#!/bin/bash
# First boot of the server (EC2 user data). @VOLUME_ID@ is filled in by stack.py.
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive

# ---------- data disk ----------
volume="@VOLUME_ID@"
disk="/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_${volume/-/}"
for _ in $(seq 120); do [ -e "$disk" ] && break; sleep 5; done    # attached a little after boot
[ -e "$disk" ]
# Format only a disk that is really empty: after a rebuild it holds the library.
if [ "$(lsblk -no FSTYPE "$disk" | tr -d '[:space:]')" = "" ] && [ "$(head -c 1048576 "$disk" | tr -d '\0' | wc -c)" -eq 0 ]; then
  mkfs.ext4 -L reader-data "$disk"
fi
mkdir -p /data
echo "LABEL=reader-data /data ext4 defaults,nofail,x-systemd.device-timeout=60 0 2" >> /etc/fstab
systemctl daemon-reload
mount /data
install -d -o 1000 -g 1000 -m 700 /data/reader
install -d -m 700 /data/tailscale /var/lib/tailscale
echo "/data/tailscale /var/lib/tailscale none bind,nofail,x-systemd.requires-mounts-for=/data 0 0" >> /etc/fstab
systemctl daemon-reload
mount /var/lib/tailscale                                            # keeps its identity across rebuilds

# ---------- memory: 1 GB is enough, but leave room for spikes ----------
fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo "/swapfile none swap sw 0 0" >> /etc/fstab

# ---------- never start without the data disk ----------
for unit in docker tailscaled; do
  mkdir -p "/etc/systemd/system/$unit.service.d"
  printf '[Unit]\nRequiresMountsFor=/data /var/lib/tailscale\n' > "/etc/systemd/system/$unit.service.d/data.conf"
done

# ---------- packages ----------
mkdir -p /etc/docker
echo '{"log-driver": "json-file", "log-opts": {"max-size": "10m", "max-file": "3"}}' > /etc/docker/daemon.json
curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg -o /usr/share/keyrings/tailscale-archive-keyring.gpg
curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.tailscale-keyring.list -o /etc/apt/sources.list.d/tailscale.list
apt-get update
apt-get install -y docker.io docker-compose-v2 tailscale jq sqlite3 unattended-upgrades

# Security updates install themselves; reboot at 11:00 UTC (night in Seattle) when one needs it.
cat > /etc/apt/apt.conf.d/52reader <<'APT'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Origins-Pattern { "origin=Tailscale"; };
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "11:00";
APT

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
touch /opt/reader/ready
