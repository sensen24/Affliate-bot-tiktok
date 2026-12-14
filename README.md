# AffiliatePro — Riset Produk & Upload Video TikTok Affiliate

Panel web untuk:
1. **Riset produk affiliate**: berapa yang terjual per hari, tren naik/turun, komisi, jumlah kreator, dan apakah penjualnya pasang iklan. Skor rekomendasi 0–100.
   - **Radar Iklan**: memindai iklan yang sedang tayang di TikTok Indonesia (TikTok Creative Center) dan menandai produk mana yang sedang diiklankan penjualnya.
   - **Rekomendasi**: laporan peringkat produk lengkap dengan keputusan (Layak / Pertimbangkan / Kurang layak), alasan, risiko, pertumbuhan %, dan komisi per penjualan. Data diperbarui otomatis tiap hari.
   - **Pelajari Afiliator**: pantau akun affiliate lain — jam posting terbaik, frekuensi, durasi, gaya hook, hashtag, video viral, dan produk yang mereka jual. Ada **Perpustakaan Hook** dari video dengan views tertinggi, dan tombol **Cari afiliator yang promosi** di setiap produk.
2. **Antrean video**: upload banyak video materi dari penjual, tautkan ke produknya, lalu jadwalkan otomatis merata ke beberapa akun dan jam posting.
3. **Upload otomatis ke TikTok** lewat API resmi (Content Posting API), plus notifikasi Telegram berisi produk yang harus dipasang di keranjang kuning.

## Hal penting yang perlu diketahui
- **Keranjang kuning tidak bisa dipasang lewat API.** TikTok hanya mengizinkan link produk dipasang dari aplikasi. Karena itu mode bawaan adalah **Draf ke inbox**: video masuk ke inbox TikTok sebagai draf → buka di app → Tambah link → Produk → Post (sekitar 20 detik per video).
- **Batas sekitar 15 video per akun per hari** lewat API. Untuk 50 video/hari pakai minimal 4 akun.
- Aplikasi TikTok Developer yang **belum diaudit** hanya bisa dipakai maksimal 5 akun, dan mode "Posting langsung" akan jadi **privat**. Mode draf tidak terpengaruh soal privasi karena Anda sendiri yang menekan Post.
- Video materi dari penjual dipakai juga oleh affiliate lain. Ubah caption, potong 1–2 detik awal, atau tambahkan hook sendiri agar tidak dianggap konten duplikat.

## Upload ke GitHub dari HP
1. Buka github.com → **New repository** (mis. `affiliatepro`, pilih Private) → Create.
2. Tekan **uploading an existing file** (atau Add file → Upload files).
3. Pilih **semua file** sekaligus → **Commit changes**.
4. (Opsional) Ubah nama `gitignore.txt` menjadi `.gitignore`.

## Cara pasang di Railway (pemula)
1. Pastikan semua file sudah ada di repo GitHub.
2. Di Railway: **New Project → Deploy from GitHub repo** → pilih repo.
3. **Variables**: isi `ADMIN_PASSWORD`, `SECRET_KEY` (teks acak panjang), `DATA_DIR=/data`.
4. **Volume**: tambahkan volume dengan mount path `/data` (supaya database & video tidak hilang saat redeploy).
5. **Settings → Networking → Generate Domain**. Catat alamatnya, misalnya `https://affiliatepro.up.railway.app`.
6. Buka web → masuk → **Pengaturan** → isi URL web tadi.

## Menghubungkan TikTok
1. Buka https://developers.tiktok.com → **Manage apps → Create app**.
2. Tambah produk **Login Kit** dan **Content Posting API** (aktifkan *Direct Post* kalau ingin mode posting langsung).
3. Scope: `user.info.basic`, `video.upload`, `video.publish`.
4. Redirect URI: `https://ALAMAT-ANDA/tiktok/callback` (persis seperti yang tampil di menu Akun).
5. Salin **Client Key** dan **Client Secret** ke Pengaturan.
6. Menu **Akun TikTok → Hubungkan akun**, lalu login dengan tiap akun affiliate.

## Riset produk dengan Apify
1. Daftar di https://apify.com, lalu ambil token di Settings → Integrations.
2. Pilih actor TikTok Shop yang mendukung **Indonesia**. Isi nama actor dan contoh input JSON-nya di Pengaturan (pakai `{keyword}` untuk kata kunci).
3. Di menu Riset Produk, cari kata kunci. Tekan **Perbarui semua data** setiap hari (atau minimal 2 kali dengan jeda ≥12 jam) agar penjualan per hari dan tren mulai terhitung.
4. **Radar Iklan**: isi actor Creative Center (mis. `lergassy~tiktok-top-ads-scraper`) dan sesuaikan input JSON-nya (negara `ID`). Tekan **Pindai iklan**. Iklan dicocokkan ke produk lewat link iklan, nama toko, dan kata pada judul. Iklan yang belum cocok punya tombol **Cari produknya**.
5. **Cek iklan manual**: kalau scraper memberi kolom iklan, status terisi otomatis. Kalau tidak, buka halaman produk → tombol cek → tandai "Pakai iklan"/"Tanpa iklan".

## Alur harian
1. Ambil video materi dari Affiliate Center (produk → materi/konten) dan simpan ke HP/PC.
2. Buka **Antrean Video** → pilih produk → tulis caption → pilih video sekaligus → Upload.
3. Tekan **Jadwalkan**. Sistem membagi video ke akun & jam (bawaan 08:00–22:00 WIB).
4. Saat draf masuk, Telegram memberi tahu produk yang harus dipasang. Pasang keranjang → Post → tekan **Sudah post** di dashboard.

## Jalankan di komputer sendiri
```
pip install -r requirements.txt
python app.py        # buka http://localhost:8080 (sandi bawaan: admin123)
```
