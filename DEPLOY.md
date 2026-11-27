# Panduan Hosting di Oracle Cloud (Ubuntu)

Susunannya: **Internet → Nginx (port 80/443) → app.py (127.0.0.1:8000)**.
`app.py` berjalan sebagai layanan systemd dengan user khusus `kring`. Data disimpan di `/opt/turunan-kring`, dan backup berjalan otomatis setiap hari.

> **Domain sangat disarankan.** Kamera HP untuk scan QR hanya bisa dipakai lewat **HTTPS**, dan HTTPS gratis (Let's Encrypt) butuh nama domain.
> Tanpa domain, aplikasi tetap jalan lewat `http://IP`, tetapi scan hanya bisa dengan **upload foto QR** atau **input kode manual**.

---

## 1. Buka port di Oracle Cloud Console

1. Buka **Networking → Virtual Cloud Networks** → pilih VCN instance Anda → **Subnet** → **Security List** (biasanya *Default Security List*).
2. Klik **Add Ingress Rules** dan tambahkan dua aturan:
   - Source CIDR `0.0.0.0/0`, IP Protocol TCP, Destination Port `80`
   - Source CIDR `0.0.0.0/0`, IP Protocol TCP, Destination Port `443`
3. Catat **Public IP** instance di halaman *Compute → Instances*.

Firewall di dalam Ubuntu (iptables) dibuka otomatis oleh `setup.sh` pada langkah 3.

## 2. (Jika punya domain) Arahkan domain ke server

Di pengelola DNS domain Anda, buat **A record**, misalnya `kas.contoh.id → PUBLIC_IP`. Tunggu beberapa menit, lalu cek dari komputer Anda:

```bash
nslookup kas.contoh.id
```

## 3. Upload & pasang aplikasi

Jalankan dari Mac Anda, di folder proyek. Ganti `~/.ssh/kunci_oracle.key` dan `PUBLIC_IP` dengan milik Anda. User default image Ubuntu Oracle adalah `ubuntu`.

```bash
cd /Users/revali/claude/gemini
```

```bash
rsync -av --exclude '.DS_Store' --exclude 'UAT_REPORT.md' -e "ssh -i ~/.ssh/kunci_oracle.key" ./ ubuntu@PUBLIC_IP:~/turunan-kring/
```

> Perintah ini juga mengunggah `kas.db` dan `uploads/` Anda, yang hanya dipakai bila server belum punya database.
> Kalau ingin mulai dengan **database kosong**, tambahkan `--exclude 'kas.db' --exclude 'uploads'`.

Masuk ke server, lalu jalankan setup. Ganti `kas.contoh.id` dengan domain Anda, atau hapus argumen itu bila tanpa domain:

```bash
ssh -i ~/.ssh/kunci_oracle.key ubuntu@PUBLIC_IP
```

```bash
sudo bash ~/turunan-kring/deploy/setup.sh kas.contoh.id
```

Setelah selesai, buka `http://kas.contoh.id` (atau `http://PUBLIC_IP`). Halaman login harus muncul.

## 4. Aktifkan HTTPS (wajib bila pakai domain)

Masih di server:

```bash
sudo apt-get install -y certbot python3-certbot-nginx
```

```bash
sudo certbot --nginx -d kas.contoh.id --redirect
```

Certbot memasang sertifikat, mengalihkan semua HTTP ke HTTPS, dan memperpanjang sertifikat otomatis. Buka `https://kas.contoh.id`, lalu tes **Mulai Kamera** dari HP.

## 5. Langkah pertama setelah online (penting)

1. Login, lalu **segera ganti password `admin`** di menu **User & Role**. Server mencatat peringatan di log selama password default masih dipakai.
2. Buat akun petugas (role *User*) untuk yang bertugas scan jimpitan.
3. Isi data penduduk dan cetak kartu QR.

---

## Perawatan

| Keperluan | Perintah (di server) |
|---|---|
| Status aplikasi | `sudo systemctl status turunan-kring` |
| Lihat log | `sudo journalctl -u turunan-kring -n 100` |
| Restart | `sudo systemctl restart turunan-kring` |
| Backup manual | `sudo /usr/local/bin/turunan-kring-backup` |
| Daftar backup | `ls -lh /var/backups/turunan-kring` |

**Update aplikasi** setelah ada perubahan kode: jalankan lagi `rsync` dari langkah 3, lalu di server:

```bash
sudo bash ~/turunan-kring/deploy/setup.sh kas.contoh.id
```

Setup aman dijalankan ulang. `kas.db` dan `uploads/` di server **tidak ditimpa**. Jika sebelumnya sudah memasang HTTPS, jalankan lagi `sudo certbot --nginx -d kas.contoh.id --redirect`, karena setup menulis ulang konfigurasi Nginx.

**Restore backup:**

```bash
sudo systemctl stop turunan-kring
```

```bash
sudo cp /var/backups/turunan-kring/kas-YYYYMMDD-HHMM.db /opt/turunan-kring/kas.db && sudo chown kring:kring /opt/turunan-kring/kas.db
```

```bash
sudo systemctl start turunan-kring
```

Backup tersimpan di disk server yang sama. Untuk keamanan ekstra, sesekali salin folder `/var/backups/turunan-kring` ke komputer Anda atau ke Oracle Object Storage.

## Jika ada masalah

| Gejala | Kemungkinan penyebab |
|---|---|
| Browser *timeout* | Port 80/443 belum dibuka di Security List (langkah 1) |
| `502 Bad Gateway` | Aplikasi mati. Cek `journalctl -u turunan-kring` |
| `413 Request Entity Too Large` saat upload bukti | `client_max_body_size` di Nginx terhapus. Jalankan ulang setup |
| Kamera tidak mau terbuka di HP | Belum HTTPS (langkah 4) |
| Certbot gagal | DNS belum mengarah ke IP server, atau port 80 masih tertutup |
