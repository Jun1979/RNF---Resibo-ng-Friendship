#!/usr/bin/env bash
# RNF installer for a Debian/Ubuntu x86 mini PC (run as root, from the repo folder).
#   sudo bash deploy/install.sh
# UNVERIFIED on real hardware: read docs/BENCH_TEST.md and run the checks there.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then echo "Run as root: sudo bash deploy/install.sh" >&2; exit 1; fi
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ -f "$HERE/app/kiosk.py" ] || { echo "Run this from the RNF repo folder." >&2; exit 1; }

echo "== 1/7 Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  python3 python3-pil python3-numpy python3-opencv fonts-dejavu-core \
  cage curl iw rfkill hostapd dnsmasq sudo ffmpeg
# Browser: Chromium (package name differs between Debian and Ubuntu)
if ! command -v chromium >/dev/null && ! command -v chromium-browser >/dev/null; then
  apt-get install -y chromium || apt-get install -y chromium-browser || {
    echo "Could not install Chromium. Install it yourself, then re-run." >&2; exit 1; }
fi
BROWSER="$(command -v chromium || command -v chromium-browser)"
systemctl disable --now hostapd dnsmasq >/dev/null 2>&1 || true     # we start our own copies only when needed
systemctl unmask hostapd >/dev/null 2>&1 || true

echo "== 2/7 User and folders"
id rnf >/dev/null 2>&1 || useradd --system --create-home --home-dir /home/rnf --shell /usr/sbin/nologin rnf
usermod -aG lp,dialout,video,render,input,audio rnf     # audio: the microphone for Video Guestbook
install -d -o rnf -g rnf -m 0750 /var/lib/rnf
install -d -m 0755 /etc/rnf

echo "== 3/7 Program files"
install -d /opt/rnf
rm -rf /opt/rnf/app /opt/rnf/ui /opt/rnf/content
cp -r "$HERE/app" "$HERE/ui" "$HERE/content" /opt/rnf/
find /opt/rnf/app -name 'test_*.py' -delete
find /opt/rnf -name '__pycache__' -type d -prune -exec rm -rf {} +
chown -R root:root /opt/rnf && chmod -R a+rX,go-w /opt/rnf

echo "== 4/7 Root helpers (hotspot, screen restart)"
install -m 0755 -o root -g root "$HERE/deploy/rnf-hotspot-apply" /usr/local/sbin/rnf-hotspot-apply
install -m 0755 -o root -g root "$HERE/deploy/rnf-display-restart" /usr/local/sbin/rnf-display-restart
install -m 0440 -o root -g root "$HERE/deploy/rnf-sudoers" /etc/sudoers.d/rnf
visudo -cf /etc/sudoers.d/rnf >/dev/null || { rm -f /etc/sudoers.d/rnf; echo "sudoers check failed" >&2; exit 1; }
if [ ! -f /etc/rnf/hotspot.env ]; then
  IFACE=""
  # pick a USB Wi-Fi adapter that can do AP mode (not the built-in one, if there are two)
  for d in /sys/class/net/*/wireless; do
    n="$(basename "$(dirname "$d")")"
    phy="$(cat "/sys/class/net/$n/phy80211/name" 2>/dev/null || true)"
    [ -n "$phy" ] && iw phy "$phy" info 2>/dev/null | grep -q '\* AP$' && IFACE="$n"
  done
  echo "WIFI_IFACE=${IFACE}" > /etc/rnf/hotspot.env
  [ -n "$IFACE" ] && echo "   Wi-Fi adapter for the hotspot: $IFACE" \
    || echo "   NOTE: no Wi-Fi adapter with AP mode found. Plug one in, then edit /etc/rnf/hotspot.env"
fi

echo "== 5/7 Display settings"
if [ ! -f /etc/rnf/display.env ]; then
  cat > /etc/rnf/display.env <<EOF
# Screen rotation for cage: leave empty for none, "-r" = 90 degrees, "-r -r" = 180, "-r -r -r" = 270.
CAGE_ARGS=
BROWSER=$BROWSER
EOF
fi
install -m 0644 "$HERE/deploy/99-rnf.rules" /etc/udev/rules.d/99-rnf.rules
udevadm control --reload-rules && udevadm trigger || true

echo "== 6/7 Services"
install -m 0644 "$HERE"/deploy/systemd/rnf-kiosk.service "$HERE"/deploy/systemd/rnf-display.service \
  "$HERE"/deploy/systemd/rnf-hostapd.service "$HERE"/deploy/systemd/rnf-hotspot.service /etc/systemd/system/
systemctl daemon-reload
systemctl set-default graphical.target
systemctl enable rnf-kiosk.service rnf-hotspot.service rnf-display.service

echo "== 7/7 Done"
cat <<'MSG'
Reboot now:   sudo reboot
Then on the booth screen tap the small Admin button on the idle screen,
create the admin PIN, and follow docs/BENCH_TEST.md.
MSG
