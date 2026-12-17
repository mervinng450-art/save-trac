#!/usr/bin/env python3
"""
Personal Expense & Savings Tracker — Backend REST API + SQLite + Web App Server
Konversi penuh dari aol_argoprog-v3.c menjadi aplikasi web multi-user dengan database SQLite.
Tanpa dependency eksternal (100% Python 3 standard library).

Jalankan:
    python3 server.py
Lalu buka:
    http://127.0.0.1:8000
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import hmac
import io
import json
import math
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.parse
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_DIR = os.path.join(BASE_DIR, "database")
DB_PATH = os.environ.get("DB_PATH", os.path.join(DB_DIR, "expense_tracker.db"))
SCHEMA_PATH = os.path.join(DB_DIR, "schema_sqlite.sql")
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
DIST_DIR = os.path.join(BASE_DIR, "dist")

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "").strip()

MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_NOMINAL_CENTS = 100_000_000_000_000 * 100  # Rp 100 triliun (1e14)
SESSION_DAYS = 7
PBKDF2_ITERATIONS = 200_000

MIN_USERNAME = 3
MAX_USERNAME = 20
MIN_PASSWORD = 4
MAX_PASSWORD = 72
MAX_KATEGORI = 40
MAX_CATATAN = 120

USERNAME_RE = re.compile(r"^[a-z0-9_]+$")
KATEGORI_RE = re.compile(r"^[A-Za-z0-9 \-&\./\(\)']+$")
ID_GROUPED_RE = re.compile(r"^\d{1,3}(\.\d{3})+$")
PLAIN_DIGITS_RE = re.compile(r"^\d+$")
DOT_DECIMAL_RE = re.compile(r"^\d+\.\d{1,2}$")
TX_ID_ROUTE_RE = re.compile(r"^/api/v1/transactions/(\d+)$")

MONTH_NAMES_ID = [
    "", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des"
]

DB_WRITE_LOCK = threading.Lock()
LOGIN_ATTEMPTS: Dict[Tuple[str, str], List[float]] = {}
LOGIN_LOCK = threading.Lock()
MAX_LOGIN_FAILURES = 10
LOGIN_WINDOW_SEC = 300


# ============================================================
# DATABASE HELPERS
# ============================================================

def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 15000;")
    return conn


def init_db() -> None:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    with DB_WRITE_LOCK:
        conn = get_conn()
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
                conn.executescript(f.read())
            conn.commit()
        finally:
            conn.close()


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_local() -> dt.date:
    return dt.date.today()


# ============================================================
# SECURITY & AUTH HELPERS
# ============================================================

def hash_password(password: str, salt_hex: Optional[str] = None) -> Tuple[str, str]:
    if salt_hex is None:
        salt_hex = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        PBKDF2_ITERATIONS,
    )
    return salt_hex, dk.hex()


def verify_password(password: str, salt_hex: str, expected_hash: str) -> bool:
    _, computed = hash_password(password, salt_hex)
    return hmac.compare_digest(computed, expected_hash)


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_session(conn: sqlite3.Connection, user_id: int) -> Tuple[str, str]:
    raw_token = secrets.token_urlsafe(32)
    token_digest = hash_token(raw_token)
    expires_at = (
        dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=SESSION_DAYS)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    now = utc_now_iso()
    conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
    conn.execute(
        "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
        (token_digest, user_id, now, expires_at),
    )
    return raw_token, expires_at


def check_login_rate_limit(ip: str, username: str) -> Optional[int]:
    key = (ip, username.lower())
    now = time.monotonic()
    with LOGIN_LOCK:
        attempts = [t for t in LOGIN_ATTEMPTS.get(key, []) if now - t < LOGIN_WINDOW_SEC]
        LOGIN_ATTEMPTS[key] = attempts
        if len(attempts) >= MAX_LOGIN_FAILURES:
            retry_after = int(LOGIN_WINDOW_SEC - (now - attempts[0])) + 1
            return max(retry_after, 1)
    return None


def record_login_failure(ip: str, username: str) -> None:
    key = (ip, username.lower())
    now = time.monotonic()
    with LOGIN_LOCK:
        attempts = [t for t in LOGIN_ATTEMPTS.get(key, []) if now - t < LOGIN_WINDOW_SEC]
        attempts.append(now)
        LOGIN_ATTEMPTS[key] = attempts


def clear_login_failures(ip: str, username: str) -> None:
    with LOGIN_LOCK:
        LOGIN_ATTEMPTS.pop((ip, username.lower()), None)


# ============================================================
# FORMAT & VALIDATION HELPERS
# ============================================================

def cents_to_float(cents: int) -> float:
    return round(cents / 100.0, 2)


def cents_to_csv_str(cents: int) -> str:
    if cents % 100 == 0:
        return str(cents // 100)
    return f"{cents // 100}.{cents % 100:02d}"


def format_rupiah(cents: int) -> str:
    neg = cents < 0
    abs_cents = abs(cents)
    whole = abs_cents // 100
    frac = abs_cents % 100
    whole_str = f"{whole:,}".replace(",", ".")
    prefix = "-Rp " if neg else "Rp "
    if frac != 0:
        return f"{prefix}{whole_str},{frac:02d}"
    return f"{prefix}{whole_str}"


def parse_nominal_id(val: Any, allow_zero: bool = False, allow_dot_decimal_str: bool = False) -> int:
    """
    Parse nominal uang menjadi integer sen (rupiah x 100).
    String mendukung format Indonesia (50000, 50.000, 1.250.000, 50.000,50, Rp 50.000).
    Jika allow_dot_decimal_str=True (khusus impor CSV), format 50000.50 juga diterima.
    """
    if isinstance(val, bool) or val is None:
        raise ValueError("Nominal harus berupa angka atau teks nominal valid.")

    if isinstance(val, (int, float)):
        if not math.isfinite(val):
            raise ValueError("Nominal tidak valid.")
        try:
            d = Decimal(str(val))
        except InvalidOperation as exc:
            raise ValueError("Nominal tidak valid.") from exc
        if d < 0:
            raise ValueError("Nominal tidak boleh negatif.")
        exp = d.as_tuple().exponent
        if isinstance(exp, int) and exp < -2:
            raise ValueError("Nominal maksimal 2 angka di belakang koma.")
        cents = int((d * 100).to_integral_exact())
    elif isinstance(val, str):
        s = val.strip()
        if not s:
            raise ValueError("Nominal tidak boleh kosong.")
        if s[:2].lower() == "rp":
            s = s[2:].strip()
        if not s:
            raise ValueError("Nominal tidak boleh kosong.")
        if s[0] in "+-" or any(c.isspace() for c in s):
            raise ValueError("Format nominal tidak valid.")

        if allow_dot_decimal_str and "," not in s and DOT_DECIMAL_RE.match(s):
            whole_s, frac_s = s.split(".")
            cents = int(whole_s) * 100 + int(frac_s.ljust(2, "0"))
        else:
            if s.count(",") > 1:
                raise ValueError("Format desimal menggunakan satu koma (contoh: 50.000,50).")
            if "," in s:
                int_part, dec_part = s.split(",", 1)
                if not dec_part.isdigit() or len(dec_part) > 2:
                    raise ValueError("Desimal setelah koma harus 1–2 digit angka (contoh: 50.000,50).")
                dec_cents = int(dec_part.ljust(2, "0"))
            else:
                int_part = s
                dec_cents = 0

            if not int_part:
                raise ValueError("Bagian angka nominal tidak valid.")
            if not (PLAIN_DIGITS_RE.match(int_part) or ID_GROUPED_RE.match(int_part)):
                raise ValueError(
                    "Gunakan titik hanya sebagai pemisah ribuan (contoh: 50.000 atau 50.000,50)."
                )
            cents = int(int_part.replace(".", "")) * 100 + dec_cents
    else:
        raise ValueError("Tipe data nominal tidak valid.")

    if cents > MAX_NOMINAL_CENTS:
        raise ValueError("Nominal melebihi batas maksimum (Rp 100.000.000.000.000).")
    if not allow_zero and cents <= 0:
        raise ValueError("Nominal harus lebih dari 0.")
    if allow_zero and cents < 0:
        raise ValueError("Nominal tidak boleh negatif.")
    return cents


def parse_date_input(raw: Any, allow_future_in_current_year: bool = False) -> str:
    if not isinstance(raw, str):
        raise ValueError("Tanggal harus berupa string (DD-MM-YYYY atau YYYY-MM-DD).")
    s = raw.strip()
    if not s:
        raise ValueError("Tanggal tidak boleh kosong.")

    m_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", s)
    m_id = re.match(r"^(\d{2})-(\d{2})-(\d{4})$", s)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
    elif m_id:
        d, mo, y = int(m_id.group(1)), int(m_id.group(2)), int(m_id.group(3))
    else:
        raise ValueError("Format tanggal harus DD-MM-YYYY atau YYYY-MM-DD.")

    try:
        parsed = dt.date(y, mo, d)
    except ValueError as exc:
        raise ValueError(f"Tanggal kalender tidak valid: {s}.") from exc

    today = today_local()
    if parsed.year < 2000:
        raise ValueError("Tahun tanggal minimal 2000.")
    if allow_future_in_current_year:
        if parsed.year > today.year:
            raise ValueError(f"Tahun tanggal maksimal {today.year}.")
    else:
        if parsed > today:
            raise ValueError(f"Tanggal tidak boleh melebihi hari ini ({iso_to_id(today.isoformat())}).")
    return parsed.isoformat()


def parse_month_year(raw: str) -> Tuple[int, int]:
    s = raw.strip()
    m1 = re.match(r"^(\d{2})-(\d{4})$", s)
    m2 = re.match(r"^(\d{4})-(\d{2})$", s)
    if m1:
        mo, y = int(m1.group(1)), int(m1.group(2))
    elif m2:
        y, mo = int(m2.group(1)), int(m2.group(2))
    else:
        raise ValueError("Format bulan harus MM-YYYY atau YYYY-MM.")
    if not (1 <= mo <= 12) or y < 2000 or y > today_local().year:
        raise ValueError(f"Bulan atau tahun tidak valid: {s}.")
    return y, mo


def iso_to_id(iso_str: str) -> str:
    y, m, d = iso_str.split("-")
    return f"{d}-{m}-{y}"


def validate_username(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("Username harus berupa teks.")
    u = raw.strip().lower()
    if len(u) < MIN_USERNAME or len(u) > MAX_USERNAME:
        raise ValueError(f"Username harus {MIN_USERNAME}–{MAX_USERNAME} karakter.")
    if not USERNAME_RE.match(u):
        raise ValueError("Username hanya boleh berisi huruf kecil, angka, dan garis bawah (_).")
    return u


def validate_password(raw: Any, field_name: str = "Password") -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{field_name} harus berupa teks.")
    if len(raw) < MIN_PASSWORD or len(raw) > MAX_PASSWORD:
        raise ValueError(f"{field_name} harus {MIN_PASSWORD}–{MAX_PASSWORD} karakter.")
    return raw


def validate_jenis(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("Jenis harus 'Pemasukan' atau 'Pengeluaran'.")
    s = raw.strip().lower()
    if s in ("pemasukan", "masuk", "income", "1"):
        return "Pemasukan"
    if s in ("pengeluaran", "keluar", "expense", "2"):
        return "Pengeluaran"
    raise ValueError("Jenis harus 'Pemasukan' atau 'Pengeluaran'.")


def clean_single_line(s: str) -> str:
    return re.sub(r"[\r\n\t\x00-\x1f\x7f]+", " ", s).strip()


def validate_kategori(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("Kategori harus berupa teks.")
    k = clean_single_line(raw)
    if not k:
        raise ValueError("Kategori tidak boleh kosong.")
    if len(k) > MAX_KATEGORI:
        raise ValueError(f"Kategori maksimal {MAX_KATEGORI} karakter.")
    if not KATEGORI_RE.match(k):
        raise ValueError("Kategori hanya boleh huruf, angka, spasi, dan simbol - & / . ( ) '.")
    if not any(ch.isalnum() for ch in k):
        raise ValueError("Kategori minimal mengandung 1 huruf atau angka.")
    return k


def validate_catatan(raw: Any) -> str:
    if raw is None:
        return "-"
    if not isinstance(raw, str):
        raise ValueError("Catatan harus berupa teks.")
    c = clean_single_line(raw)
    if not c:
        return "-"
    if len(c) > MAX_CATATAN:
        raise ValueError(f"Catatan maksimal {MAX_CATATAN} karakter.")
    return c


def serialize_user(row: sqlite3.Row) -> Dict[str, Any]:
    target = int(row["target_tabungan_cents"])
    batas = int(row["batas_pengeluaran_cents"])
    return {
        "id": row["id"],
        "username": row["username"],
        "target_tabungan": cents_to_float(target),
        "target_tabungan_formatted": format_rupiah(target),
        "batas_pengeluaran": cents_to_float(batas),
        "batas_pengeluaran_formatted": format_rupiah(batas),
        "created_at": row["created_at"],
    }


def serialize_tx(row: sqlite3.Row) -> Dict[str, Any]:
    amt = int(row["amount_cents"])
    return {
        "id": row["id"],
        "tanggal": row["tanggal"],
        "tanggal_id": iso_to_id(row["tanggal"]),
        "jenis": row["jenis"],
        "kategori": row["kategori"],
        "jumlah": cents_to_float(amt),
        "jumlah_cents": amt,
        "jumlah_formatted": format_rupiah(amt),
        "catatan": row["catatan"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


# ============================================================
# QUERY / STATS / EXPORT HELPERS
# ============================================================

def build_filter_query(user_id: int, qs: Dict[str, List[str]]) -> Tuple[str, List[Any], str, List[str]]:
    def first(key: str) -> str:
        vals = qs.get(key)
        return vals[0].strip() if vals else ""

    clauses = ["user_id = ?"]
    params: List[Any] = [user_id]
    descriptions: List[str] = []

    search_id = first("search_id")
    if search_id:
        if not search_id.isdigit():
            raise ValueError("search_id harus berupa angka positif.")
        clauses.append("id = ?")
        params.append(int(search_id))
        descriptions.append(f"ID = #{search_id}")

    q = first("q")
    if q:
        like = f"%{q}%"
        clauses.append("(kategori LIKE ? COLLATE NOCASE OR catatan LIKE ? COLLATE NOCASE)")
        params.extend([like, like])
        descriptions.append(f"Cari '{q}'")

    search_kat = first("search_kategori")
    if search_kat:
        clauses.append("kategori LIKE ? COLLATE NOCASE")
        params.append(f"%{search_kat}%")
        descriptions.append(f"Kategori ~ '{search_kat}'")

    search_cat = first("search_catatan")
    if search_cat:
        clauses.append("catatan LIKE ? COLLATE NOCASE")
        params.append(f"%{search_cat}%")
        descriptions.append(f"Catatan ~ '{search_cat}'")

    bulan = first("bulan")
    if bulan:
        y, mo = parse_month_year(bulan)
        prefix = f"{y:04d}-{mo:02d}-%"
        clauses.append("tanggal LIKE ?")
        params.append(prefix)
        descriptions.append(f"Bulan {mo:02d}-{y:04d}")

    tgl_mulai = first("tanggal_mulai")
    tgl_akhir = first("tanggal_akhir")
    if tgl_mulai:
        iso_start = parse_date_input(tgl_mulai, allow_future_in_current_year=True)
        clauses.append("tanggal >= ?")
        params.append(iso_start)
        descriptions.append(f"Dari {iso_to_id(iso_start)}")
    if tgl_akhir:
        iso_end = parse_date_input(tgl_akhir, allow_future_in_current_year=True)
        clauses.append("tanggal <= ?")
        params.append(iso_end)
        descriptions.append(f"Sampai {iso_to_id(iso_end)}")
    if tgl_mulai and tgl_akhir:
        if parse_date_input(tgl_mulai, True) > parse_date_input(tgl_akhir, True):
            raise ValueError("Tanggal mulai tidak boleh lebih besar dari tanggal akhir.")

    jenis = first("jenis")
    if jenis:
        j = validate_jenis(jenis)
        clauses.append("jenis = ?")
        params.append(j)
        descriptions.append(f"Jenis = {j}")

    min_nom = first("min_nominal")
    max_nom = first("max_nominal")
    min_c: Optional[int] = None
    max_c: Optional[int] = None
    if min_nom:
        min_c = parse_nominal_id(min_nom, allow_zero=True, allow_dot_decimal_str=True)
        clauses.append("amount_cents >= ?")
        params.append(min_c)
        descriptions.append(f"Min {format_rupiah(min_c)}")
    if max_nom:
        max_c = parse_nominal_id(max_nom, allow_zero=True, allow_dot_decimal_str=True)
        clauses.append("amount_cents <= ?")
        params.append(max_c)
        descriptions.append(f"Max {format_rupiah(max_c)}")
    if min_c is not None and max_c is not None and min_c > max_c:
        raise ValueError("Nominal minimum tidak boleh lebih besar dari nominal maksimum.")

    sort_map = {
        "id_asc": "id ASC",
        "id_desc": "id DESC",
        "nominal_desc": "amount_cents DESC, id DESC",
        "nominal_asc": "amount_cents ASC, id ASC",
        "tanggal_desc": "tanggal DESC, id DESC",
        "tanggal_asc": "tanggal ASC, id ASC",
        "kategori_asc": "LOWER(kategori) ASC, id ASC",
    }
    sort_key = first("sort") or "tanggal_desc"
    if sort_key not in sort_map:
        raise ValueError("Parameter sort tidak valid.")

    where_sql = " AND ".join(clauses)
    return where_sql, params, sort_map[sort_key], descriptions


def compute_summary_from_rows(rows: List[sqlite3.Row]) -> Dict[str, Any]:
    total_masuk = 0
    total_keluar = 0
    for r in rows:
        amt = int(r["amount_cents"])
        if r["jenis"] == "Pemasukan":
            total_masuk += amt
        else:
            total_keluar += amt
    saldo = total_masuk - total_keluar
    return {
        "count": len(rows),
        "total_pemasukan": cents_to_float(total_masuk),
        "total_pemasukan_formatted": format_rupiah(total_masuk),
        "total_pengeluaran": cents_to_float(total_keluar),
        "total_pengeluaran_formatted": format_rupiah(total_keluar),
        "sisa_saldo": cents_to_float(saldo),
        "sisa_saldo_formatted": format_rupiah(saldo),
        "_masuk_cents": total_masuk,
        "_keluar_cents": total_keluar,
        "_saldo_cents": saldo,
    }


def compute_statistics(conn: sqlite3.Connection, user_row: sqlite3.Row) -> Dict[str, Any]:
    user_id = int(user_row["id"])
    target_cents = int(user_row["target_tabungan_cents"])
    batas_cents = int(user_row["batas_pengeluaran_cents"])
    today = today_local()
    cur_ym = f"{today.year:04d}-{today.month:02d}"

    rows = conn.execute(
        "SELECT tanggal, jenis, kategori, amount_cents FROM transactions WHERE user_id = ?",
        (user_id,),
    ).fetchall()

    total_masuk = 0
    total_keluar = 0
    cnt_masuk = 0
    cnt_keluar = 0
    max_masuk = 0
    max_keluar = 0
    bulan_masuk = 0
    bulan_keluar = 0

    monthly: Dict[str, Dict[str, int]] = {}
    kat_bulan: Dict[str, Dict[str, Any]] = {}
    kat_semua: Dict[str, Dict[str, Any]] = {}

    for r in rows:
        amt = int(r["amount_cents"])
        ym = r["tanggal"][:7]
        kat = r["kategori"]
        kat_key = kat.lower()
        m_bucket = monthly.setdefault(ym, {"masuk": 0, "keluar": 0, "count": 0})
        m_bucket["count"] += 1

        if r["jenis"] == "Pemasukan":
            total_masuk += amt
            cnt_masuk += 1
            if amt > max_masuk:
                max_masuk = amt
            m_bucket["masuk"] += amt
            if ym == cur_ym:
                bulan_masuk += amt
        else:
            total_keluar += amt
            cnt_keluar += 1
            if amt > max_keluar:
                max_keluar = amt
            m_bucket["keluar"] += amt

            item_all = kat_semua.setdefault(kat_key, {"kategori": kat, "total": 0, "count": 0})
            item_all["total"] += amt
            item_all["count"] += 1

            if ym == cur_ym:
                bulan_keluar += amt
                item_mo = kat_bulan.setdefault(kat_key, {"kategori": kat, "total": 0, "count": 0})
                item_mo["total"] += amt
                item_mo["count"] += 1

    saldo = total_masuk - total_keluar
    avg_masuk = total_masuk // cnt_masuk if cnt_masuk else 0
    avg_keluar = total_keluar // cnt_keluar if cnt_keluar else 0

    if total_masuk > 0:
        rasio = round((saldo / total_masuk) * 100.0, 2)
        if rasio >= 20:
            status_keuangan = "SEHAT"
        elif rasio >= 0:
            status_keuangan = "WASPADA"
        else:
            status_keuangan = "DEFISIT"
    else:
        rasio = None
        status_keuangan = "DEFISIT" if total_keluar > 0 else "BELUM_ADA_DATA"

    # Progress target tabungan
    if target_cents > 0:
        target_persen = round(max(0.0, (saldo / target_cents) * 100.0), 2)
        target_kurang = max(0, target_cents - saldo)
        target_tercapai = saldo >= target_cents
    else:
        target_persen = 0.0
        target_kurang = 0
        target_tercapai = False

    # Status batas pengeluaran bulanan
    if batas_cents > 0:
        batas_persen = round((bulan_keluar / batas_cents) * 100.0, 2)
        batas_selisih = batas_cents - bulan_keluar
        batas_melebihi = bulan_keluar > batas_cents
    else:
        batas_persen = 0.0
        batas_selisih = 0
        batas_melebihi = False

    # Top 5 kategori
    def build_top(source: Dict[str, Dict[str, Any]], denom: int) -> List[Dict[str, Any]]:
        sorted_items = sorted(source.values(), key=lambda x: (-x["total"], x["kategori"].lower()))[:5]
        return [
            {
                "kategori": item["kategori"],
                "total": cents_to_float(item["total"]),
                "total_formatted": format_rupiah(item["total"]),
                "count": item["count"],
                "persen": round((item["total"] / denom) * 100.0, 1) if denom > 0 else 0.0,
            }
            for item in sorted_items
        ]

    # Rekap 12 bulan terbaru (kronologis naik)
    sorted_months = sorted(monthly.keys())[-12:]
    rekap_bulanan = []
    for ym in sorted_months:
        y_s, m_s = ym.split("-")
        b = monthly[ym]
        selisih = b["masuk"] - b["keluar"]
        rekap_bulanan.append({
            "bulan": ym,
            "bulan_id": f"{m_s}-{y_s}",
            "label": f"{MONTH_NAMES_ID[int(m_s)]} {y_s}",
            "pemasukan": cents_to_float(b["masuk"]),
            "pemasukan_formatted": format_rupiah(b["masuk"]),
            "pengeluaran": cents_to_float(b["keluar"]),
            "pengeluaran_formatted": format_rupiah(b["keluar"]),
            "selisih": cents_to_float(selisih),
            "selisih_formatted": format_rupiah(selisih),
            "count": b["count"],
        })

    return {
        "bulan_ini": {
            "kode": cur_ym,
            "label": f"{MONTH_NAMES_ID[today.month]} {today.year}",
            "pemasukan": cents_to_float(bulan_masuk),
            "pemasukan_formatted": format_rupiah(bulan_masuk),
            "pengeluaran": cents_to_float(bulan_keluar),
            "pengeluaran_formatted": format_rupiah(bulan_keluar),
            "selisih": cents_to_float(bulan_masuk - bulan_keluar),
            "selisih_formatted": format_rupiah(bulan_masuk - bulan_keluar),
        },
        "total_transaksi": len(rows),
        "pemasukan": {
            "total": cents_to_float(total_masuk),
            "total_formatted": format_rupiah(total_masuk),
            "count": cnt_masuk,
            "rata_rata": cents_to_float(avg_masuk),
            "rata_rata_formatted": format_rupiah(avg_masuk),
            "terbesar": cents_to_float(max_masuk),
            "terbesar_formatted": format_rupiah(max_masuk),
        },
        "pengeluaran": {
            "total": cents_to_float(total_keluar),
            "total_formatted": format_rupiah(total_keluar),
            "count": cnt_keluar,
            "rata_rata": cents_to_float(avg_keluar),
            "rata_rata_formatted": format_rupiah(avg_keluar),
            "terbesar": cents_to_float(max_keluar),
            "terbesar_formatted": format_rupiah(max_keluar),
        },
        "sisa_saldo": cents_to_float(saldo),
        "sisa_saldo_formatted": format_rupiah(saldo),
        "rasio_tabungan": rasio,
        "status_keuangan": status_keuangan,
        "target_tabungan": {
            "target": cents_to_float(target_cents),
            "target_formatted": format_rupiah(target_cents),
            "progress_persen": target_persen,
            "progress_bar_persen": min(100.0, target_persen),
            "kekurangan": cents_to_float(target_kurang),
            "kekurangan_formatted": format_rupiah(target_kurang),
            "tercapai": target_tercapai,
        },
        "batas_pengeluaran": {
            "batas": cents_to_float(batas_cents),
            "batas_formatted": format_rupiah(batas_cents),
            "terpakai": cents_to_float(bulan_keluar),
            "terpakai_formatted": format_rupiah(bulan_keluar),
            "persen": batas_persen,
            "bar_persen": min(100.0, batas_persen),
            "selisih": cents_to_float(abs(batas_selisih)),
            "selisih_formatted": format_rupiah(abs(batas_selisih)),
            "melebihi": batas_melebihi,
        },
        "rekap_bulanan": rekap_bulanan,
        "top_kategori_bulan_ini": build_top(kat_bulan, bulan_keluar),
        "top_kategori_semua": build_top(kat_semua, total_keluar),
    }


def generate_txt_report(
    user_row: sqlite3.Row,
    rows: List[sqlite3.Row],
    filter_desc: List[str],
) -> str:
    now_str = dt.datetime.now().strftime("%d-%m-%Y %H:%M:%S")
    lines = [
        "=" * 92,
        "LAPORAN KEUANGAN PERSONAL EXPENSE & SAVINGS TRACKER",
        f"Pengguna : {user_row['username']}",
        f"Diekspor : {now_str}",
    ]
    if filter_desc:
        lines.append(f"Filter   : {', '.join(filter_desc)}")
    lines.append("=" * 92)
    lines.append(
        f"{'ID':>4}  {'Tanggal':<10}  {'Jenis':<11}  {'Kategori':<22}  {'Nominal':>18}  Catatan"
    )
    lines.append("-" * 92)
    for r in rows:
        kat = r["kategori"] if len(r["kategori"]) <= 22 else r["kategori"][:19] + "..."
        lines.append(
            f"{r['id']:>4}  {iso_to_id(r['tanggal']):<10}  {r['jenis']:<11}  "
            f"{kat:<22}  {format_rupiah(int(r['amount_cents'])):>18}  {r['catatan']}"
        )
    if not rows:
        lines.append("(Tidak ada transaksi pada laporan ini.)")
    lines.append("-" * 92)
    summary = compute_summary_from_rows(rows)
    lines.append(f"Jumlah Transaksi  : {summary['count']}")
    lines.append(f"Total Pemasukan   : {summary['total_pemasukan_formatted']}")
    lines.append(f"Total Pengeluaran : {summary['total_pengeluaran_formatted']}")
    lines.append(f"Sisa Saldo        : {summary['sisa_saldo_formatted']}")
    target_c = int(user_row["target_tabungan_cents"])
    if target_c > 0 and not filter_desc:
        pct = max(0.0, (summary["_saldo_cents"] / target_c) * 100.0)
        lines.append(f"Target Tabungan   : {format_rupiah(target_c)} ({pct:.1f}%)")
    lines.append("=" * 92)
    return "\n".join(lines) + "\n"


def generate_csv_report(rows: List[sqlite3.Row]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["ID", "Tanggal", "Jenis", "Kategori", "Jumlah", "Catatan"])
    for r in rows:
        writer.writerow([
            r["id"],
            iso_to_id(r["tanggal"]),
            r["jenis"],
            r["kategori"],
            cents_to_csv_str(int(r["amount_cents"])),
            r["catatan"],
        ])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def parse_csv_import(
    conn: sqlite3.Connection,
    user_id: int,
    csv_content: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    content = csv_content.lstrip("\ufeff")
    reader = csv.reader(io.StringIO(content))

    existing_sigs = set()
    for r in conn.execute(
        "SELECT tanggal, jenis, kategori, amount_cents, catatan FROM transactions WHERE user_id = ?",
        (user_id,),
    ).fetchall():
        existing_sigs.add((r["tanggal"], r["jenis"], r["kategori"].lower(), int(r["amount_cents"]), r["catatan"].lower()))

    seen_sigs = set(existing_sigs)
    parsed_items: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    total_rows = 0
    duplicate_count = 0
    total_masuk_c = 0
    total_keluar_c = 0

    for line_no, raw_row in enumerate(reader, start=1):
        if not raw_row or all(c.strip() == "" for c in raw_row):
            continue
        # Deteksi baris header otomatis
        if line_no == 1 or (total_rows == 0 and len(parsed_items) == 0 and len(errors) == 0):
            first_cols = [c.strip().lower() for c in raw_row[:3]]
            if "tanggal" in first_cols and "jenis" in first_cols:
                continue

        total_rows += 1
        try:
            cols = [c.strip() for c in raw_row]
            if len(cols) >= 6:
                tgl_s, jenis_s, kat_s, jum_s, cat_s = cols[1], cols[2], cols[3], cols[4], cols[5]
            elif len(cols) == 5:
                tgl_s, jenis_s, kat_s, jum_s, cat_s = cols[0], cols[1], cols[2], cols[3], cols[4]
            else:
                raise ValueError(f"Jumlah kolom harus 5 atau 6 (ditemukan {len(cols)}).")

            tanggal_iso = parse_date_input(tgl_s, allow_future_in_current_year=False)
            jenis = validate_jenis(jenis_s)
            kategori = validate_kategori(kat_s)
            amount_c = parse_nominal_id(jum_s, allow_zero=False, allow_dot_decimal_str=True)
            catatan = validate_catatan(cat_s)

            sig = (tanggal_iso, jenis, kategori.lower(), amount_c, catatan.lower())
            is_dup = sig in seen_sigs
            if is_dup:
                duplicate_count += 1
            else:
                seen_sigs.add(sig)

            if jenis == "Pemasukan":
                total_masuk_c += amount_c
            else:
                total_keluar_c += amount_c

            parsed_items.append({
                "line": line_no,
                "tanggal": tanggal_iso,
                "tanggal_id": iso_to_id(tanggal_iso),
                "jenis": jenis,
                "kategori": kategori,
                "amount_cents": amount_c,
                "jumlah": cents_to_float(amount_c),
                "jumlah_formatted": format_rupiah(amount_c),
                "catatan": catatan,
                "is_duplicate": is_dup,
            })
        except ValueError as exc:
            errors.append({"line": line_no, "reason": str(exc)})

    summary = {
        "total_rows": total_rows,
        "valid_count": len(parsed_items),
        "new_count": len(parsed_items) - duplicate_count,
        "duplicate_count": duplicate_count,
        "skipped_count": len(errors),
        "total_pemasukan": cents_to_float(total_masuk_c),
        "total_pemasukan_formatted": format_rupiah(total_masuk_c),
        "total_pengeluaran": cents_to_float(total_keluar_c),
        "total_pengeluaran_formatted": format_rupiah(total_keluar_c),
        "errors": errors[:20],
    }
    return parsed_items, summary


# ============================================================
# HTTP HANDLER
# ============================================================

class ExpenseAPIHandler(BaseHTTPRequestHandler):
    server_version = "ExpenseTrackerAPI/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Log ringkas tanpa token/password
        sys.stderr.write(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {self.address_string()} {format % args}\n")

    def _add_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none';",
        )
        if ALLOWED_ORIGIN:
            origin = self.headers.get("Origin", "")
            if origin == ALLOWED_ORIGIN:
                self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
                self.send_header("Access-Control-Expose-Headers", "Content-Disposition")
                self.send_header("Vary", "Origin")

    def send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self._add_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(self, status: int, data: bytes, content_type: str, download_name: Optional[str] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self._add_security_headers()
        self.end_headers()
        self.wfile.write(data)

    def send_error_json(self, status: int, message: str, extra: Optional[Dict[str, Any]] = None) -> None:
        payload: Dict[str, Any] = {"ok": False, "error": message}
        if extra:
            payload.update(extra)
        self.send_json(status, payload)

    def read_json_body(self) -> Dict[str, Any]:
        length_str = self.headers.get("Content-Length", "0")
        try:
            length = int(length_str)
        except ValueError as exc:
            raise ValueError("Header Content-Length tidak valid.") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("Ukuran payload melebihi batas maksimum (2 MB).")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Format JSON tidak valid.") from exc
        if not isinstance(data, dict):
            raise ValueError("Payload JSON harus berupa objek.")
        return data

    def get_bearer_token(self) -> Optional[str]:
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            tok = auth[7:].strip()
            return tok if tok else None
        return None

    def require_auth(self, conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
        raw_token = self.get_bearer_token()
        if not raw_token:
            self.send_error_json(401, "Autentikasi diperlukan. Silakan login terlebih dahulu.")
            return None
        token_digest = hash_token(raw_token)
        now = utc_now_iso()
        row = conn.execute(
            """
            SELECT u.* FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.expires_at > ?
            """,
            (token_digest, now),
        ).fetchone()
        if row is None:
            self.send_error_json(401, "Sesi tidak valid atau sudah kedaluwarsa. Silakan login ulang.")
            return None
        return row

    def client_ip(self) -> str:
        return self.client_address[0] if self.client_address else "unknown"

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._add_security_headers()
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if path.startswith("/api/"):
            self._handle_api("GET", path, qs)
        else:
            self._serve_static(path)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        self._handle_api("POST", parsed.path, urllib.parse.parse_qs(parsed.query))

    def do_PUT(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        self._handle_api("PUT", parsed.path, urllib.parse.parse_qs(parsed.query))

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        self._handle_api("DELETE", parsed.path, urllib.parse.parse_qs(parsed.query))

    def _serve_static(self, req_path: str) -> None:
        if req_path == "/":
            rel = "index.html"
        else:
            rel = req_path.lstrip("/")
        if ".." in rel.split("/"):
            self.send_error_json(403, "Akses ditolak.")
            return
        static_dir = DIST_DIR if os.path.isfile(os.path.join(DIST_DIR, "index.html")) else PUBLIC_DIR
        if not os.path.isfile(os.path.join(static_dir, "index.html")):
            msg = (
                "<!DOCTYPE html><html lang='id'><head><meta charset='utf-8'>"
                "<title>Expense Tracker API</title></head><body style='font-family:system-ui;padding:24px'>"
                "<h2>Backend API berjalan di port " + str(PORT) + "</h2>"
                "<p>Folder build frontend (<code>dist/</code>) belum ada.</p>"
                "<ul><li>Mode development (Vite + API sekaligus): jalankan <code>npm run dev</code></li>"
                "<li>Mode produksi lokal: jalankan <code>npm run build</code> lalu buka ulang halaman ini.</li></ul>"
                "</body></html>"
            ).encode("utf-8")
            self.send_bytes(503, msg, "text/html; charset=utf-8")
            return
        public_real = os.path.realpath(static_dir)
        target_real = os.path.realpath(os.path.join(public_real, rel))
        if not (target_real == public_real or target_real.startswith(public_real + os.sep)):
            self.send_error_json(403, "Akses ditolak.")
            return
        if not os.path.isfile(target_real):
            # SPA fallback hanya untuk path tanpa ekstensi file
            if "." not in os.path.basename(rel):
                target_real = os.path.join(public_real, "index.html")
            else:
                self.send_error_json(404, "File tidak ditemukan.")
                return
        ctype, _ = mimetypes.guess_type(target_real)
        if target_real.endswith((".js", ".mjs")):
            ctype = "application/javascript; charset=utf-8"
        elif target_real.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif target_real.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        elif not ctype:
            ctype = "application/octet-stream"
        with open(target_real, "rb") as f:
            self.send_bytes(200, f.read(), ctype)

    def _handle_api(self, method: str, path: str, qs: Dict[str, List[str]]) -> None:
        conn = get_conn()
        try:
            # ---------- PUBLIC ENDPOINTS ----------
            if path == "/api/v1/health":
                if method != "GET":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                self.send_json(200, {
                    "ok": True,
                    "status": "healthy",
                    "database": "sqlite",
                    "users_count": user_count,
                    "server_time": utc_now_iso(),
                })
                return

            if path == "/api/v1/auth/register":
                if method != "POST":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                body = self.read_json_body()
                username = validate_username(body.get("username"))
                password = validate_password(body.get("password"))
                salt_hex, pw_hash = hash_password(password)
                now = utc_now_iso()
                with DB_WRITE_LOCK:
                    try:
                        cur = conn.execute(
                            """
                            INSERT INTO users (username, password_salt, password_hash, created_at, updated_at)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (username, salt_hex, pw_hash, now, now),
                        )
                        user_id = cur.lastrowid
                        token, expires_at = create_session(conn, int(user_id))
                        conn.commit()
                    except sqlite3.IntegrityError:
                        self.send_error_json(409, "Username sudah digunakan. Pilih username lain.")
                        return
                user_row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
                self.send_json(201, {
                    "ok": True,
                    "token": token,
                    "expires_at": expires_at,
                    "user": serialize_user(user_row),
                })
                return

            if path == "/api/v1/auth/login":
                if method != "POST":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                body = self.read_json_body()
                username_raw = body.get("username", "")
                password_raw = body.get("password", "")
                if not isinstance(username_raw, str) or not isinstance(password_raw, str):
                    self.send_error_json(400, "Username dan password wajib diisi.")
                    return
                username = username_raw.strip().lower()
                retry_after = check_login_rate_limit(self.client_ip(), username)
                if retry_after is not None:
                    self.send_error_json(
                        429,
                        f"Terlalu banyak percobaan login gagal. Coba lagi dalam {retry_after} detik.",
                    )
                    return
                user_row = conn.execute(
                    "SELECT * FROM users WHERE username = ?", (username,)
                ).fetchone()
                if user_row is None or not verify_password(
                    password_raw, user_row["password_salt"], user_row["password_hash"]
                ):
                    record_login_failure(self.client_ip(), username)
                    self.send_error_json(401, "Username atau password salah.")
                    return
                clear_login_failures(self.client_ip(), username)
                with DB_WRITE_LOCK:
                    token, expires_at = create_session(conn, int(user_row["id"]))
                    conn.commit()
                self.send_json(200, {
                    "ok": True,
                    "token": token,
                    "expires_at": expires_at,
                    "user": serialize_user(user_row),
                })
                return

            # ---------- AUTHENTICATED ENDPOINTS ----------
            user_row = self.require_auth(conn)
            if user_row is None:
                return
            user_id = int(user_row["id"])

            if path == "/api/v1/auth/logout":
                if method != "POST":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                raw_token = self.get_bearer_token()
                if raw_token:
                    with DB_WRITE_LOCK:
                        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(raw_token),))
                        conn.commit()
                self.send_json(200, {"ok": True, "message": "Berhasil logout."})
                return

            if path == "/api/v1/auth/me":
                if method != "GET":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                self.send_json(200, {"ok": True, "user": serialize_user(user_row)})
                return

            if path == "/api/v1/account/password":
                if method != "PUT":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                body = self.read_json_body()
                old_pw = body.get("old_password", "")
                new_pw = validate_password(body.get("new_password"), "Password baru")
                if not isinstance(old_pw, str) or not verify_password(
                    old_pw, user_row["password_salt"], user_row["password_hash"]
                ):
                    self.send_error_json(400, "Password lama tidak sesuai.")
                    return
                if old_pw == new_pw:
                    self.send_error_json(400, "Password baru harus berbeda dari password lama.")
                    return
                salt_hex, pw_hash = hash_password(new_pw)
                cur_token_hash = hash_token(self.get_bearer_token() or "")
                with DB_WRITE_LOCK:
                    conn.execute(
                        "UPDATE users SET password_salt = ?, password_hash = ?, updated_at = ? WHERE id = ?",
                        (salt_hex, pw_hash, utc_now_iso(), user_id),
                    )
                    conn.execute(
                        "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                        (user_id, cur_token_hash),
                    )
                    conn.commit()
                self.send_json(200, {"ok": True, "message": "Password berhasil diperbarui."})
                return

            if path == "/api/v1/account/settings":
                if method != "PUT":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                body = self.read_json_body()
                target_c = int(user_row["target_tabungan_cents"])
                batas_c = int(user_row["batas_pengeluaran_cents"])
                if "target_tabungan" in body:
                    target_c = parse_nominal_id(body["target_tabungan"], allow_zero=True)
                if "batas_pengeluaran" in body:
                    batas_c = parse_nominal_id(body["batas_pengeluaran"], allow_zero=True)
                with DB_WRITE_LOCK:
                    conn.execute(
                        """
                        UPDATE users SET target_tabungan_cents = ?, batas_pengeluaran_cents = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (target_c, batas_c, utc_now_iso(), user_id),
                    )
                    conn.commit()
                updated = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
                self.send_json(200, {
                    "ok": True,
                    "message": "Pengaturan berhasil disimpan.",
                    "user": serialize_user(updated),
                })
                return

            if path == "/api/v1/account/reset":
                if method != "POST":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                body = self.read_json_body()
                if str(body.get("confirm", "")).strip() != "RESET":
                    self.send_error_json(400, "Ketik 'RESET' untuk mengonfirmasi reset data.")
                    return
                with DB_WRITE_LOCK:
                    conn.execute("DELETE FROM transactions WHERE user_id = ?", (user_id,))
                    conn.execute(
                        """
                        UPDATE users SET target_tabungan_cents = 0, batas_pengeluaran_cents = 0, updated_at = ?
                        WHERE id = ?
                        """,
                        (utc_now_iso(), user_id),
                    )
                    conn.commit()
                updated = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
                self.send_json(200, {
                    "ok": True,
                    "message": "Seluruh transaksi, target tabungan, dan batas bulanan berhasil direset.",
                    "user": serialize_user(updated),
                })
                return

            if path == "/api/v1/account":
                if method != "DELETE":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                body = self.read_json_body()
                pw = body.get("password", "")
                if str(body.get("confirm", "")).strip() != "HAPUS":
                    self.send_error_json(400, "Ketik 'HAPUS' untuk mengonfirmasi penghapusan akun.")
                    return
                if not isinstance(pw, str) or not verify_password(
                    pw, user_row["password_salt"], user_row["password_hash"]
                ):
                    self.send_error_json(400, "Password konfirmasi tidak sesuai.")
                    return
                with DB_WRITE_LOCK:
                    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
                    conn.commit()
                self.send_json(200, {"ok": True, "message": "Akun dan seluruh data berhasil dihapus permanen."})
                return

            if path == "/api/v1/categories":
                if method != "GET":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                jenis_raw = qs.get("jenis", [""])[0].strip()
                if jenis_raw:
                    jenis = validate_jenis(jenis_raw)
                    rows = conn.execute(
                        """
                        SELECT kategori, MAX(id) AS last_id FROM transactions
                        WHERE user_id = ? AND jenis = ?
                        GROUP BY LOWER(kategori)
                        ORDER BY last_id DESC
                        LIMIT 20
                        """,
                        (user_id, jenis),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT kategori, MAX(id) AS last_id FROM transactions
                        WHERE user_id = ?
                        GROUP BY LOWER(kategori)
                        ORDER BY last_id DESC
                        LIMIT 20
                        """,
                        (user_id,),
                    ).fetchall()
                self.send_json(200, {"ok": True, "categories": [r["kategori"] for r in rows]})
                return

            if path == "/api/v1/transactions":
                if method == "GET":
                    where_sql, params, order_sql, filter_desc = build_filter_query(user_id, qs)
                    rows = conn.execute(
                        f"SELECT * FROM transactions WHERE {where_sql} ORDER BY {order_sql}",
                        params,
                    ).fetchall()
                    summary = compute_summary_from_rows(rows)
                    public_summary = {k: v for k, v in summary.items() if not k.startswith("_")}
                    self.send_json(200, {
                        "ok": True,
                        "transactions": [serialize_tx(r) for r in rows],
                        "summary": public_summary,
                        "filters_applied": filter_desc,
                    })
                    return

                if method == "POST":
                    body = self.read_json_body()
                    tanggal_raw = body.get("tanggal") or today_local().isoformat()
                    tanggal_iso = parse_date_input(tanggal_raw, allow_future_in_current_year=False)
                    jenis = validate_jenis(body.get("jenis"))
                    kategori = validate_kategori(body.get("kategori"))
                    amount_c = parse_nominal_id(body.get("jumlah"), allow_zero=False)
                    catatan = validate_catatan(body.get("catatan", "-"))
                    now = utc_now_iso()
                    with DB_WRITE_LOCK:
                        cur = conn.execute(
                            """
                            INSERT INTO transactions
                                (user_id, tanggal, jenis, kategori, amount_cents, catatan, created_at, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (user_id, tanggal_iso, jenis, kategori, amount_c, catatan, now, now),
                        )
                        tx_id = cur.lastrowid
                        conn.commit()
                    row = conn.execute(
                        "SELECT * FROM transactions WHERE id = ? AND user_id = ?", (tx_id, user_id)
                    ).fetchone()
                    self.send_json(201, {"ok": True, "transaction": serialize_tx(row)})
                    return

                self.send_error_json(405, "Method tidak diizinkan.")
                return

            m_tx = TX_ID_ROUTE_RE.match(path)
            if m_tx:
                tx_id = int(m_tx.group(1))
                existing = conn.execute(
                    "SELECT * FROM transactions WHERE id = ? AND user_id = ?", (tx_id, user_id)
                ).fetchone()
                if existing is None:
                    self.send_error_json(404, f"Transaksi #{tx_id} tidak ditemukan.")
                    return

                if method == "GET":
                    self.send_json(200, {"ok": True, "transaction": serialize_tx(existing)})
                    return

                if method == "PUT":
                    body = self.read_json_body()
                    tanggal_iso = (
                        parse_date_input(body["tanggal"], allow_future_in_current_year=False)
                        if "tanggal" in body else existing["tanggal"]
                    )
                    jenis = validate_jenis(body["jenis"]) if "jenis" in body else existing["jenis"]
                    kategori = validate_kategori(body["kategori"]) if "kategori" in body else existing["kategori"]
                    amount_c = (
                        parse_nominal_id(body["jumlah"], allow_zero=False)
                        if "jumlah" in body else int(existing["amount_cents"])
                    )
                    catatan = validate_catatan(body["catatan"]) if "catatan" in body else existing["catatan"]
                    with DB_WRITE_LOCK:
                        conn.execute(
                            """
                            UPDATE transactions
                            SET tanggal = ?, jenis = ?, kategori = ?, amount_cents = ?, catatan = ?, updated_at = ?
                            WHERE id = ? AND user_id = ?
                            """,
                            (tanggal_iso, jenis, kategori, amount_c, catatan, utc_now_iso(), tx_id, user_id),
                        )
                        conn.commit()
                    updated = conn.execute(
                        "SELECT * FROM transactions WHERE id = ? AND user_id = ?", (tx_id, user_id)
                    ).fetchone()
                    self.send_json(200, {"ok": True, "transaction": serialize_tx(updated)})
                    return

                if method == "DELETE":
                    with DB_WRITE_LOCK:
                        conn.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (tx_id, user_id))
                        conn.commit()
                    self.send_json(200, {"ok": True, "message": f"Transaksi #{tx_id} berhasil dihapus."})
                    return

                self.send_error_json(405, "Method tidak diizinkan.")
                return

            if path == "/api/v1/dashboard":
                if method != "GET":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                stats = compute_statistics(conn, user_row)
                recent_rows = conn.execute(
                    "SELECT * FROM transactions WHERE user_id = ? ORDER BY tanggal DESC, id DESC LIMIT 6",
                    (user_id,),
                ).fetchall()
                self.send_json(200, {
                    "ok": True,
                    "user": serialize_user(user_row),
                    "stats": stats,
                    "recent_transactions": [serialize_tx(r) for r in recent_rows],
                })
                return

            if path == "/api/v1/statistics":
                if method != "GET":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                self.send_json(200, {
                    "ok": True,
                    "user": serialize_user(user_row),
                    "stats": compute_statistics(conn, user_row),
                })
                return

            if path == "/api/v1/export/txt":
                if method != "GET":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                where_sql, params, order_sql, filter_desc = build_filter_query(user_id, qs)
                rows = conn.execute(
                    f"SELECT * FROM transactions WHERE {where_sql} ORDER BY {order_sql}",
                    params,
                ).fetchall()
                timestamped = qs.get("timestamped", ["0"])[0] == "1"
                prefix = "laporan_filter" if filter_desc else f"laporan_{user_row['username']}"
                suffix = f"_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}" if timestamped else ""
                fname = f"{prefix}{suffix}.txt"
                report = generate_txt_report(user_row, rows, filter_desc).encode("utf-8")
                self.send_bytes(200, report, "text/plain; charset=utf-8", fname)
                return

            if path == "/api/v1/export/csv":
                if method != "GET":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                where_sql, params, order_sql, filter_desc = build_filter_query(user_id, qs)
                rows = conn.execute(
                    f"SELECT * FROM transactions WHERE {where_sql} ORDER BY {order_sql}",
                    params,
                ).fetchall()
                timestamped = qs.get("timestamped", ["0"])[0] == "1"
                prefix = "laporan_filter" if filter_desc else f"transaksi_{user_row['username']}"
                suffix = f"_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}" if timestamped else ""
                fname = f"{prefix}{suffix}.csv"
                data = generate_csv_report(rows)
                self.send_bytes(200, data, "text/csv; charset=utf-8", fname)
                return

            if path == "/api/v1/import/csv":
                if method != "POST":
                    self.send_error_json(405, "Method tidak diizinkan.")
                    return
                body = self.read_json_body()
                csv_content = body.get("csv_content", "")
                mode = str(body.get("mode", "preview")).strip()
                if not isinstance(csv_content, str) or not csv_content.strip():
                    self.send_error_json(400, "Isi file CSV tidak boleh kosong.")
                    return
                if mode not in ("preview", "import_all", "import_new"):
                    self.send_error_json(400, "Mode impor harus 'preview', 'import_all', atau 'import_new'.")
                    return
                parsed_items, summary = parse_csv_import(conn, user_id, csv_content)
                if mode == "preview":
                    preview_rows = [
                        {k: v for k, v in item.items() if k != "amount_cents"}
                        for item in parsed_items[:20]
                    ]
                    self.send_json(200, {
                        "ok": True,
                        "mode": "preview",
                        "summary": summary,
                        "preview_rows": preview_rows,
                    })
                    return
                to_insert = (
                    [x for x in parsed_items if not x["is_duplicate"]]
                    if mode == "import_new"
                    else parsed_items
                )
                now = utc_now_iso()
                with DB_WRITE_LOCK:
                    conn.executemany(
                        """
                        INSERT INTO transactions
                            (user_id, tanggal, jenis, kategori, amount_cents, catatan, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            (user_id, x["tanggal"], x["jenis"], x["kategori"], x["amount_cents"], x["catatan"], now, now)
                            for x in to_insert
                        ],
                    )
                    conn.commit()
                self.send_json(201, {
                    "ok": True,
                    "mode": mode,
                    "imported_count": len(to_insert),
                    "summary": summary,
                    "message": f"Berhasil mengimpor {len(to_insert)} transaksi.",
                })
                return

            self.send_error_json(404, f"Endpoint tidak ditemukan: {path}")
        except ValueError as exc:
            self.send_error_json(400, str(exc))
        except Exception as exc:  # pragma: no cover
            sys.stderr.write(f"[ERROR] {method} {path}: {exc}\n")
            self.send_error_json(500, "Terjadi kesalahan internal server.")
        finally:
            conn.close()


def main() -> None:
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), ExpenseAPIHandler)
    print(f"Database SQLite siap di : {DB_PATH}")
    print(f"Server berjalan di      : http://{HOST}:{PORT}")
    print("Tekan Ctrl+C untuk berhenti.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer dihentikan.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
