# TikTok Streak Keeper

Script kecil yang mengirim satu chat (default 🔥) per hari ke teman-teman TikTok supaya streak tetap jalan, tanpa kamu harus membuka TikTok.

- Jalan otomatis di background: setiap login/boot, setiap jam `00:01`, dan cek ulang tiap 30 menit.
- Tiap teman hanya dapat satu pesan per hari. Kalau gagal, script menunggu dulu sebelum coba lagi (±1 jam, atau 3 jam kalau TikTok membalas Access Denied).
- Memakai **Brave** asli kamu, bukan browser otomatis, supaya tidak kena blokir anti-bot TikTok.
- Bisa dipakai di **macOS** dan **Windows**. Butuh Brave dan Python 3.8+, tanpa library tambahan.

> TikTok melarang automasi di aturan pemakaiannya. Satu pesan sehari risikonya kecil, tapi tetap ada risiko akun kena tindakan. Streak juga butuh balasan dari temanmu, dan script ini hanya mengirim bagian kamu. TikTok versi web tidak bisa mengirim sticker, jadi yang dikirim berupa teks/emoji.

## Cara kerja per OS

| | macOS | Windows |
|---|---|---|
| Kontrol Brave | AppleScript ke Brave kamu sendiri | DevTools Protocol ke Brave dengan **profil khusus** |
| Login TikTok | pakai login yang sudah ada di Brave | login sekali di profil khusus (`streak login`) |
| Jendela | jendela Brave baru, langsung di-minimize | jendela Brave muncul sebentar (±1 menit), lalu tertutup sendiri |
| Jadwal | launchd | Task Scheduler |

Kenapa Windows pakai profil khusus? AppleScript hanya ada di macOS. Di Windows script mengontrol Brave lewat DevTools, sedangkan Brave (seperti Chrome 136+) tidak mengizinkan DevTools di profil utama. Jendelanya juga tidak bisa di-minimize: halaman yang tidak terlihat berhenti dirender dan TikTok ikut macet.

## Pasang di macOS

1. Login TikTok di Brave.
2. Di menu bar Brave, buka **View → Developer**, lalu centang **Allow JavaScript from Apple Events**.
3. Jalankan:
   ```bash
   ./install.sh
   ```
4. Isi nama teman di `~/.tiktok-streak/config.json` (lihat bagian Config).
5. Cek, coba, lalu nyalakan:
   ```bash
   ~/.tiktok-streak/streak check
   ```
   ```bash
   ~/.tiktok-streak/streak test
   ```
   ```bash
   ~/.tiktok-streak/streak enable
   ```
   Waktu pertama kali jalan akan muncul prompt macOS "… wants to control Brave Browser". Klik **Allow**.

## Pasang di Windows

1. Install [Brave](https://brave.com) dan [Python 3](https://www.python.org/downloads/) (centang **Add python.exe to PATH**).
2. Buka PowerShell di folder ini, lalu jalankan:
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1
   ```
3. Login TikTok di profil khusus:
   ```powershell
   & "$env:USERPROFILE\.tiktok-streak\streak.cmd" login
   ```
   Login di jendela Brave yang terbuka, lalu tutup jendelanya.
4. Isi nama teman:
   ```powershell
   notepad "$env:USERPROFILE\.tiktok-streak\config.json"
   ```
5. Cek, coba, lalu nyalakan:
   ```powershell
   & "$env:USERPROFILE\.tiktok-streak\streak.cmd" check
   ```
   ```powershell
   & "$env:USERPROFILE\.tiktok-streak\streak.cmd" test
   ```
   ```powershell
   & "$env:USERPROFILE\.tiktok-streak\streak.cmd" enable
   ```
   `check` harus menampilkan `Visibility tab : visible`. Kalau tertulis `hidden`, jangan minimize jendela Brave yang muncul.

## Config

`config.json`:

```json
{
  "targets": [
    {"name": "nama_teman_1"},
    {"name": "nama_teman_2"}
  ],
  "message": "🔥",
  "earliest_time": "00:01"
}
```

- `targets`: nama teman **persis** seperti yang tampil di daftar chat TikTok web. Setelah run pertama, ID chat disimpan di `state.json`, jadi kalau temanmu ganti nama pun tetap ketemu.
- `message`: isi pesan.
- `earliest_time`: jam paling awal pengiriman.
- Opsional:
  - `window`: `"minimized"` atau `"normal"`. Hanya berlaku di macOS.
  - `driver`: `"auto"`, `"applescript"`, atau `"devtools"`.
  - `brave_path`: lokasi Brave kalau tidak terdeteksi otomatis.
  - `debug_port`: port DevTools, default `9333`.

## Perintah

| Perintah | Fungsi |
|---|---|
| `streak login` | buka halaman login TikTok di Brave |
| `streak check` | cek kontrol Brave dan login TikTok |
| `streak test [--show]` | dry run: buka chat dan ketik pesan, **tidak** dikirim |
| `streak run [--force]` | kirim streak hari ini (ini yang dipanggil jadwal) |
| `streak enable` / `disable` | nyalakan / matikan jadwal otomatis |
| `streak status` | status per teman dan log terakhir |

Log ada di `~/.tiktok-streak/logs/streak.log`. Kalau ada masalah (perlu login ulang, setting Brave mati, dan sebagainya), kamu dapat notifikasi maksimal sekali sehari.
