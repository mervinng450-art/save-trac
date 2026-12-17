#!/usr/bin/env python3
"""Migrasi file data_<username>.txt dari aol_argoprog-v3.c ke database SQLite.

Format file lama (saveData di aol_argoprog-v3.c):
  Baris 1 : <totalData> <nextId> <targetTabungan> <batasPengeluaran>
  Baris 2+: <id>|<tanggal>|<jenis>|<kategori>|<jumlah>|<catatan>

Catatan: Password hash lama tidak dikonversi karena tidak reversible.
Buat akun baru dulu di aplikasi web, lalu jalankan skrip ini.

Contoh:
    python3 scripts/migrate_from_c.py --username budi --file path/ke/data_budi.txt
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402


def migrate(username: str, file_path: str) -> None:
    if not os.path.isfile(file_path):
        raise SystemExit(f"File tidak ditemukan: {file_path}")

    server.init_db()
    u = server.validate_username(username)
    conn = server.get_conn()
    try:
        user_row = conn.execute("SELECT * FROM users WHERE username = ?", (u,)).fetchone()
        if user_row is None:
            raise SystemExit(
                f"Akun '{u}' belum ada. Daftar dulu lewat aplikasi web, lalu jalankan ulang skrip ini."
            )
        user_id = int(user_row["id"])
        target_c = 0
        batas_c = 0
        txs = []
        skipped = 0

        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            lines = [ln.strip() for ln in f if ln.strip()]

        start_idx = 0
        if lines:
            header_parts = lines[0].split()
            if len(header_parts) >= 4 and header_parts[0].isdigit() and header_parts[1].isdigit():
                try:
                    target_c = server.parse_nominal_id(
                        header_parts[2], allow_zero=True, allow_dot_decimal_str=True
                    )
                    batas_c = server.parse_nominal_id(
                        header_parts[3], allow_zero=True, allow_dot_decimal_str=True
                    )
                    start_idx = 1
                except ValueError:
                    start_idx = 0

        for line_no, line in enumerate(lines[start_idx:], start=start_idx + 1):
            parts = line.split("|")
            if len(parts) < 6:
                skipped += 1
                continue
            try:
                tgl_iso = server.parse_date_input(parts[1], allow_future_in_current_year=False)
                jenis = server.validate_jenis(parts[2])
                kat = server.validate_kategori(parts[3])
                amt_c = server.parse_nominal_id(parts[4], allow_zero=False, allow_dot_decimal_str=True)
                cat = server.validate_catatan("|".join(parts[5:]))
                txs.append((user_id, tgl_iso, jenis, kat, amt_c, cat))
            except ValueError as exc:
                print(f"[SKIP baris {line_no}] {exc}")
                skipped += 1

        now = server.utc_now_iso()
        with server.DB_WRITE_LOCK:
            conn.executemany(
                """
                INSERT INTO transactions
                    (user_id, tanggal, jenis, kategori, amount_cents, catatan, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [(uid, t, j, k, a, c, now, now) for uid, t, j, k, a, c in txs],
            )
            if target_c > 0 or batas_c > 0:
                conn.execute(
                    """
                    UPDATE users
                    SET target_tabungan_cents = MAX(target_tabungan_cents, ?),
                        batas_pengeluaran_cents = MAX(batas_pengeluaran_cents, ?),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (target_c, batas_c, now, user_id),
                )
            conn.commit()

        print(f"Migrasi selesai untuk akun '{u}':")
        print(f"  Transaksi diimpor : {len(txs)}")
        print(f"  Baris dilewati    : {skipped}")
        print(f"  Target tabungan   : {server.format_rupiah(target_c)}")
        print(f"  Batas pengeluaran : {server.format_rupiah(batas_c)}")
    finally:
        conn.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Migrasi data_<user>.txt dari aol_argoprog-v3.c ke SQLite")
    p.add_argument("--username", required=True, help="Username akun yang sudah terdaftar di aplikasi web")
    p.add_argument("--file", required=True, help="Path ke file data_<username>.txt lama")
    args = p.parse_args()
    migrate(args.username, args.file)
