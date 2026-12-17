-- Skema PostgreSQL / Supabase untuk Personal Expense & Savings Tracker
-- Cocok jika nanti ingin memigrasikan aplikasi dari SQLite lokal ke Supabase Cloud.
-- Jalankan isi file ini di Supabase SQL Editor.

CREATE TABLE IF NOT EXISTS public.user_profiles (
    user_id                 UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    username                TEXT NOT NULL UNIQUE,
    target_tabungan         NUMERIC(16, 2) NOT NULL DEFAULT 0 CHECK (target_tabungan >= 0),
    batas_pengeluaran       NUMERIC(16, 2) NOT NULL DEFAULT 0 CHECK (batas_pengeluaran >= 0),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.transactions (
    id          BIGSERIAL PRIMARY KEY,
    user_id     UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    tanggal     DATE NOT NULL,
    jenis       TEXT NOT NULL CHECK (jenis IN ('Pemasukan', 'Pengeluaran')),
    kategori    TEXT NOT NULL CHECK (char_length(kategori) BETWEEN 1 AND 40),
    jumlah      NUMERIC(16, 2) NOT NULL CHECK (jumlah > 0 AND jumlah <= 100000000000000),
    catatan     TEXT NOT NULL DEFAULT '-' CHECK (char_length(catatan) <= 120),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_pg_tx_user_tanggal ON public.transactions(user_id, tanggal DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_pg_tx_user_jenis ON public.transactions(user_id, jenis);
CREATE INDEX IF NOT EXISTS idx_pg_tx_user_kategori ON public.transactions(user_id, LOWER(kategori));

-- Row Level Security (RLS): setiap user hanya bisa membaca & mengubah datanya sendiri
ALTER TABLE public.user_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transactions ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "profile_select_own" ON public.user_profiles;
DROP POLICY IF EXISTS "profile_insert_own" ON public.user_profiles;
DROP POLICY IF EXISTS "profile_update_own" ON public.user_profiles;
DROP POLICY IF EXISTS "profile_delete_own" ON public.user_profiles;

CREATE POLICY "profile_select_own" ON public.user_profiles FOR SELECT USING (auth.uid() = user_id);
CREATE POLICY "profile_insert_own" ON public.user_profiles FOR INSERT WITH CHECK (auth.uid() = user_id);
CREATE POLICY "profile_update_own" ON public.user_profiles FOR UPDATE USING (auth.uid() = user_id);
CREATE POLICY "profile_delete_own" ON public.user_profiles FOR DELETE USING (auth.uid() = user_id);

DROP POLICY IF EXISTS "tx_select_own" ON public.transactions;
DROP POLICY IF EXISTS "tx_insert_own" ON public.transactions;
DROP POLICY IF EXISTS "tx_update_own" ON public.transactions;
DROP POLICY IF EXISTS "tx_delete_own" ON public.transactions;

CREATE POLICY "tx_select_own" ON public.transactions FOR SELECT USING (auth.uid() = user_id);
CREATE POLICY "tx_insert_own" ON public.transactions FOR INSERT WITH CHECK (auth.uid() = user_id);
CREATE POLICY "tx_update_own" ON public.transactions FOR UPDATE USING (auth.uid() = user_id);
CREATE POLICY "tx_delete_own" ON public.transactions FOR DELETE USING (auth.uid() = user_id);
