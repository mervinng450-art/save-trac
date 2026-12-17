# Personal Expense & Savings Tracker (Vite + Python REST API + SQLite)

Frontend sudah memakai **Vite** (`index.html`, `src/main.js`, `src/styles.css`, `vite.config.js`), sementara backend & database SQLite tetap dijalankan lewat `server.py` (otomatis ikut nyala saat menjalankan `npm run dev`).

## Prasyarat
- **Node.js** (sudah termasuk `npm`)
- **Python 3** (tanpa perlu `pip install` apa pun)

## Cara Menjalankan (Mode Development)
1. Ekstrak folder ini, lalu buka terminal di dalam folder `expense-tracker-vite/`.
2. Install Vite:
   ```bash
   npm install
   ```
   *(Jika ingin selalu pakai versi Vite terbaru yang cocok dengan Node.js di komputermu: `npm install -D vite`)*
3. Jalankan Vite + Backend SQLite sekaligus:
   ```bash
   npm run dev
   ```
4. Buka browser ke alamat yang ditampilkan Vite (biasanya `http://127.0.0.1:5173`).
   Semua request `/api/...` otomatis di-proxy Vite ke `server.py` di `http://127.0.0.1:8000`.

### Perintah Tambahan
- `npm run dev:ui` — hanya menjalankan Vite dev server (bila `server.py` sudah nyala di terminal lain)
- `npm run dev:api` — hanya menjalankan `server.py`
- `npm run build` — build frontend produksi ke folder `dist/`
- `npm run preview` — preview hasil build `dist/` lewat Vite

Setelah `npm run build`, kamu juga bisa menjalankan `python3 server.py` (atau `python server.py` di Windows) dan membuka `http://127.0.0.1:8000` karena `server.py` otomatis menyajikan isi folder `dist/`.

## Migrasi Data Lama dari Program C (`aol_argoprog-v3.c`)
1. Daftar akun terlebih dahulu melalui aplikasi web.
2. Jalankan:
   ```bash
   python3 scripts/migrate_from_c.py --username <username> --file path/ke/data_<username>.txt
   ```
   *(Di Windows, gunakan `python` jika `python3` tidak tersedia.)*

## Catatan Port Kustom
Jika port `8000` sudah dipakai aplikasi lain:
- macOS / Linux: `PORT=8080 npm run dev`
- Windows PowerShell: `$env:PORT="8080"; npm run dev`
- Windows CMD: `set PORT=8080 && npm run dev`
