# Laporan UAT — Turunan Kring (Kas & Jimpitan)

**Tanggal:** 2026-11-26 · **Versi diuji:** `app.py` + `static/` (salinan terpisah, DB baru — data asli `kas.db` tidak diubah)
**Metode:** 48 skenario API otomatis + uji UI di browser (desktop & mobile 375px)

## Ringkasan

| Hasil | Jumlah |
|---|---|
| Lulus | 35 |
| Gagal (bug) | 11 |
| Catatan / saran | 4 |

**Rekomendasi:** belum siap rilis. Perbaiki item **Tinggi** dulu (terutama password admin default dan server crash).

## Lulus

- **Login & sesi:** akses tanpa login ditolak, password salah ditolak, username tidak peka huruf besar/kecil, logout menghapus sesi, user yang dinonaktifkan langsung terputus sesinya.
- **Hak akses:** petugas (role user) tidak bisa buka kas utama, data penduduk, atau file bukti. File `kas.db` tidak bisa diunduh lewat URL.
- **User:** buat user, tolak username duplikat, validasi input, admin tidak bisa menurunkan role, menonaktifkan, atau menghapus akun sendiri.
- **Penduduk:** kode QR otomatis (`KT-001`), kode duplikat dan karakter ilegal ditolak.
- **Jimpitan:** scan tercatat sesuai nominal, scan ganda di hari yang sama memunculkan peringatan, opsi "Catat Lagi" berfungsi, kode tidak dikenal ditolak, status setoran per KK benar.
- **Kas:** catat pengeluaran dengan foto bukti, ekstensi file terlarang ditolak, nominal ≤ 0 ditolak, edit transaksi dan hapus bukti, perhitungan saldo (masuk − keluar) konsisten, filter dan pencarian, ekspor CSV.
- **Pengaturan:** ubah nama organisasi dan nominal, nominal 0 ditolak.
- **Tampilan mobile:** tidak ada scroll horizontal, navigasi bawah tampil.

## Bug ditemukan

| # | Prioritas | Temuan | Langkah reproduksi | Lokasi |
|---|---|---|---|---|
| 1 | **Tinggi** | `kas.db` produksi **masih memakai password default `admin`/`admin123`**, dan login tidak dibatasi (15 percobaan gagal beruntun tetap diterima). | Login `admin`/`admin123` | `app.py:106-110`, `app.py:467` |
| 2 | **Tinggi** | **Server memutus koneksi tanpa respons (crash handler)** untuk input tak terduga: body JSON berupa array, username berupa angka, atau nominal sangat besar (≥ 2^63). | `POST /api/auth/login {"username":123}` | `app.py:462-468`, `app.py:514` |
| 3 | **Tinggi** | **Edit penduduk mengaktifkan kembali penduduk nonaktif.** Form UI tidak mengirim `active`, server menganggapnya `True`. Akibatnya KK yang dinonaktifkan bisa di-scan lagi. UI juga tidak punya opsi nonaktifkan. | Nonaktifkan penduduk → Edit nama → Simpan → status kembali Aktif | `app.py:726`, `static/app.js:518-525` |
| 4 | Sedang | Setelah klik **Batal** pada peringatan scan ganda, **semua pesan scan berikutnya tidak tampil** (inline `display:none` tidak di-reset). Petugas tidak tahu scan berikutnya berhasil atau gagal. | Scan KT-001 dua kali → Batal → scan kode apa pun | `static/app.js:358`, `static/app.js:327-331` |
| 5 | Sedang | Tombol **"Lihat di Kas"** di riwayat jimpitan error jika nomor rumah mengandung tanda petik `'` (contoh: `Gg. Mawar No.5'`). | Tambah rumah dengan `'` → scan → klik "Lihat di Kas" → error JS | `static/app.js:295` |
| 6 | Sedang | **Tanggal tidak divalidasi:** scan dan transaksi menerima `2099-12-31` atau teks bebas `bukan-tanggal`. Data rusak muncul paling atas di riwayat dan merusak filter tanggal. Petugas juga bisa scan untuk tanggal mana pun. | `POST /api/jimpitan/scan {"tx_date":"bukan-tanggal"}` | `app.py:511`, `app.py:541`, `app.py:680` |
| 7 | Sedang | Transaksi **jimpitan bisa diedit menjadi "Pengeluaran"** atau nominalnya diubah, sehingga total jimpitan dan status KK tidak cocok lagi. | Edit transaksi jimpitan → Jenis: Pengeluaran | `app.py:673-716` |
| 8 | Rendah | Nominal desimal (`1500.75`) **dibulatkan diam-diam** menjadi 1500. | API `amount: 1500.75` | `app.py:514` |
| 9 | Rendah | API jimpitan tetap mengirim **total bulanan & total keseluruhan ke petugas** (hanya disembunyikan di UI). | `GET /api/jimpitan` sebagai user | `app.py:384` |
| 10 | Rendah | Sesi yang kedaluwarsa tidak pernah dihapus dari DB (tabel `sessions` terus bertambah). | — | `app.py:478-480` |
| 11 | Rendah | Pencarian memanggil API di setiap ketikan tanpa debounce, sehingga hasil lama bisa menimpa hasil baru. | Ketik cepat di kolom Cari | `static/app.js:173` |

## Catatan / saran (bukan bug)

- Saldo kas bisa **negatif** tanpa peringatan. Pastikan ini memang diizinkan.
- Ekspor CSV rawan *formula injection* jika kategori diawali `=`, `+`, `-`, atau `@` lalu dibuka di Excel.
- Kamera scan QR butuh HTTPS bila diakses dari HP lewat LAN (opsi `--cert/--key` sudah tersedia). Ini belum diuji dengan kamera fisik.
- Belum diuji: cetak QR (dialog print), scan QR dari foto/kamera sungguhan, upload file mendekati 5 MB.

## Status perbaikan (2026-11-26)

Bug #1–#8 dan #10 sudah diperbaiki dan diuji ulang: **API 46/48 lulus**, dan semua skenario UI terkait juga lulus.

- **#1** Setelah 5 kali gagal login dalam 5 menit, login dikunci (HTTP 429). Peringatan password default muncul di konsol server saat start dan di aplikasi setelah login. Password admin di `kas.db` **belum diganti** — ganti sendiri lewat menu User & Role.
- **#2** Semua handler dibungkus: input buruk menghasilkan 400 dan error tak terduga menghasilkan 500 JSON. Koneksi tidak lagi terputus.
- **#3** Status penduduk tidak lagi berubah kecuali dikirim. Form edit penduduk sekarang punya pilihan Aktif/Nonaktif.
- **#4** Pesan scan kembali tampil setelah menekan Batal.
- **#5** Tombol tidak lagi memakai string JS inline (diganti `data-*`), jadi aman untuk tanda petik.
- **#6** Tanggal wajib berformat YYYY-MM-DD. Scan jimpitan tidak boleh untuk tanggal di masa depan.
- **#7** Transaksi jimpitan harus tetap Pemasukan berkategori "Jimpitan". Di modal edit, pilihan jenis dikunci.
- **#8** Nominal desimal ditolak, maksimal Rp 1 triliun.
- **#10** Sesi kedaluwarsa dibersihkan setiap kali ada login.

Belum diubah: #9 (total jimpitan terkirim ke petugas), #11 (debounce pencarian), dan saldo negatif (keputusan bisnis).
