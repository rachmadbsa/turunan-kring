#!/bin/bash
# Jalankan di server Ubuntu (Oracle Cloud) dari folder hasil upload:
#   sudo bash deploy/setup.sh DOMAIN_ANDA
# Tanpa domain: sudo bash deploy/setup.sh
set -euo pipefail
DOMAIN="${1:-_}"
SRC="$(cd "$(dirname "$0")/.." && pwd)"
APP=/opt/turunan-kring

echo "==> Instal paket"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 nginx sqlite3 iptables-persistent

echo "==> Buat user layanan & salin aplikasi"
id kring >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin kring
mkdir -p "$APP/uploads"
cp "$SRC/app.py" "$APP/"
rm -rf "$APP/static" && cp -r "$SRC/static" "$APP/"
# Database & bukti hanya disalin bila belum ada di server (tidak menimpa data produksi)
if [ -f "$SRC/kas.db" ] && [ ! -f "$APP/kas.db" ]; then cp "$SRC/kas.db" "$APP/"; fi
if [ -d "$SRC/uploads" ]; then cp -rn "$SRC/uploads/." "$APP/uploads/" 2>/dev/null || true; fi
chown -R kring:kring "$APP"
chmod 750 "$APP"

echo "==> Pasang layanan systemd"
cp "$SRC/deploy/turunan-kring.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now turunan-kring
systemctl restart turunan-kring

echo "==> Konfigurasi Nginx"
sed "s/DOMAIN_ANDA/$DOMAIN/" "$SRC/deploy/nginx-turunan-kring.conf" > /etc/nginx/sites-available/turunan-kring
ln -sf /etc/nginx/sites-available/turunan-kring /etc/nginx/sites-enabled/turunan-kring
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

echo "==> Buka port 80/443 di firewall Ubuntu (image Oracle memblokir secara default)"
for P in 80 443; do
  if ! iptables -C INPUT -p tcp --dport $P -m state --state NEW -j ACCEPT 2>/dev/null; then
    # Sisipkan sebelum aturan REJECT bawaan Oracle; jika tidak ada, tambahkan di akhir
    LINE=$(iptables -L INPUT --line-numbers -n | awk '$2=="REJECT" {print $1; exit}')
    if [ -n "$LINE" ]; then
      iptables -I INPUT "$LINE" -p tcp --dport $P -m state --state NEW -j ACCEPT
    else
      iptables -A INPUT -p tcp --dport $P -m state --state NEW -j ACCEPT
    fi
  fi
done
netfilter-persistent save

echo "==> Backup harian jam 02:00"
install -m 755 "$SRC/deploy/backup.sh" /usr/local/bin/turunan-kring-backup
echo "0 2 * * * root /usr/local/bin/turunan-kring-backup" > /etc/cron.d/turunan-kring-backup

echo
systemctl --no-pager --lines=5 status turunan-kring || true
echo
echo "Selesai. Buka: http://${DOMAIN/_/IP_PUBLIK_SERVER}"
