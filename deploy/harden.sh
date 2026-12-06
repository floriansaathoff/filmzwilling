#!/usr/bin/env bash
# Basic hardening for a Debian/Ubuntu server that runs Filmzwilling (see docs/DEPLOYMENT.md).
# Run as a sudo user: sudo bash deploy/harden.sh   (optional: SSH_PORT=2222)
set -euo pipefail

SSH_PORT="${SSH_PORT:-22}"
ADMIN_USER="${SUDO_USER:-}"

if [[ $EUID -ne 0 ]]; then
  echo "Bitte mit sudo ausführen." >&2
  exit 1
fi
if ! command -v apt-get >/dev/null; then
  echo "Dieses Skript ist für Debian/Ubuntu (apt)." >&2
  exit 1
fi

echo "==> Pakete aktualisieren und Werkzeuge installieren"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get upgrade -yq
apt-get install -yq ufw fail2ban unattended-upgrades

echo "==> Automatische Sicherheitsupdates"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'CONF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
CONF
systemctl enable --now unattended-upgrades

echo "==> Firewall: SSH (${SSH_PORT}), 80 und 443 erlauben"
# Existing rules stay untouched. Note: ports published by Docker bypass ufw anyway.
ufw limit "${SSH_PORT}/tcp" comment "SSH"
ufw allow 80/tcp comment "HTTP"
ufw allow 443/tcp comment "HTTPS"
ufw allow 443/udp comment "HTTP/3"
if ufw status | grep -q "Status: active"; then
  echo "ufw war schon aktiv, nur die drei Regeln oben ergänzt."
else
  echo "ufw ist noch aus. Diese Dienste lauschen gerade auf dem Server:"
  ss -tulpn | awk 'NR == 1 || $5 !~ /^(127\.|\[::1\])/'
  echo "Wird ufw eingeschaltet, sind von außen nur noch SSH, 80 und 443 erreichbar"
  echo "(plus Ports, die Docker selbst veröffentlicht)."
  read -r -p "ufw jetzt einschalten? [j/N] " answer
  if [[ "$answer" =~ ^[jJyY]$ ]]; then
    ufw default deny incoming
    ufw default allow outgoing
    ufw --force enable
  else
    echo "ufw bleibt aus. Regeln sind angelegt, einschalten später mit: sudo ufw enable"
  fi
fi

echo "==> fail2ban für SSH"
cat > /etc/fail2ban/jail.d/filmzwilling-sshd.local <<CONF
[sshd]
enabled = true
port = ${SSH_PORT}
backend = systemd
maxretry = 5
findtime = 10m
bantime = 1h
CONF
systemctl enable fail2ban
systemctl restart fail2ban

echo "==> SSH: nur Schlüssel, kein Root-Login"
KEYS=""
if [[ -n "$ADMIN_USER" && "$ADMIN_USER" != "root" ]]; then
  KEYS="$(getent passwd "$ADMIN_USER" | cut -d: -f6)/.ssh/authorized_keys"
fi
if [[ -n "$KEYS" && -s "$KEYS" ]]; then
  cat > /etc/ssh/sshd_config.d/10-filmzwilling.conf <<CONF
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
MaxAuthTries 3
X11Forwarding no
CONF
  if [[ "$SSH_PORT" != "22" ]]; then
    echo "Port ${SSH_PORT}" >> /etc/ssh/sshd_config.d/10-filmzwilling.conf
  fi
  sshd -t
  systemctl reload ssh 2>/dev/null || systemctl reload sshd
  echo "SSH gehärtet. Vor dem Ausloggen in einem zweiten Terminal die Anmeldung testen!"
else
  echo "ÜBERSPRUNGEN: Kein SSH-Schlüssel für '${ADMIN_USER:-?}' gefunden (~/.ssh/authorized_keys)." >&2
  echo "Erst einen Schlüssel hinterlegen (ssh-copy-id), dann das Skript erneut ausführen." >&2
fi

echo "==> Fertig. Status:"
ufw status verbose
