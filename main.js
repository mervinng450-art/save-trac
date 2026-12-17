import "./styles.css";

const API_BASE = (import.meta.env.VITE_API_BASE || "").replace(/\/+$/, "");

(() => {
  const TOKEN_KEY = "expense_tracker_token";
  let token = localStorage.getItem(TOKEN_KEY) || "";
  let authMode = "login";
  let currentUser = null;
  let lastCsvContent = "";
  let currentFilterParams = {};

  const $ = (id) => document.getElementById(id);

  function localTodayIso() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function showToast(msg, isErr = false) {
    const t = $("toast");
    t.textContent = msg;
    t.className = isErr ? "toast badge-bad" : "toast";
    t.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => t.classList.add("hidden"), 3000);
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    if (token) headers["Authorization"] = `Bearer ${token}`;
    if (opts.body && typeof opts.body === "object") {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(`${API_BASE}${path}`, Object.assign({}, opts, { headers }));
    if (res.status === 401 && !path.includes("/auth/login") && !path.includes("/auth/register")) {
      clearSession();
      throw new Error("Sesi berakhir, silakan login kembali.");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  async function downloadFile(path, fallbackName) {
    const headers = token ? { Authorization: `Bearer ${token}` } : {};
    const res = await fetch(`${API_BASE}${path}`, { headers });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || "Gagal mengunduh file.");
    }
    const blob = await res.blob();
    const disp = res.headers.get("Content-Disposition") || "";
    const match = disp.match(/filename="([^"]+)"/);
    const filename = match ? match[1] : fallbackName;
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  function setSession(newToken, user) {
    token = newToken;
    currentUser = user;
    localStorage.setItem(TOKEN_KEY, newToken);
    $("auth-view").classList.add("hidden");
    $("app-shell").classList.remove("hidden");
    $("active-user").textContent = `@${user.username}`;
    switchView("dashboard");
  }

  function clearSession() {
    token = "";
    currentUser = null;
    localStorage.removeItem(TOKEN_KEY);
    $("app-shell").classList.add("hidden");
    $("auth-view").classList.remove("hidden");
  }

  function switchView(view) {
    const titles = {
      dashboard: "Dashboard",
      transactions: "Daftar Transaksi",
      statistics: "Statistik & Target",
      io: "Ekspor & Impor Data",
      account: "Pengaturan Akun",
    };
    $("page-title").textContent = titles[view] || "Dashboard";
    document.querySelectorAll(".nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === view);
    });
    document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
    $(`view-${view}`).classList.remove("hidden");

    if (view === "dashboard") loadDashboard();
    if (view === "transactions") loadTransactions();
    if (view === "statistics") loadStatistics();
  }

  // ---------- RENDER HELPERS ----------
  function renderBarChart(container, months) {
    if (!months || months.length === 0) {
      container.innerHTML = `<p class="muted small">Belum ada data transaksi untuk grafik.</p>`;
      return;
    }
    const maxVal = Math.max(1, ...months.flatMap((m) => [m.pemasukan, m.pengeluaran]));
    const w = 640, h = 210, padL = 12, padB = 30, plotH = h - padB - 14;
    const groupW = (w - padL * 2) / months.length;
    const barW = Math.min(22, groupW * 0.34);

    let bars = "";
    months.forEach((m, i) => {
      const gx = padL + i * groupW + groupW / 2;
      const inH = Math.round((m.pemasukan / maxVal) * plotH);
      const outH = Math.round((m.pengeluaran / maxVal) * plotH);
      bars += `<rect x="${(gx - barW - 2).toFixed(1)}" y="${(14 + plotH - inH).toFixed(1)}" width="${barW.toFixed(1)}" height="${inH}" rx="3" fill="#059669"><title>${esc(m.label)} Masuk: ${esc(m.pemasukan_formatted)}</title></rect>`;
      bars += `<rect x="${(gx + 2).toFixed(1)}" y="${(14 + plotH - outH).toFixed(1)}" width="${barW.toFixed(1)}" height="${outH}" rx="3" fill="#dc2626"><title>${esc(m.label)} Keluar: ${esc(m.pengeluaran_formatted)}</title></rect>`;
      bars += `<text x="${gx.toFixed(1)}" y="${h - 8}" text-anchor="middle" font-size="11" fill="#6b7280">${esc(m.label.split(" ")[0])}</text>`;
    });
    container.innerHTML = `<svg viewBox="0 0 ${w} ${h}" aria-label="Grafik tren bulanan">${bars}</svg>`;
  }

  function renderTopCategories(container, items) {
    if (!items || items.length === 0) {
      container.innerHTML = `<p class="muted small">Belum ada pengeluaran tercatat.</p>`;
      return;
    }
    container.innerHTML = items.map((it) => `
      <div class="bar-row">
        <div class="row-between small">
          <span><strong>${esc(it.kategori)}</strong> (${it.count}x)</span>
          <span class="num">${esc(it.total_formatted)} (${it.persen}%)</span>
        </div>
        <progress value="${Math.min(100, it.persen)}" max="100"></progress>
      </div>
    `).join("");
  }

  function txRowHtml(tx, withActions) {
    const cls = tx.jenis === "Pemasukan" ? "text-success" : "text-danger";
    const sign = tx.jenis === "Pemasukan" ? "+" : "-";
    const actions = withActions
      ? `<td><div class="btn-row">
           <button type="button" class="btn btn-ghost btn-sm" data-edit="${tx.id}">Edit</button>
           <button type="button" class="btn btn-danger btn-sm" data-del="${tx.id}">Hapus</button>
         </div></td>`
      : "";
    return `<tr>
      <td class="num">#${tx.id}</td>
      <td class="num">${esc(tx.tanggal_id)}</td>
      <td><span class="badge ${tx.jenis === "Pemasukan" ? "badge-ok" : "badge-bad"}">${esc(tx.jenis)}</span></td>
      <td>${esc(tx.kategori)}</td>
      <td class="right num ${cls}">${sign}${esc(tx.jumlah_formatted)}</td>
      <td>${esc(tx.catatan)}</td>
      ${actions}
    </tr>`;
  }

  // ---------- LOADERS ----------
  async function loadDashboard() {
    try {
      const data = await api("/api/v1/dashboard");
      const s = data.stats;
      $("kpi-saldo").textContent = s.sisa_saldo_formatted;
      $("kpi-masuk").textContent = s.pemasukan.total_formatted;
      $("kpi-keluar").textContent = s.pengeluaran.total_formatted;
      $("kpi-bulan-label").textContent = `Pengeluaran ${s.bulan_ini.label}`;
      $("kpi-bulan-keluar").textContent = s.bulan_ini.pengeluaran_formatted;

      const bp = s.batas_pengeluaran;
      $("dash-budget-bar").value = bp.batas > 0 ? bp.bar_persen : 0;
      const bBadge = $("dash-budget-badge");
      if (bp.batas <= 0) {
        bBadge.textContent = "Belum Diatur";
        bBadge.className = "badge";
        $("dash-budget-text").textContent = "Atur batas pengeluaran di menu Statistik & Target.";
      } else if (bp.melebihi) {
        bBadge.textContent = `Melebihi (${bp.persen}%)`;
        bBadge.className = "badge badge-bad";
        $("dash-budget-text").textContent = `Terpakai ${bp.terpakai_formatted} dari ${bp.batas_formatted} (lewat ${bp.selisih_formatted}).`;
      } else {
        bBadge.textContent = `Aman (${bp.persen}%)`;
        bBadge.className = "badge badge-ok";
        $("dash-budget-text").textContent = `Terpakai ${bp.terpakai_formatted} dari ${bp.batas_formatted} (sisa ${bp.selisih_formatted}).`;
      }

      const tg = s.target_tabungan;
      $("dash-goal-bar").value = tg.target > 0 ? tg.progress_bar_persen : 0;
      const gBadge = $("dash-goal-badge");
      if (tg.target <= 0) {
        gBadge.textContent = "Belum Diatur";
        gBadge.className = "badge";
        $("dash-goal-text").textContent = "Atur target tabungan di menu Statistik & Target.";
      } else {
        gBadge.textContent = tg.tercapai ? "Tercapai!" : `${tg.progress_persen}%`;
        gBadge.className = tg.tercapai ? "badge badge-ok" : "badge badge-warn";
        $("dash-goal-text").textContent = tg.tercapai
          ? `Target ${tg.target_formatted} sudah tercapai.`
          : `Target ${tg.target_formatted}, kurang ${tg.kekurangan_formatted}.`;
      }

      renderBarChart($("dash-chart"), s.rekap_bulanan.slice(-6));
      renderTopCategories($("dash-top-kat"), s.top_kategori_bulan_ini);

      const recent = data.recent_transactions;
      $("dash-recent-body").innerHTML = recent.length
        ? recent.map((t) => txRowHtml(t, false)).join("")
        : `<tr><td colspan="6" class="muted">Belum ada transaksi.</td></tr>`;
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function buildFilterQs() {
    const p = new URLSearchParams();
    const map = {
      q: $("f-q").value.trim(),
      search_id: $("f-id").value.trim(),
      jenis: $("f-jenis").value,
      bulan: $("f-bulan").value,
      tanggal_mulai: $("f-start").value,
      tanggal_akhir: $("f-end").value,
      min_nominal: $("f-min").value.trim(),
      max_nominal: $("f-max").value.trim(),
      sort: $("f-sort").value,
    };
    Object.entries(map).forEach(([k, v]) => { if (v) p.set(k, v); });
    currentFilterParams = map;
    return p;
  }

  async function loadTransactions() {
    try {
      const qs = buildFilterQs();
      const data = await api(`/api/v1/transactions?${qs.toString()}`);
      const sm = data.summary;
      $("tx-summary-bar").innerHTML = `
        <span>Jumlah: <strong>${sm.count}</strong></span>
        <span>Masuk: <strong class="text-success num">${esc(sm.total_pemasukan_formatted)}</strong></span>
        <span>Keluar: <strong class="text-danger num">${esc(sm.total_pengeluaran_formatted)}</strong></span>
        <span>Selisih: <strong class="num">${esc(sm.sisa_saldo_formatted)}</strong></span>
      `;
      const body = $("tx-table-body");
      body.innerHTML = data.transactions.length
        ? data.transactions.map((t) => txRowHtml(t, true)).join("")
        : `<tr><td colspan="7" class="muted">Tidak ada transaksi sesuai filter.</td></tr>`;
      body.querySelectorAll("[data-edit]").forEach((btn) => {
        btn.addEventListener("click", () => openEditTx(btn.dataset.edit));
      });
      body.querySelectorAll("[data-del]").forEach((btn) => {
        btn.addEventListener("click", () => deleteTx(btn.dataset.del));
      });
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function loadStatistics() {
    try {
      const data = await api("/api/v1/statistics");
      const s = data.stats;
      const u = data.user;
      $("set-target").value = u.target_tabungan > 0 ? String(u.target_tabungan).replace(".", ",") : "0";
      $("set-batas").value = u.batas_pengeluaran > 0 ? String(u.batas_pengeluaran).replace(".", ",") : "0";

      const rasioText = s.rasio_tabungan === null ? "-" : `${s.rasio_tabungan}%`;
      $("stats-kpi-grid").innerHTML = `
        <div class="card kpi"><span class="muted small">Rasio Tabungan</span><strong>${rasioText} (${esc(s.status_keuangan)})</strong></div>
        <div class="card kpi"><span class="muted small">Rata-rata Pemasukan</span><strong class="num">${esc(s.pemasukan.rata_rata_formatted)}</strong></div>
        <div class="card kpi"><span class="muted small">Rata-rata Pengeluaran</span><strong class="num">${esc(s.pengeluaran.rata_rata_formatted)}</strong></div>
        <div class="card kpi"><span class="muted small">Pengeluaran Terbesar</span><strong class="num">${esc(s.pengeluaran.terbesar_formatted)}</strong></div>
      `;

      $("stats-monthly-body").innerHTML = s.rekap_bulanan.length
        ? s.rekap_bulanan.slice().reverse().map((m) => `
            <tr>
              <td>${esc(m.label)}</td>
              <td class="right num text-success">${esc(m.pemasukan_formatted)}</td>
              <td class="right num text-danger">${esc(m.pengeluaran_formatted)}</td>
              <td class="right num">${esc(m.selisih_formatted)}</td>
            </tr>`).join("")
        : `<tr><td colspan="4" class="muted">Belum ada data.</td></tr>`;

      renderTopCategories($("stats-top-all"), s.top_kategori_semua);
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // ---------- MODAL CRUD ----------
  async function loadCategorySuggestions() {
    try {
      const jenis = $("tx-jenis").value;
      const data = await api(`/api/v1/categories?jenis=${encodeURIComponent(jenis)}`);
      const box = $("kat-suggestions");
      box.innerHTML = data.categories.slice(0, 8).map(
        (c) => `<button type="button" class="chip" data-kat="${esc(c)}">${esc(c)}</button>`
      ).join("");
      box.querySelectorAll(".chip").forEach((ch) => {
        ch.addEventListener("click", () => { $("tx-kategori").value = ch.dataset.kat; });
      });
    } catch (_) {}
  }

  function openNewTx() {
    $("tx-modal-title").textContent = "Tambah Transaksi";
    $("tx-form-error").classList.add("hidden");
    $("tx-id").value = "";
    $("tx-tanggal").value = localTodayIso();
    $("tx-jenis").value = "Pengeluaran";
    $("tx-kategori").value = "";
    $("tx-jumlah").value = "";
    $("tx-catatan").value = "";
    $("tx-modal").classList.remove("hidden");
    loadCategorySuggestions();
  }

  async function openEditTx(id) {
    try {
      const data = await api(`/api/v1/transactions/${id}`);
      const tx = data.transaction;
      $("tx-modal-title").textContent = `Edit Transaksi #${tx.id}`;
      $("tx-form-error").classList.add("hidden");
      $("tx-id").value = String(tx.id);
      $("tx-tanggal").value = tx.tanggal;
      $("tx-jenis").value = tx.jenis;
      $("tx-kategori").value = tx.kategori;
      $("tx-jumlah").value = tx.jumlah_formatted.replace("Rp ", "");
      $("tx-catatan").value = tx.catatan === "-" ? "" : tx.catatan;
      $("tx-modal").classList.remove("hidden");
      loadCategorySuggestions();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function deleteTx(id) {
    if (!confirm(`Hapus transaksi #${id} secara permanen?`)) return;
    try {
      await api(`/api/v1/transactions/${id}`, { method: "DELETE" });
      showToast(`Transaksi #${id} dihapus.`);
      loadTransactions();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // ---------- EVENTS ----------
  $("tab-login").addEventListener("click", () => {
    authMode = "login";
    $("tab-login").classList.add("active");
    $("tab-register").classList.remove("active");
    $("auth-submit").textContent = "Masuk";
    $("auth-error").classList.add("hidden");
  });
  $("tab-register").addEventListener("click", () => {
    authMode = "register";
    $("tab-register").classList.add("active");
    $("tab-login").classList.remove("active");
    $("auth-submit").textContent = "Daftar Akun";
    $("auth-error").classList.add("hidden");
  });

  $("auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("auth-error").classList.add("hidden");
    try {
      const endpoint = authMode === "login" ? "/api/v1/auth/login" : "/api/v1/auth/register";
      const data = await api(endpoint, {
        method: "POST",
        body: {
          username: $("auth-username").value.trim(),
          password: $("auth-password").value,
        },
      });
      setSession(data.token, data.user);
      showToast(authMode === "login" ? "Berhasil masuk." : "Akun berhasil dibuat!");
    } catch (err) {
      $("auth-error").textContent = err.message;
      $("auth-error").classList.remove("hidden");
    }
  });

  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.addEventListener("click", () => switchView(b.dataset.view));
  });
  $("btn-see-all").addEventListener("click", () => switchView("transactions"));
  $("btn-add-tx").addEventListener("click", openNewTx);
  $("btn-close-modal").addEventListener("click", () => $("tx-modal").classList.add("hidden"));
  $("btn-cancel-modal").addEventListener("click", () => $("tx-modal").classList.add("hidden"));
  $("tx-jenis").addEventListener("change", loadCategorySuggestions);

  $("btn-logout").addEventListener("click", async () => {
    try { await api("/api/v1/auth/logout", { method: "POST" }); } catch (_) {}
    clearSession();
  });

  $("tx-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("tx-form-error").classList.add("hidden");
    const id = $("tx-id").value;
    const payload = {
      tanggal: $("tx-tanggal").value,
      jenis: $("tx-jenis").value,
      kategori: $("tx-kategori").value.trim(),
      jumlah: $("tx-jumlah").value.trim(),
      catatan: $("tx-catatan").value.trim() || "-",
    };
    try {
      if (id) {
        await api(`/api/v1/transactions/${id}`, { method: "PUT", body: payload });
        showToast("Transaksi berhasil diperbarui.");
      } else {
        await api("/api/v1/transactions", { method: "POST", body: payload });
        showToast("Transaksi berhasil ditambahkan.");
      }
      $("tx-modal").classList.add("hidden");
      const active = document.querySelector(".nav-btn.active").dataset.view;
      switchView(active);
    } catch (err) {
      $("tx-form-error").textContent = err.message;
      $("tx-form-error").classList.remove("hidden");
    }
  });

  $("btn-apply-filter").addEventListener("click", loadTransactions);
  $("btn-reset-filter").addEventListener("click", () => {
    ["f-q", "f-id", "f-jenis", "f-bulan", "f-start", "f-end", "f-min", "f-max"].forEach((id) => $(id).value = "");
    $("f-sort").value = "tanggal_desc";
    loadTransactions();
  });
  $("btn-export-filter-txt").addEventListener("click", () => {
    const qs = buildFilterQs();
    downloadFile(`/api/v1/export/txt?${qs.toString()}`, "laporan_filter.txt").catch((e) => showToast(e.message, true));
  });
  $("btn-export-filter-csv").addEventListener("click", () => {
    const qs = buildFilterQs();
    downloadFile(`/api/v1/export/csv?${qs.toString()}`, "laporan_filter.csv").catch((e) => showToast(e.message, true));
  });

  $("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const data = await api("/api/v1/account/settings", {
        method: "PUT",
        body: {
          target_tabungan: $("set-target").value.trim() || "0",
          batas_pengeluaran: $("set-batas").value.trim() || "0",
        },
      });
      currentUser = data.user;
      showToast("Pengaturan berhasil disimpan.");
      loadStatistics();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-export-all-txt").addEventListener("click", () => {
    const ts = $("export-timestamped").checked ? "1" : "0";
    downloadFile(`/api/v1/export/txt?timestamped=${ts}`, "laporan.txt").catch((e) => showToast(e.message, true));
  });
  $("btn-export-all-csv").addEventListener("click", () => {
    const ts = $("export-timestamped").checked ? "1" : "0";
    downloadFile(`/api/v1/export/csv?timestamped=${ts}`, "transaksi.csv").catch((e) => showToast(e.message, true));
  });

  $("btn-preview-csv").addEventListener("click", async () => {
    const file = $("csv-file-input").files[0];
    if (!file) return showToast("Pilih file CSV dulu.", true);
    try {
      lastCsvContent = await file.text();
      const data = await api("/api/v1/import/csv", {
        method: "POST",
        body: { csv_content: lastCsvContent, mode: "preview" },
      });
      const sm = data.summary;
      $("csv-preview-summary").textContent =
        `Total baris: ${sm.total_rows} | Valid: ${sm.valid_count} | Baru: ${sm.new_count} | Duplikat: ${sm.duplicate_count} | Dilewati: ${sm.skipped_count} | Masuk: ${sm.total_pemasukan_formatted} | Keluar: ${sm.total_pengeluaran_formatted}`;
      $("csv-preview-errors").textContent = sm.errors.length
        ? sm.errors.slice(0, 5).map((er) => `Baris ${er.line}: ${er.reason}`).join(" • ")
        : "";
      $("csv-preview-box").classList.remove("hidden");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  async function runImport(mode) {
    if (!lastCsvContent) return;
    try {
      const data = await api("/api/v1/import/csv", {
        method: "POST",
        body: { csv_content: lastCsvContent, mode },
      });
      showToast(data.message);
      $("csv-preview-box").classList.add("hidden");
      $("csv-file-input").value = "";
      lastCsvContent = "";
    } catch (err) {
      showToast(err.message, true);
    }
  }
  $("btn-import-new").addEventListener("click", () => runImport("import_new"));
  $("btn-import-all").addEventListener("click", () => runImport("import_all"));

  $("pw-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/v1/account/password", {
        method: "PUT",
        body: { old_password: $("pw-old").value, new_password: $("pw-new").value },
      });
      $("pw-old").value = "";
      $("pw-new").value = "";
      showToast("Password berhasil diperbarui.");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("reset-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/v1/account/reset", {
        method: "POST",
        body: { confirm: $("reset-confirm").value.trim() },
      });
      $("reset-confirm").value = "";
      showToast("Semua transaksi & target berhasil direset.");
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("delete-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/v1/account", {
        method: "DELETE",
        body: { password: $("del-pw").value, confirm: $("del-confirm").value.trim() },
      });
      showToast("Akun berhasil dihapus permanen.");
      clearSession();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Boot
  if (token) {
    api("/api/v1/auth/me")
      .then((d) => setSession(token, d.user))
      .catch(() => clearSession());
  }
})();
