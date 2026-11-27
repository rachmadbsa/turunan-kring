const $ = (id) => document.getElementById(id);
const fmtRp = (n) => "Rp " + Number(n || 0).toLocaleString("id-ID");
const todayISO = () => new Date().toLocaleDateString("en-CA");

const state = {
  user: null,
  transactions: [],
  residents: [],
  users: [],
  settings: { jimpitan_nominal: 1000, org_name: "Turunan 08 Klunting" },
  camStream: null,
  scanTimer: null,
  lastScan: { code: "", at: 0 },
  scanningBusy: false,
  jsQrLoaded: false,
};

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && url !== "/api/auth/login") showLogin();
    throw Object.assign(new Error(data.error || data.message || "Gagal"), { status: res.status, data });
  }
  return data;
}

function esc(str) {
  return String(str ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function beep(ok = true) {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = ok ? 880 : 280;
    gain.gain.value = 0.12;
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + (ok ? 0.14 : 0.28));
  } catch {}
}

function showLogin() {
  stopCamera();
  state.user = null;
  document.body.classList.remove("role-admin", "role-user");
  $("appShell").classList.add("hidden");
  $("loginView").classList.remove("hidden");
  $("loginErr").classList.add("hidden");
}

function applyRoleUI(user) {
  state.user = user;
  const isAdmin = user.role === "admin";
  document.body.classList.toggle("role-admin", isAdmin);
  document.body.classList.toggle("role-user", !isAdmin);
  document.querySelectorAll(".admin-only").forEach((el) => el.classList.toggle("hidden", !isAdmin));
  $("userBadge").textContent = `${user.full_name} (${isAdmin ? "Admin" : "User"})`;
  $("loginView").classList.add("hidden");
  $("appShell").classList.remove("hidden");
  switchTab(isAdmin ? "kas" : "jimpitan");
}

async function handleLogin(e) {
  e.preventDefault();
  $("loginErr").classList.add("hidden");
  try {
    const res = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username: $("loginUser").value, password: $("loginPass").value }),
    });
    $("loginPass").value = "";
    await enterApp(res.user);
    if (res.default_password) {
      alert("Akun ini masih memakai password default. Segera ganti password di menu User & Role.");
      if (res.user.role === "admin") switchTab("users");
    }
  } catch (err) {
    $("loginErr").textContent = err.message;
    $("loginErr").classList.remove("hidden");
  }
}

async function handleLogout() {
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  showLogin();
}

function switchTab(name) {
  if (state.user && state.user.role !== "admin" && name !== "jimpitan") name = "jimpitan";
  document.querySelectorAll(".tab-btn, .bnav-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
  if (name !== "jimpitan") stopCamera();
}

document.querySelectorAll(".tab-btn, .bnav-btn").forEach((b) =>
  b.addEventListener("click", () => switchTab(b.dataset.tab))
);

function getFilterQuery() {
  const p = new URLSearchParams();
  if ($("fFrom").value) p.set("from", $("fFrom").value);
  if ($("fTo").value) p.set("to", $("fTo").value);
  if ($("fType").value) p.set("type", $("fType").value);
  if ($("fSource").value) p.set("source", $("fSource").value);
  if ($("fQuery").value.trim()) p.set("q", $("fQuery").value.trim());
  return p.toString();
}

function setAppTitle(name) {
  const org = name || "Turunan 08 Klunting";
  document.title = `Turunan Kring — ${org}`;
  $("orgTitle").textContent = org;
  $("loginOrgTitle").textContent = `${org} • Masuk untuk mengakses kas & scan jimpitan`;
}

async function loadSummary() {
  if (!state.user || state.user.role !== "admin") return;
  const q = getFilterQuery();
  const data = await api("/api/summary" + (q ? `?${q}` : ""));
  state.transactions = data.transactions;
  state.settings = data.settings;

  setAppTitle(data.settings.org_name);
  $("setOrgName").value = data.settings.org_name;
  $("setNominal").value = data.settings.jimpitan_nominal;
  $("jNominalDisplay").textContent = fmtRp(data.settings.jimpitan_nominal);

  $("sumBalance").textContent = fmtRp(data.overall.balance);
  $("sumIn").textContent = fmtRp(data.overall.total_in);
  $("sumOut").textContent = fmtRp(data.overall.total_out);
  $("sumJimpitan").textContent = fmtRp(data.overall.jimpitan_total);

  const f = data.filtered;
  $("filteredInfo").textContent = `${data.transactions.length} transaksi | Masuk: ${fmtRp(f.total_in)} | Keluar: ${fmtRp(f.total_out)}`;

  $("txBody").innerHTML = data.transactions.length
    ? data.transactions
        .map((t) => {
          const isJim = t.source === "jimpitan";
          const proofHtml = t.proof_file
            ? `<button class="btn btn-outline btn-sm" data-file="${esc(t.proof_file)}" onclick="viewProof(this.dataset.file)">Lihat</button>`
            : "-";
          const sourceBadge = isJim
            ? `<button class="badge badge-link" onclick="switchTab('jimpitan')">Jimpitan</button>`
            : `<span class="badge" style="background:#e2e8f0;color:#334155;">Manual</span>`;
          return `<tr>
            <td class="nowrap">${esc(t.tx_date)}</td>
            <td><span class="badge ${t.type === "in" ? "badge-in" : "badge-out"}">${t.type === "in" ? "Masuk" : "Keluar"}</span></td>
            <td>${sourceBadge}</td>
            <td>${esc(t.category)}</td>
            <td>${esc(t.note) || "-"}</td>
            <td class="no-print">${proofHtml}</td>
            <td class="num ${t.type === "in" ? "text-in" : "text-out"}">${t.type === "in" ? "+" : "-"}${fmtRp(t.amount)}</td>
            <td class="no-print nowrap">
              <button class="btn btn-outline btn-sm" onclick="openTxModal(${t.id})">Edit</button>
              <button class="btn btn-danger btn-sm" onclick="deleteTx(${t.id})">Hapus</button>
            </td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="8" style="text-align:center;color:var(--muted);">Belum ada data transaksi.</td></tr>`;
}

function resetFilters() {
  ["fFrom", "fTo", "fType", "fSource", "fQuery"].forEach((id) => ($(id).value = ""));
  loadSummary();
}
["fFrom", "fTo", "fType", "fSource"].forEach((id) => $(id).addEventListener("change", loadSummary));
$("fQuery").addEventListener("input", loadSummary);

function exportCsv() {
  const q = getFilterQuery();
  window.location.href = "/api/export/csv" + (q ? `?${q}` : "");
}

function printReport() {
  document.body.classList.remove("printing-qr");
  window.print();
}

function openTxModal(id = null) {
  const tx = id ? state.transactions.find((t) => t.id === id) : null;
  $("txId").value = tx ? tx.id : "";
  $("txModalTitle").textContent = tx ? "Edit Transaksi" : "Catat Transaksi";
  $("txDate").value = tx ? tx.tx_date : todayISO();
  $("txType").value = tx ? tx.type : "in";
  $("txCategory").value = tx ? tx.category : "";
  const isJim = !!(tx && tx.source === "jimpitan");
  $("txType").disabled = isJim;
  $("txCategory").readOnly = isJim;
  $("txAmount").value = tx ? tx.amount : "";
  $("txNote").value = tx ? tx.note : "";
  $("txProofInput").value = "";
  $("txRemoveProof").checked = false;
  $("txRemoveProofWrap").style.display = tx && tx.proof_file ? "block" : "none";
  $("txModal").classList.add("open");
}

function closeTxModal() {
  $("txModal").classList.remove("open");
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

async function saveTransaction(e) {
  e.preventDefault();
  const id = $("txId").value;
  const file = $("txProofInput").files[0];
  const payload = {
    tx_date: $("txDate").value,
    type: $("txType").value,
    category: $("txCategory").value,
    amount: Number($("txAmount").value),
    note: $("txNote").value,
    remove_proof: $("txRemoveProof").checked,
  };
  if (file) {
    payload.proof_name = file.name;
    payload.proof_data = await fileToBase64(file);
  }
  try {
    await api(id ? `/api/transactions/${id}` : "/api/transactions", {
      method: id ? "PUT" : "POST",
      body: JSON.stringify(payload),
    });
    closeTxModal();
    await Promise.all([loadSummary(), loadJimpitan()]);
  } catch (err) {
    alert(err.message);
  }
}

async function deleteTx(id) {
  if (!confirm("Hapus transaksi ini?")) return;
  await api(`/api/transactions/${id}`, { method: "DELETE" });
  await Promise.all([loadSummary(), loadJimpitan()]);
}

function viewProof(filename) {
  const url = `/uploads/${encodeURIComponent(filename)}`;
  $("proofContent").innerHTML = filename.toLowerCase().endsWith(".pdf")
    ? `<iframe src="${url}" style="width:100%;height:65vh;border:none;"></iframe>`
    : `<img src="${url}" class="proof-preview" alt="Bukti Transaksi" />`;
  $("proofModal").classList.add("open");
}

// === JIMPITAN ===
async function loadJimpitan() {
  if (!state.user) return;
  const date = $("jDate").value || todayISO();
  const month = $("jMonth").value || date.slice(0, 7);
  const data = await api(`/api/jimpitan?date=${encodeURIComponent(date)}&month=${encodeURIComponent(month)}`);

  setAppTitle(data.org_name);
  $("jDateLabel").textContent = data.date;
  $("jNominalDisplay").textContent = fmtRp(data.nominal);
  $("jDateTotal").textContent = fmtRp(data.stats.date_total);
  $("jMonthTotal").textContent = fmtRp(data.stats.month_total);
  $("jAllTotal").textContent = fmtRp(data.stats.all_total);

  const paidCount = data.residents.filter((r) => r.tx_id).length;
  $("jProgressText").textContent = `${paidCount} / ${data.residents.length} KK sudah setor`;

  $("jStatusBody").innerHTML = data.residents.length
    ? data.residents
        .map(
          (r) => `<tr>
            <td class="nowrap"><b>${esc(r.house_no)}</b></td>
            <td>${esc(r.head_name)}</td>
            <td><span class="badge ${r.tx_id ? "badge-in" : "badge-warn"}">${r.tx_id ? "Sudah" : "Belum"}</span></td>
            <td class="num">${r.paid_amount ? fmtRp(r.paid_amount) : "-"}</td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="4" style="text-align:center;color:var(--muted);">Belum ada data penduduk aktif.</td></tr>`;

  if (state.user.role === "admin") {
    $("jHistoryBody").innerHTML = data.history.length
      ? data.history
          .map(
            (h) => `<tr>
              <td class="nowrap">${esc(h.tx_date)}</td>
              <td class="nowrap">${esc(h.house_no || "-")}</td>
              <td>${esc(h.head_name || "-")}</td>
              <td><code>${esc(h.resident_code || "-")}</code></td>
              <td class="num text-in">+${fmtRp(h.amount)}</td>
              <td><button class="link-btn" data-q="${esc(h.house_no || h.note)}" onclick="viewJimpitanInMain(this.dataset.q)">Lihat di Kas</button></td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="6" style="text-align:center;color:var(--muted);">Belum ada transaksi jimpitan bulan ini.</td></tr>`;
  }
}

function viewJimpitanInMain(query = "") {
  $("fSource").value = "jimpitan";
  $("fQuery").value = query;
  switchTab("kas");
  loadSummary();
}

async function saveSettings(e) {
  e.preventDefault();
  try {
    await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({
        org_name: $("setOrgName").value,
        jimpitan_nominal: Number($("setNominal").value),
      }),
    });
    await Promise.all([loadSummary(), loadJimpitan()]);
    showScanStatus("Pengaturan berhasil disimpan.", "ok");
  } catch (err) {
    alert(err.message);
  }
}

function showScanStatus(html, kind) {
  const el = $("scanStatus");
  el.className = `scan-status ${kind}`;
  el.style.display = "";
  el.innerHTML = html;
}

async function processQrCode(code, force = false) {
  const clean = (code || "").trim();
  if (!clean || state.scanningBusy) return;
  const now = Date.now();
  if (!force && state.lastScan.code === clean && now - state.lastScan.at < 2500) return;

  state.scanningBusy = true;
  state.lastScan = { code: clean, at: now };
  const tx_date = $("jDate").value || todayISO();

  try {
    const res = await api("/api/jimpitan/scan", {
      method: "POST",
      body: JSON.stringify({ code: clean, tx_date, force }),
    });
    beep(true);
    showScanStatus(
      `Berhasil tercatat: <b>No. ${esc(res.resident.house_no)} (${esc(res.resident.head_name)})</b> sebesar <b>${fmtRp(res.transaction.amount)}</b>.`,
      "ok"
    );
    await Promise.all([loadJimpitan(), loadSummary()]);
  } catch (err) {
    beep(false);
    if (err.status === 409 && err.data && err.data.duplicate) {
      showScanStatus(
        `${esc(err.data.message)}<div style="margin-top:8px;"><button class="btn btn-primary btn-sm" data-code="${esc(clean)}" onclick="processQrCode(this.dataset.code, true)">Ya, Catat Lagi</button> <button class="btn btn-outline btn-sm" onclick="$('scanStatus').style.display='none'">Batal</button></div>`,
        "warn"
      );
    } else {
      showScanStatus(esc(err.message), "err");
    }
  } finally {
    state.scanningBusy = false;
  }
}

function manualCodeSubmit(e) {
  e.preventDefault();
  const code = $("manualQrCode").value.trim();
  if (!code) return;
  processQrCode(code);
  $("manualQrCode").value = "";
}

async function ensureJsQr() {
  if ("BarcodeDetector" in window || window.jsQR) return true;
  if (state.jsQrLoaded) return false;
  state.jsQrLoaded = true;
  return new Promise((resolve) => {
    const s = document.createElement("script");
    s.src = "https://cdn.jsdelivr.net/npm/jsqr@1.4.0/dist/jsQR.min.js";
    s.onload = () => resolve(true);
    s.onerror = () => resolve(false);
    document.head.appendChild(s);
  });
}

async function decodeFromSource(source, width, height, canvas, ctx) {
  if ("BarcodeDetector" in window) {
    try {
      const detector = new BarcodeDetector({ formats: ["qr_code"] });
      const codes = await detector.detect(source);
      if (codes.length) return codes[0].rawValue;
    } catch {}
  }
  if (window.jsQR && width && height) {
    canvas.width = width;
    canvas.height = height;
    ctx.drawImage(source, 0, 0, width, height);
    const img = ctx.getImageData(0, 0, width, height);
    const res = window.jsQR(img.data, width, height);
    if (res) return res.data;
  }
  return null;
}

async function startCamera() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    showScanStatus("Kamera memerlukan HTTPS atau localhost. Anda juga bisa scan lewat upload foto QR.", "err");
    return;
  }
  await ensureJsQr();
  try {
    state.camStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
    const video = $("qrVideo");
    video.srcObject = state.camStream;
    await video.play();
    video.style.display = "block";
    $("camPlaceholder").style.display = "none";
    $("btnStartCam").style.display = "none";
    $("btnStopCam").style.display = "inline-flex";

    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    state.scanTimer = setInterval(async () => {
      if (video.readyState < 2 || state.scanningBusy) return;
      const code = await decodeFromSource(video, video.videoWidth, video.videoHeight, canvas, ctx);
      if (code) processQrCode(code);
    }, 350);
  } catch (err) {
    showScanStatus("Gagal membuka kamera: " + esc(err.message), "err");
  }
}

function stopCamera() {
  if (state.scanTimer) clearInterval(state.scanTimer);
  state.scanTimer = null;
  if (state.camStream) {
    state.camStream.getTracks().forEach((t) => t.stop());
    state.camStream = null;
  }
  $("qrVideo").style.display = "none";
  $("camPlaceholder").style.display = "block";
  $("btnStartCam").style.display = "inline-flex";
  $("btnStopCam").style.display = "none";
}

$("qrFileInput").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  await ensureJsQr();
  const img = new Image();
  img.onload = async () => {
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d");
    const code = await decodeFromSource(img, img.width, img.height, canvas, ctx);
    if (code) processQrCode(code);
    else showScanStatus("QR Code tidak terdeteksi pada gambar tersebut.", "err");
  };
  img.src = URL.createObjectURL(file);
  e.target.value = "";
});

$("jDate").addEventListener("change", loadJimpitan);
$("jMonth").addEventListener("change", loadJimpitan);

// === PENDUDUK & CETAK QR ===
async function loadResidents() {
  if (!state.user || state.user.role !== "admin") return;
  const data = await api("/api/residents");
  state.residents = data.residents;
  $("resBody").innerHTML = data.residents.length
    ? data.residents
        .map(
          (r) => `<tr>
            <td>${SimpleQR.toSVG(r.code, 52)}</td>
            <td class="nowrap"><b>${esc(r.house_no)}</b></td>
            <td>${esc(r.head_name)}</td>
            <td><code>${esc(r.code)}</code></td>
            <td><span class="badge ${r.active ? "badge-in" : "badge-out"}">${r.active ? "Aktif" : "Nonaktif"}</span></td>
            <td class="no-print nowrap">
              <button class="btn btn-outline btn-sm" onclick="printSingleQr(${r.id})">Cetak</button>
              <button class="btn btn-outline btn-sm" onclick="editResident(${r.id})">Edit</button>
              <button class="btn btn-danger btn-sm" onclick="deleteResident(${r.id})">Hapus</button>
            </td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="6" style="text-align:center;color:var(--muted);">Belum ada data penduduk.</td></tr>`;
}

function editResident(id) {
  const r = state.residents.find((x) => x.id === id);
  if (!r) return;
  $("resId").value = r.id;
  $("resHouse").value = r.house_no;
  $("resHead").value = r.head_name;
  $("resCode").value = r.code;
  $("resActive").value = r.active ? "1" : "0";
  $("resActiveWrap").style.display = "flex";
  $("resFormTitle").textContent = "Edit Data Penduduk";
  $("resCancelBtn").style.display = "inline-flex";
}

function resetResidentForm() {
  $("resId").value = "";
  $("resHouse").value = "";
  $("resHead").value = "";
  $("resCode").value = "";
  $("resActive").value = "1";
  $("resActiveWrap").style.display = "none";
  $("resFormTitle").textContent = "Tambah Data Penduduk / KK";
  $("resCancelBtn").style.display = "none";
}

async function saveResident(e) {
  e.preventDefault();
  const id = $("resId").value;
  const payload = {
    house_no: $("resHouse").value,
    head_name: $("resHead").value,
    code: $("resCode").value,
  };
  if (id) payload.active = $("resActive").value === "1";
  try {
    await api(id ? `/api/residents/${id}` : "/api/residents", {
      method: id ? "PUT" : "POST",
      body: JSON.stringify(payload),
    });
    resetResidentForm();
    await Promise.all([loadResidents(), loadJimpitan()]);
  } catch (err) {
    alert(err.message);
  }
}

async function deleteResident(id) {
  if (!confirm("Hapus penduduk ini? Riwayat transaksi tetap aman.")) return;
  await api(`/api/residents/${id}`, { method: "DELETE" });
  await Promise.all([loadResidents(), loadJimpitan()]);
}

function renderQrPrintCards(list) {
  $("qrPrintHeader").textContent = `Kartu QR Jimpitan — ${state.settings.org_name}`;
  $("qrPrintGrid").innerHTML = list
    .map(
      (r) => `<div class="qr-card">
        <div class="qr-org">${esc(state.settings.org_name)}</div>
        <div class="qr-house">No. Rumah: ${esc(r.house_no)}</div>
        <div class="qr-name">${esc(r.head_name)}</div>
        ${SimpleQR.toSVG(r.code, 130)}
        <div class="qr-code">${esc(r.code)}</div>
      </div>`
    )
    .join("");
  document.body.classList.add("printing-qr");
  window.print();
}

function printAllQr() {
  const activeList = state.residents.filter((r) => r.active);
  if (!activeList.length) return alert("Belum ada penduduk aktif untuk dicetak.");
  renderQrPrintCards(activeList);
}

function printSingleQr(id) {
  const r = state.residents.find((x) => x.id === id);
  if (r) renderQrPrintCards([r]);
}

window.addEventListener("afterprint", () => document.body.classList.remove("printing-qr"));

// === MANAJEMEN USER & ROLE (ADMIN) ===
async function loadUsers() {
  if (!state.user || state.user.role !== "admin") return;
  const data = await api("/api/users");
  state.users = data.users;
  $("usrBody").innerHTML = data.users
    .map(
      (u) => `<tr>
        <td><code>${esc(u.username)}</code></td>
        <td>${esc(u.full_name)}</td>
        <td><span class="badge ${u.role === "admin" ? "badge-link" : "badge-warn"}">${u.role === "admin" ? "Admin" : "User Biasa"}</span></td>
        <td><span class="badge ${u.active ? "badge-in" : "badge-out"}">${u.active ? "Aktif" : "Nonaktif"}</span></td>
        <td class="nowrap">
          <button class="btn btn-outline btn-sm" onclick="editUser(${u.id})">Edit</button>
          ${u.id !== state.user.id ? `<button class="btn btn-danger btn-sm" onclick="deleteUser(${u.id})">Hapus</button>` : ""}
        </td>
      </tr>`
    )
    .join("");
}

function editUser(id) {
  const u = state.users.find((x) => x.id === id);
  if (!u) return;
  $("usrId").value = u.id;
  $("usrUsername").value = u.username;
  $("usrUsername").disabled = true;
  $("usrFullName").value = u.full_name;
  $("usrRole").value = u.role;
  $("usrPassword").value = "";
  $("usrPassword").required = false;
  $("usrPassLabel").textContent = "Password Baru (kosongkan jika tetap)";
  $("usrActive").value = u.active ? "1" : "0";
  $("usrActiveWrap").style.display = "flex";
  $("userFormTitle").textContent = "Edit User & Role";
  $("usrCancelBtn").style.display = "inline-flex";
}

function resetUserForm() {
  $("usrId").value = "";
  $("usrUsername").value = "";
  $("usrUsername").disabled = false;
  $("usrFullName").value = "";
  $("usrRole").value = "user";
  $("usrPassword").value = "";
  $("usrPassword").required = true;
  $("usrPassLabel").textContent = "Password";
  $("usrActiveWrap").style.display = "none";
  $("userFormTitle").textContent = "Tambah User & Role";
  $("usrCancelBtn").style.display = "none";
}

async function saveUser(e) {
  e.preventDefault();
  const id = $("usrId").value;
  const payload = {
    username: $("usrUsername").value,
    full_name: $("usrFullName").value,
    role: $("usrRole").value,
    password: $("usrPassword").value,
    active: $("usrActive").value === "1",
  };
  try {
    await api(id ? `/api/users/${id}` : "/api/users", {
      method: id ? "PUT" : "POST",
      body: JSON.stringify(payload),
    });
    resetUserForm();
    await loadUsers();
  } catch (err) {
    alert(err.message);
  }
}

async function deleteUser(id) {
  if (!confirm("Hapus user ini?")) return;
  try {
    await api(`/api/users/${id}`, { method: "DELETE" });
    await loadUsers();
  } catch (err) {
    alert(err.message);
  }
}

async function enterApp(user) {
  applyRoleUI(user);
  $("jDate").value = todayISO();
  $("jMonth").value = todayISO().slice(0, 7);
  if (user.role === "admin") {
    resetUserForm();
    await Promise.all([loadSummary(), loadJimpitan(), loadResidents(), loadUsers()]);
  } else {
    await loadJimpitan();
  }
}

(async function init() {
  try {
    const me = await api("/api/auth/me");
    setAppTitle(me.org_name);
    if (me.user) await enterApp(me.user);
    else showLogin();
  } catch {
    showLogin();
  }
})();
