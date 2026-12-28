/* SafePay product page: live console + account system.
   Scoring: js/engine.js (mirror of backend rule scorer), optionally a
   real SafePay API. Accounts: localStorage demo accounts only. */
(function () {
  "use strict";
  const E = window.SafePayEngine;
  const $ = (id) => document.getElementById(id);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const fmt$ = (n) => "$" + n.toLocaleString("en-US", { maximumFractionDigits: n >= 100 ? 0 : 2 });
  const pct = (n) => (n * 100).toFixed(1) + "%";
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  /* ================= Toasts ================= */
  function toast(message, isError) {
    const el = document.createElement("div");
    el.className = "toast" + (isError ? " is-error" : "");
    el.textContent = message;
    $("toasts").appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  /* ================= Accounts ================= */
  const LS_USERS = "safepay.users.v1";
  const LS_SESSION = "safepay.session.v1";
  const COLORS = ["#047857", "#248a3d", "#7d4fc9", "#c93400", "#0f766e", "#1d1d1f"];
  function hashPw(salt, pw) {
    let h1 = 0x811c9dc5, h2 = 0x01000193;
    const s = salt + "::" + pw;
    for (let i = 0; i < 4000; i++) {
      for (let j = 0; j < s.length; j++) {
        h1 = Math.imul(h1 ^ s.charCodeAt(j), 0x01000193) >>> 0;
        h2 = (Math.imul(h2, 31) + s.charCodeAt(j) + i) >>> 0;
      }
    }
    return h1.toString(16) + h2.toString(16);
  }
  function loadUsers() {
    try { return JSON.parse(localStorage.getItem(LS_USERS)) || {}; } catch (e) { return {}; }
  }
  function saveUsers(users) { localStorage.setItem(LS_USERS, JSON.stringify(users)); }
  function defaultPrefs() {
    return { theme: "light", alerts: true, weekly: false, autostart: true, motion: false };
  }
  function newUser(name, email, password) {
    const salt = Math.random().toString(36).slice(2, 10);
    return {
      name, email, salt, hash: hashPw(salt, password),
      role: "Risk analyst", color: COLORS[0], prefs: defaultPrefs(),
      createdAt: Date.now(),
      stats: { signIns: 0, inspected: 0, injected: 0, exports: 0 },
      activity: [],
    };
  }
  function seedDemoAccount() {
    const users = loadUsers();
    if (!users["demo@safepay.demo"]) {
      const u = newUser("Demo Analyst", "demo@safepay.demo", "Demo1234!");
      u.activity.push({ text: "Demo account created", at: Date.now() });
      users[u.email] = u;
      saveUsers(users);
    }
  }
  let currentUser = null;
  function persistUser() {
    if (!currentUser) return;
    const users = loadUsers();
    users[currentUser.email] = currentUser;
    saveUsers(users);
  }
  function logActivity(text) {
    if (!currentUser) return;
    currentUser.activity.unshift({ text, at: Date.now() });
    currentUser.activity = currentUser.activity.slice(0, 12);
    persistUser();
    renderProfile();
  }
  function setSession(email, remember) {
    const payload = JSON.stringify({ email, at: Date.now() });
    (remember ? localStorage : sessionStorage).setItem(LS_SESSION, payload);
    (remember ? sessionStorage : localStorage).removeItem(LS_SESSION);
  }
  function clearSession() {
    localStorage.removeItem(LS_SESSION);
    sessionStorage.removeItem(LS_SESSION);
  }
  function restoreSession() {
    const raw = localStorage.getItem(LS_SESSION) || sessionStorage.getItem(LS_SESSION);
    if (!raw) return;
    try {
      const { email } = JSON.parse(raw);
      const user = loadUsers()[email];
      if (user) signInAs(user, false);
    } catch (e) { /* ignore corrupt session */ }
  }
  function initials(name) {
    return name.trim().split(/\s+/).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "A";
  }
  function applyPrefs() {
    const prefs = currentUser ? currentUser.prefs : defaultPrefs();
    document.documentElement.dataset.theme = prefs.theme;
    document.documentElement.classList.toggle("reduce-motion", !!prefs.motion);
    $$("[data-theme-choice]").forEach((b) => {
      const active = b.dataset.themeChoice === prefs.theme;
      b.classList.toggle("is-active", active);
      b.setAttribute("aria-pressed", String(active));
    });
    if (currentUser) {
      $("prefAlerts").checked = !!prefs.alerts;
      $("prefWeekly").checked = !!prefs.weekly;
      $("prefAutostart").checked = !!prefs.autostart;
      $("prefMotion").checked = !!prefs.motion;
    }
    drawAllCharts();
  }
  function signInAs(user, announce) {
    currentUser = user;
    user.stats.signIns += 1;
    persistUser();
    $("navSignIn").hidden = true;
    $("accountWrap").hidden = false;
    $("avatarInitials").textContent = initials(user.name);
    $("avatarBtn").style.background = user.color;
    $("menuName").textContent = user.name;
    $("menuEmail").textContent = user.email;
    $("profile").hidden = false;
    applyPrefs();
    renderProfile();
    if (announce) toast("Welcome back, " + user.name.split(" ")[0] + ".");
  }
  function signOut(announce) {
    if (currentUser) logActivitySilent("Signed out");
    currentUser = null;
    clearSession();
    $("navSignIn").hidden = false;
    $("accountWrap").hidden = true;
    $("accountMenu").hidden = true;
    $("profile").hidden = true;
    document.documentElement.dataset.theme = "light";
    document.documentElement.classList.remove("reduce-motion");
    drawAllCharts();
    if (announce) toast("You have been signed out.");
  }
  function logActivitySilent(text) {
    if (!currentUser) return;
    currentUser.activity.unshift({ text, at: Date.now() });
    persistUser();
  }
  function requireSignIn(actionLabel) {
    if (currentUser) return true;
    openAuth("signin");
    toast("Sign in to " + actionLabel + ".", true);
    return false;
  }

  /* Auth modal */
  let resetState = null;
  function showAuthForm(which) {
    $("formSignIn").hidden = which !== "signin";
    $("formSignUp").hidden = which !== "signup";
    $("formForgot").hidden = which !== "forgot";
    $("authTitle").textContent =
      which === "signup" ? "Create your account" :
      which === "forgot" ? "Reset your password" : "Sign in to SafePay";
    $("authSub").textContent =
      which === "signup" ? "A demo account, stored only in this browser." :
      which === "forgot" ? "We will generate a reset code for this demo." :
      "Access your console, profile, and preferences.";
  }
  function openAuth(which) {
    showAuthForm(which || "signin");
    $("authBackdrop").hidden = false;
    const first = $("authBackdrop").querySelector("form:not([hidden]) input");
    if (first) first.focus();
  }
  function closeAuth() { $("authBackdrop").hidden = true; }
  const validEmail = (e) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(e);
  function passwordScore(pw) {
    let score = 0;
    if (pw.length >= 8) score++;
    if (pw.length >= 12) score++;
    if (/\d/.test(pw)) score++;
    if (/[^A-Za-z0-9]/.test(pw)) score++;
    if (/[a-z]/.test(pw) && /[A-Z]/.test(pw)) score++;
    return score; // 0..5
  }
  function wireAuth() {
    $("navSignIn").addEventListener("click", () => openAuth("signin"));
    $("footerSignIn").addEventListener("click", () => {
      if (currentUser) { $("profile").scrollIntoView({ behavior: "smooth" }); }
      else openAuth("signin");
    });
    $("authClose").addEventListener("click", closeAuth);
    $("authBackdrop").addEventListener("click", (e) => { if (e.target === e.currentTarget) closeAuth(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeAuth(); $("accountMenu").hidden = true; } });
    $("linkToSignUp").addEventListener("click", () => showAuthForm("signup"));
    $("linkToSignIn").addEventListener("click", () => showAuthForm("signin"));
    $("linkForgot").addEventListener("click", () => showAuthForm("forgot"));
    $("linkBackSignIn").addEventListener("click", () => showAuthForm("signin"));
    $$(".pw-toggle").forEach((btn) => btn.addEventListener("click", () => {
      const input = $(btn.dataset.pw);
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      btn.textContent = show ? "Hide" : "Show";
      btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
    }));
    $("suPassword").addEventListener("input", (e) => {
      const score = passwordScore(e.target.value);
      const labels = ["Too weak.", "Weak.", "Fair.", "Good.", "Strong.", "Excellent."];
      const colors = ["#d70015", "#d70015", "#b25f00", "#b25f00", "#248a3d", "#248a3d"];
      $("strengthFill").style.width = (score / 5 * 100) + "%";
      $("strengthFill").style.background = colors[score];
      $("strengthLabel").textContent = e.target.value
        ? labels[score] + " Use 8+ characters with a number and a symbol."
        : "Use 8+ characters with a number and a symbol.";
    });
    $("formSignIn").addEventListener("submit", (e) => {
      e.preventDefault();
      const email = $("siEmail").value.trim().toLowerCase();
      const pw = $("siPassword").value;
      const user = loadUsers()[email];
      if (!validEmail(email)) { $("siError").textContent = "Enter a valid email address."; return; }
      if (!user || user.hash !== hashPw(user.salt, pw)) {
        $("siError").textContent = "Email or password is incorrect. Try the demo account below.";
        return;
      }
      $("siError").textContent = "";
      setSession(email, $("siRemember").checked);
      closeAuth();
      signInAs(user, true);
      logActivity("Signed in");
    });
    $("btnDemoAccount").addEventListener("click", () => {
      $("siEmail").value = "demo@safepay.demo";
      $("siPassword").value = "Demo1234!";
      $("formSignIn").requestSubmit ? $("formSignIn").requestSubmit()
        : $("formSignIn").dispatchEvent(new Event("submit", { cancelable: true }));
    });
    $("formSignUp").addEventListener("submit", (e) => {
      e.preventDefault();
      const name = $("suName").value.trim();
      const email = $("suEmail").value.trim().toLowerCase();
      const pw = $("suPassword").value;
      const users = loadUsers();
      if (name.length < 2) { $("suError").textContent = "Enter your full name."; return; }
      if (!validEmail(email)) { $("suError").textContent = "Enter a valid email address."; return; }
      if (users[email]) { $("suError").textContent = "An account with this email already exists. Sign in instead."; return; }
      if (passwordScore(pw) < 3) { $("suError").textContent = "Choose a stronger password: 8+ characters with a number and a symbol."; return; }
      if (!$("suTerms").checked) { $("suError").textContent = "Please confirm you understand this is a demo account."; return; }
      $("suError").textContent = "";
      const user = newUser(name, email, pw);
      user.activity.push({ text: "Account created", at: Date.now() });
      users[email] = user;
      saveUsers(users);
      setSession(email, true);
      closeAuth();
      signInAs(user, false);
      toast("Account created. Welcome to SafePay, " + name.split(" ")[0] + ".");
      $("profile").scrollIntoView({ behavior: "smooth" });
    });
    $("formForgot").addEventListener("submit", (e) => {
      e.preventDefault();
      const email = $("fpEmail").value.trim().toLowerCase();
      const users = loadUsers();
      if (!resetState) {
        if (!users[email]) { $("fpError").textContent = "No demo account found for that email."; return; }
        const code = String(Math.floor(100000 + Math.random() * 900000));
        resetState = { email, code };
        $("fpCodeWrap").hidden = false;
        $("fpSubmit").textContent = "Reset password";
        $("fpError").textContent = "";
        toast("Demo reset code for " + email + ": " + code);
        return;
      }
      if ($("fpCode").value.trim() !== resetState.code) { $("fpError").textContent = "That code does not match. Check the notification and try again."; return; }
      const pw = $("fpNewPassword").value;
      if (passwordScore(pw) < 3) { $("fpError").textContent = "Choose a stronger password: 8+ characters with a number and a symbol."; return; }
      const user = users[resetState.email];
      user.salt = Math.random().toString(36).slice(2, 10);
      user.hash = hashPw(user.salt, pw);
      user.activity.unshift({ text: "Password reset", at: Date.now() });
      saveUsers(users);
      resetState = null;
      $("fpCodeWrap").hidden = true;
      $("fpSubmit").textContent = "Send reset code";
      $("fpError").textContent = "";
      showAuthForm("signin");
      $("siEmail").value = email;
      toast("Password updated. Sign in with your new password.");
    });

    /* Account menu */
    $("avatarBtn").addEventListener("click", (e) => {
      e.stopPropagation();
      const menu = $("accountMenu");
      menu.hidden = !menu.hidden;
      $("avatarBtn").setAttribute("aria-expanded", String(!menu.hidden));
    });
    document.addEventListener("click", (e) => {
      if (!$("accountWrap").contains(e.target)) $("accountMenu").hidden = true;
    });
    const goProfile = () => { $("accountMenu").hidden = true; $("profile").scrollIntoView({ behavior: "smooth" }); };
    $("menuProfile").addEventListener("click", goProfile);
    $("menuSettings").addEventListener("click", goProfile);
    $("menuHelp").addEventListener("click", () => { $("accountMenu").hidden = true; $("help").scrollIntoView({ behavior: "smooth" }); });
    $("menuSignOut").addEventListener("click", () => signOut(true));
    $("btnSignOutProfile").addEventListener("click", () => signOut(true));
  }

  /* Profile */
  function renderProfile() {
    if (!currentUser) return;
    const u = currentUser;
    $("profileName").textContent = u.name;
    $("profileEmailLine").textContent = u.email + " · " + u.role;
    $("profileAvatar").textContent = initials(u.name);
    $("profileAvatar").style.background = u.color;
    if (document.activeElement !== $("pfName")) $("pfName").value = u.name;
    if (document.activeElement !== $("pfEmail")) $("pfEmail").value = u.email;
    $("pfRole").value = u.role;
    $$("#colorSwatches .swatch").forEach((s) => s.classList.toggle("is-active", s.dataset.color === u.color));
    const member = new Date(u.createdAt).toLocaleDateString("en-US", { month: "short", year: "numeric" });
    $("accountStats").innerHTML =
      "<div><dt>Member since</dt><dd>" + member + "</dd></div>" +
      "<div><dt>Sign-ins</dt><dd>" + u.stats.signIns + "</dd></div>" +
      "<div><dt>Inspected</dt><dd>" + u.stats.inspected + "</dd></div>" +
      "<div><dt>Attacks injected</dt><dd>" + u.stats.injected + "</dd></div>" +
      "<div><dt>Exports</dt><dd>" + u.stats.exports + "</dd></div>" +
      "<div><dt>Plan</dt><dd>Demo</dd></div>";
    $("activityList").innerHTML = u.activity.length
      ? u.activity.map((a) => "<li><span>" + esc(a.text) + "</span><time>" +
          new Date(a.at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) +
          "</time></li>").join("")
      : "<li><span>No activity yet</span></li>";
  }
  function wireProfile() {
    const swatches = $("colorSwatches");
    COLORS.forEach((color) => {
      const b = document.createElement("button");
      b.className = "swatch"; b.dataset.color = color; b.style.background = color;
      b.setAttribute("aria-label", "Avatar color " + color);
      b.addEventListener("click", () => {
        if (!currentUser) return;
        currentUser.color = color;
        persistUser();
        $("avatarBtn").style.background = color;
        renderProfile();
      });
      swatches.appendChild(b);
    });
    $("btnSaveProfile").addEventListener("click", () => {
      if (!currentUser) return;
      const name = $("pfName").value.trim();
      const email = $("pfEmail").value.trim().toLowerCase();
      const users = loadUsers();
      if (name.length < 2) { $("profileError").textContent = "Enter your full name."; return; }
      if (!validEmail(email)) { $("profileError").textContent = "Enter a valid email address."; return; }
      if (email !== currentUser.email && users[email]) { $("profileError").textContent = "That email is already used by another demo account."; return; }
      $("profileError").textContent = "";
      if (email !== currentUser.email) {
        delete users[currentUser.email];
        currentUser.email = email;
        setSession(email, true);
      }
      currentUser.name = name;
      currentUser.role = $("pfRole").value;
      users[currentUser.email] = currentUser;
      saveUsers(users);
      $("avatarInitials").textContent = initials(name);
      $("menuName").textContent = name;
      $("menuEmail").textContent = email;
      logActivity("Profile updated");
      toast("Profile saved.");
    });
    $$("[data-theme-choice]").forEach((b) => b.addEventListener("click", () => {
      if (!currentUser) return;
      currentUser.prefs.theme = b.dataset.themeChoice;
      persistUser();
      applyPrefs();
    }));
    const pref = (id, key) => $(id).addEventListener("change", (e) => {
      if (!currentUser) return;
      currentUser.prefs[key] = e.target.checked;
      persistUser();
      applyPrefs();
      toast("Preference saved.");
    });
    pref("prefAlerts", "alerts");
    pref("prefWeekly", "weekly");
    pref("prefAutostart", "autostart");
    pref("prefMotion", "motion");
    $("btnChangePw").addEventListener("click", () => {
      if (!currentUser) return;
      if (currentUser.hash !== hashPw(currentUser.salt, $("pfCurrentPw").value)) {
        $("pwError").textContent = "Current password is incorrect."; return;
      }
      if (passwordScore($("pfNewPw").value) < 3) {
        $("pwError").textContent = "Choose a stronger password: 8+ characters with a number and a symbol."; return;
      }
      currentUser.salt = Math.random().toString(36).slice(2, 10);
      currentUser.hash = hashPw(currentUser.salt, $("pfNewPw").value);
      $("pfCurrentPw").value = ""; $("pfNewPw").value = "";
      $("pwError").textContent = "";
      logActivity("Password changed");
      toast("Password changed.");
    });
    $("btnDeleteAccount").addEventListener("click", () => { $("deleteConfirm").hidden = false; });
    $("btnDeleteCancel").addEventListener("click", () => { $("deleteConfirm").hidden = true; });
    $("btnDeleteConfirm").addEventListener("click", () => {
      if (!currentUser) return;
      const users = loadUsers();
      delete users[currentUser.email];
      saveUsers(users);
      $("deleteConfirm").hidden = true;
      signOut(false);
      toast("Your demo account has been deleted.");
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
  }

  /* ================= Console state ================= */
  const state = {
    rng: null, users: [], records: [], buckets: [], bucketTimer: 0,
    running: true, timer: null, threshold: 0.5, selectedId: null, nextId: 1,
    seriesMode: "both", filter: "all", search: "", sort: "time",
    apiBase: null, apiFailures: 0, latencies: [],
  };
  const controls = () => ({
    rate: Number($("rate").value),
    fraudMix: Number($("fraudMix").value) / 100,
    amountScale: Number($("amountScale").value),
    seed: Number($("seed").value),
  });

  function resetStream(seed) {
    state.rng = E.mulberry32(seed);
    state.users = E.makeUsers(state.rng, 28);
    E.seedHistory(state.rng, state.users, new Date());
    state.records = []; state.buckets = []; state.latencies = [];
    state.selectedId = null; state.nextId = 1;
    for (let i = 0; i < 90; i++) addTransaction(false);
    renderAll();
  }
  function makeTxn(pattern) {
    const { fraudMix, amountScale } = controls();
    const user = state.users[Math.floor(state.rng() * state.users.length)];
    const now = new Date();
    if (pattern) return { user, txn: E.fraudTxn(state.rng, user, now, pattern, amountScale) };
    const isFraud = state.rng() < fraudMix;
    if (!isFraud) return { user, txn: E.legitTxn(state.rng, user, now, amountScale) };
    const patterns = Object.keys(E.PATTERNS);
    return { user, txn: E.fraudTxn(state.rng, user, now, patterns[Math.floor(state.rng() * patterns.length)], amountScale) };
  }
  function recordFrom(txn, user, result) {
    return {
      id: state.nextId++, txn, userId: user.id,
      probability: result.fraud_probability, label: txn.label,
      features: result.features, contributions: result.contributions, base: result.base,
      latency: result.inference_time_ms, source: result.model_source,
    };
  }
  function pushRecord(record, user) {
    state.records.push(record);
    if (state.records.length > 600) state.records.splice(0, state.records.length - 600);
    state.latencies.push(record.latency);
    if (state.latencies.length > 200) state.latencies.shift();
    user.history.push({
      amount: record.txn.amount, merchant_category: record.txn.merchant_category,
      location_country: record.txn.location_country, timestamp: record.txn.timestamp,
    });
    const bucket = Math.floor(Date.now() / 5000);
    let b = state.buckets[state.buckets.length - 1];
    if (!b || b.t !== bucket) { b = { t: bucket, scored: 0, flagged: 0 }; state.buckets.push(b); }
    if (state.buckets.length > 36) state.buckets.shift();
    b.scored++; if (record.probability >= state.threshold) b.flagged++;
  }
  function addTransaction(render, pattern) {
    const { user, txn } = makeTxn(pattern);
    if (state.apiBase) { scoreViaApi(txn, user, render); return; }
    const result = E.scoreTransaction(txn, user.history, state.threshold);
    pushRecord(recordFrom(txn, user, result), user);
    if (render) renderAll();
  }
  function scoreViaApi(txn, user, render) {
    const started = performance.now();
    fetch(state.apiBase + "/api/v1/predictions/", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        user_id: txn.user_id, card_id: txn.card_id, amount: txn.amount, currency: "USD",
        merchant_id: txn.merchant_id, merchant_category: txn.merchant_category,
        transaction_type: "purchase", location_country: txn.location_country,
        location_city: txn.location_city, device_id: txn.device_id,
        ip_address: txn.ip_address, threshold: state.threshold, explain: true,
      }),
    }).then((r) => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then((data) => {
        state.apiFailures = 0;
        const local = E.scoreTransaction(txn, user.history, state.threshold);
        const result = {
          fraud_probability: data.fraud_probability, features: local.features,
          contributions: local.contributions, base: local.base,
          inference_time_ms: Math.max(performance.now() - started, 0.01),
          model_source: "SafePay API",
        };
        pushRecord(recordFrom(txn, user, result), user);
        if (render) renderAll();
      }).catch(() => {
        state.apiFailures++;
        const result = E.scoreTransaction(txn, user.history, state.threshold);
        pushRecord(recordFrom(txn, user, result), user);
        if (render) renderAll();
        if (state.apiFailures >= 3) disconnectApi("API unreachable after 3 attempts. Local engine resumed.");
      });
  }
  function injectPattern(pattern) {
    const counts = { velocity_burst: 10, impossible_travel: 4, amount_anomaly: 3, merchant_mismatch: 5, card_testing: 8 };
    const n = counts[pattern] || 5;
    const user = state.users[Math.floor(state.rng() * state.users.length)];
    let flagged = 0;
    for (let i = 0; i < n; i++) {
      const txn = E.fraudTxn(state.rng, user, new Date(), pattern, controls().amountScale);
      const result = E.scoreTransaction(txn, user.history, state.threshold);
      if (result.fraud_probability >= state.threshold) flagged++;
      pushRecord(recordFrom(txn, user, result), user);
    }
    $("patternBlurb").textContent = E.PATTERNS[pattern].label + ": " + E.PATTERNS[pattern].blurb +
      " Injected " + n + " at " + user.id + "; " + flagged + " flagged at threshold " + state.threshold.toFixed(2) + ".";
    if (currentUser) {
      currentUser.stats.injected++;
      logActivity("Injected " + E.PATTERNS[pattern].label);
      if (currentUser.prefs.alerts && flagged > 0) toast(flagged + " of " + n + " injected fraud transactions flagged.");
    }
    const latest = state.records[state.records.length - 1];
    if (latest) selectRecord(latest.id, false);
    renderAll();
  }

  /* ================= Rendering ================= */
  function metrics() { return E.metricsAt(state.records, state.threshold); }
  function renderKpis() {
    const m = metrics();
    const intercepted = state.records
      .filter((r) => r.label === 1 && r.probability >= state.threshold)
      .reduce((s, r) => s + r.txn.amount, 0);
    $("kpiTotal").textContent = state.records.length.toLocaleString();
    $("kpiRate").textContent = state.running ? controls().rate + " / min streaming" : "stream paused";
    $("kpiFlagged").textContent = (m.tp + m.fp).toLocaleString();
    $("kpiFlaggedRate").textContent = pct(m.flaggedRate) + " of stream";
    $("kpiIntercepted").textContent = fmt$(intercepted);
    $("kpiPR").textContent = pct(m.precision) + " / " + pct(m.recall);
    $("kpiF1").textContent = "F1 " + m.f1.toFixed(3);
    const avg = state.latencies.length
      ? state.latencies.reduce((a, b) => a + b, 0) / state.latencies.length : 0;
    $("kpiLatency").textContent = avg ? avg.toFixed(2) + " ms" : "—";
    $("histThreshold").textContent = state.threshold.toFixed(2);
    $("thresholdVal").textContent = state.threshold.toFixed(2);
    $("miniThreshold").textContent = state.threshold.toFixed(2);
    $("miniPrecision").textContent = pct(m.precision);
    $("miniRecall").textContent = pct(m.recall);
    $("miniF1").textContent = m.f1.toFixed(3);
    $("confusion").innerHTML =
      '<div class="c-good"><div class="c-label">Caught fraud (true positive)</div><div class="c-value">' + m.tp + "</div></div>" +
      '<div class="c-bad"><div class="c-label">False alarms (false positive)</div><div class="c-value">' + m.fp + "</div></div>" +
      '<div class="c-bad"><div class="c-label">Missed fraud (false negative)</div><div class="c-value">' + m.fn + "</div></div>" +
      '<div class="c-good"><div class="c-label">Approved correctly (true negative)</div><div class="c-value">' + m.tn + "</div></div>";
  }
  function riskClass(p) { return p >= state.threshold ? "risk-high" : p >= state.threshold * 0.7 ? "risk-mid" : "risk-low"; }
  function rowHtml(r) {
    const flagged = r.probability >= state.threshold;
    const time = r.txn.timestamp.toLocaleTimeString("en-US", { hour12: false });
    return '<tr data-id="' + r.id + '" tabindex="0" class="' + (r.id === state.selectedId ? "is-selected" : "") + '">' +
      '<td class="mono">' + time + "</td><td>" + esc(r.userId) + "</td>" +
      "<td>" + esc(r.txn.merchant_category.replace(/_/g, " ")) + "</td>" +
      "<td>" + esc(r.txn.location_city) + ", " + esc(r.txn.location_country) + "</td>" +
      '<td class="num">' + fmt$(r.txn.amount) + "</td>" +
      '<td class="num risk ' + riskClass(r.probability) + '">' + r.probability.toFixed(3) + "</td>" +
      '<td><span class="pill ' + (flagged ? "pill-flagged" : "pill-approved") + '">' + (flagged ? "Flagged" : "Approved") + "</span></td></tr>";
  }
  function wireRows(tbody) {
    $$("tr[data-id]", tbody).forEach((tr) => {
      const select = () => selectRecord(Number(tr.dataset.id), true);
      tr.addEventListener("click", select);
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(); } });
    });
  }
  function renderTables() {
    const recent = [...state.records].slice(-12).reverse();
    const rt = $("recentTable").querySelector("tbody");
    rt.innerHTML = recent.map(rowHtml).join("");
    wireRows(rt);
    let rows = [...state.records];
    if (state.filter === "flagged") rows = rows.filter((r) => r.probability >= state.threshold);
    if (state.filter === "approved") rows = rows.filter((r) => r.probability < state.threshold);
    if (state.search) {
      const q = state.search.toLowerCase();
      rows = rows.filter((r) => (r.userId + " " + r.txn.merchant_category + " " + r.txn.location_city + " " + r.txn.location_country).toLowerCase().includes(q));
    }
    if (state.sort === "risk") rows.sort((a, b) => b.probability - a.probability);
    else if (state.sort === "amount") rows.sort((a, b) => b.txn.amount - a.txn.amount);
    else rows.reverse();
    const shown = rows.slice(0, 100);
    const at = $("allTable").querySelector("tbody");
    at.innerHTML = shown.length ? shown.map(rowHtml).join("")
      : '<tr><td colspan="7">No transactions match. Adjust the search or filter.</td></tr>';
    wireRows(at);
    $("txnCount").textContent = "Showing " + shown.length + " of " + rows.length + " matching transactions (" + state.records.length + " scored this session).";
  }
  function selectRecord(id, countStat) {
    const r = state.records.find((x) => x.id === id);
    if (!r) return;
    state.selectedId = id;
    if (countStat && currentUser) {
      currentUser.stats.inspected++;
      persistUser();
      renderProfile();
    }
    const flagged = r.probability >= state.threshold;
    $("inspectorId").textContent = "Transaction #" + r.id + " · " + r.source;
    const maxC = Math.max(...r.contributions.map((c) => Math.abs(c.contribution)), 0.01);
    const waterfall = r.contributions.map((c) =>
      '<div class="wf-row"><span>' + esc(c.label) + '</span>' +
      '<span class="wf-bar' + (c.contribution < 0 ? " neg" : "") + '"><i style="width:' +
      Math.round(Math.abs(c.contribution) / maxC * 100) + '%"></i></span>' +
      '<span class="wf-val">' + (c.contribution >= 0 ? "+" : "") + c.contribution.toFixed(3) + "</span></div>"
    ).join("");
    const featureRows = Object.entries(r.features).map(([k, v]) =>
      "<tr><td>" + esc(k) + "</td><td>" + (typeof v === "number" ? v.toFixed(3).replace(/\.?0+$/, "") : esc(v)) + "</td></tr>"
    ).join("");
    $("inspectorBody").innerHTML =
      '<div class="insp-grid"><div class="insp-summary">' +
      '<div class="insp-amount">' + fmt$(r.txn.amount) + "</div>" +
      '<div class="insp-meta"><strong>' + esc(r.userId) + "</strong> · " + esc(r.txn.merchant_category.replace(/_/g, " ")) +
      "<br>" + esc(r.txn.location_city) + ", " + esc(r.txn.location_country) + " · " +
      r.txn.timestamp.toLocaleString("en-US") +
      "<br>Ground truth: <strong>" + (r.label === 1 ? "Fraud" + (r.txn.pattern ? " (" + esc(E.PATTERNS[r.txn.pattern].label) + ")" : "") : "Legitimate") + "</strong>" +
      "<br>Scoring latency: " + r.latency.toFixed(2) + " ms</div>" +
      '<div class="insp-verdict"><span class="pill ' + (flagged ? "pill-flagged" : "pill-approved") + '">' +
      (flagged ? "Flagged" : "Approved") + '</span><span>Risk score <strong class="risk ' + riskClass(r.probability) + '">' +
      r.probability.toFixed(3) + "</strong> at threshold " + state.threshold.toFixed(2) + "</span></div></div>" +
      '<div class="waterfall"><h4>Why this score</h4>' +
      '<div class="wf-row"><span>Base score</span><span class="wf-bar neg"><i style="width:' +
      Math.round(r.base / maxC * 100) + '%"></i></span><span class="wf-val">+' + r.base.toFixed(3) + "</span></div>" +
      waterfall + "</div></div>" +
      '<div class="features"><h4>Feature vector</h4><table class="feature-table">' + featureRows + "</table></div>";
    renderTables();
  }
  function inspectFlagged() {
    const flagged = [...state.records].reverse().find((r) => r.probability >= state.threshold);
    if (flagged) {
      selectRecord(flagged.id, true);
      $("inspector").scrollIntoView({ behavior: "smooth", block: "center" });
    } else {
      toast("No flagged transactions yet. Inject an attack pattern first.", true);
      $("console").scrollIntoView({ behavior: "smooth" });
    }
  }

  /* Charts (canvas, restrained) */
  function ctx2d(canvas) {
    if (!canvas || !canvas.getContext) return null;
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || canvas.parentElement.clientWidth - 40 || 520;
    const h = Number(canvas.getAttribute("height")) || 180;
    canvas.width = w * dpr; canvas.height = h * dpr;
    canvas.style.height = h + "px";
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }
  function palette() {
    const dark = document.documentElement.dataset.theme === "dark";
    return {
      blue: dark ? "#34d399" : "#047857", red: dark ? "#ff453a" : "#d70015",
      grid: dark ? "#2c2c2e" : "#e8e8ed", axis: dark ? "#86868b" : "#86868b",
      text: dark ? "#f5f5f7" : "#1d1d1f", land: dark ? "#2c2c2e" : "#e8e8ed",
    };
  }
  function axes(ctx, w, h, pad) {
    const c = palette();
    ctx.strokeStyle = c.grid; ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = pad + (h - pad * 2) * i / 4;
      ctx.beginPath(); ctx.moveTo(pad, y); ctx.lineTo(w - 8, y); ctx.stroke();
    }
  }
  function drawSeries() {
    const s = ctx2d($("seriesCanvas")); if (!s) return;
    const { ctx, w, h } = s, c = palette(), pad = 30;
    axes(ctx, w, h, 14);
    const buckets = state.buckets.slice(-24);
    if (buckets.length < 2) return;
    const max = Math.max(...buckets.map((b) => b.scored), 4);
    const x = (i) => pad + (w - pad - 12) * i / (buckets.length - 1);
    const y = (v) => h - 22 - (h - 44) * v / max;
    const line = (key, color, fill) => {
      ctx.beginPath();
      buckets.forEach((b, i) => i ? ctx.lineTo(x(i), y(b[key])) : ctx.moveTo(x(i), y(b[key])));
      ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.stroke();
      if (fill) {
        ctx.lineTo(x(buckets.length - 1), h - 22); ctx.lineTo(x(0), h - 22); ctx.closePath();
        ctx.globalAlpha = 0.08; ctx.fillStyle = color; ctx.fill(); ctx.globalAlpha = 1;
      }
    };
    if (state.seriesMode !== "flagged") line("scored", c.blue, true);
    if (state.seriesMode !== "scored") line("flagged", c.red, false);
    ctx.fillStyle = c.axis; ctx.font = "11px " + getComputedStyle(document.body).fontFamily;
    ctx.fillText(String(max), 4, 20);
    ctx.fillText("per 5s", 4, h - 6);
  }
  function drawHist() {
    const s = ctx2d($("histCanvas")); if (!s) return;
    const { ctx, w, h } = s, c = palette(), pad = 30;
    axes(ctx, w, h, 14);
    const bins = 20, legit = new Array(bins).fill(0), fraud = new Array(bins).fill(0);
    state.records.forEach((r) => {
      const i = Math.min(bins - 1, Math.floor(r.probability * bins));
      (r.label === 1 ? fraud : legit)[i]++;
    });
    const max = Math.max(...legit, ...fraud, 1);
    const bw = (w - pad - 12) / bins;
    for (let i = 0; i < bins; i++) {
      const x = pad + i * bw;
      ctx.fillStyle = c.blue;
      ctx.fillRect(x + 1, h - 22 - (h - 44) * legit[i] / max, bw / 2 - 1, (h - 44) * legit[i] / max);
      ctx.fillStyle = c.red;
      ctx.fillRect(x + bw / 2, h - 22 - (h - 44) * fraud[i] / max, bw / 2 - 1, (h - 44) * fraud[i] / max);
    }
    const tx = pad + (w - pad - 12) * state.threshold;
    ctx.strokeStyle = c.text; ctx.setLineDash([4, 4]); ctx.beginPath();
    ctx.moveTo(tx, 12); ctx.lineTo(tx, h - 22); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = c.axis; ctx.font = "11px sans-serif";
    ctx.fillText("0", pad - 4, h - 6); ctx.fillText("risk score", w / 2 - 24, h - 6); ctx.fillText("1", w - 16, h - 6);
  }
  function drawMap() {
    const s = ctx2d($("mapCanvas")); if (!s) return;
    const { ctx, w, h } = s, c = palette();
    // Stylised dotted landmass backdrop
    ctx.fillStyle = c.land;
    for (let gx = 8; gx < w; gx += 14) {
      for (let gy = 8; gy < h; gy += 14) {
        const nx = gx / w, ny = gy / h;
        const land =
          (nx > 0.06 && nx < 0.34 && ny > 0.14 && ny < 0.55) ||
          (nx > 0.24 && nx < 0.40 && ny > 0.55 && ny < 0.92) ||
          (nx > 0.42 && nx < 0.62 && ny > 0.12 && ny < 0.42) ||
          (nx > 0.43 && nx < 0.60 && ny > 0.42 && ny < 0.80) ||
          (nx > 0.60 && nx < 0.94 && ny > 0.14 && ny < 0.58) ||
          (nx > 0.78 && nx < 0.96 && ny > 0.62 && ny < 0.90);
        if (land) { ctx.beginPath(); ctx.arc(gx, gy, 1.6, 0, Math.PI * 2); ctx.fill(); }
      }
    }
    const flaggedOnly = $("mapFlaggedOnly").checked;
    const recent = state.records.slice(-140);
    recent.forEach((r, i) => {
      const flagged = r.probability >= state.threshold;
      if (flaggedOnly && !flagged) return;
      const place = r.txn.place || E.COUNTRIES.find((x) => x.city === r.txn.location_city) || E.COUNTRIES[0];
      const jitter = ((r.id * 37) % 13 - 6) / 900;
      const x = (place.x + jitter) * w, y = (place.y + jitter) * h;
      ctx.globalAlpha = 0.25 + 0.75 * (i / recent.length);
      ctx.fillStyle = flagged ? c.red : c.blue;
      ctx.beginPath(); ctx.arc(x, y, flagged ? 4 : 2.6, 0, Math.PI * 2); ctx.fill();
      if (flagged) {
        ctx.globalAlpha *= 0.35;
        ctx.beginPath(); ctx.arc(x, y, 9, 0, Math.PI * 2); ctx.fill();
      }
    });
    ctx.globalAlpha = 1;
  }
  function prPoints() {
    const pts = [];
    for (let t = 0.05; t <= 0.951; t += 0.01) {
      const m = E.metricsAt(state.records, t);
      pts.push({ t, precision: m.precision, recall: m.recall, f1: m.f1 });
    }
    return pts;
  }
  function drawPR() {
    const s = ctx2d($("prCanvas")); if (!s) return;
    const { ctx, w, h } = s, c = palette(), pad = 38;
    axes(ctx, w, h, 16);
    const pts = prPoints();
    const x = (v) => pad + (w - pad - 14) * v;
    const y = (v) => h - 28 - (h - 52) * v;
    ctx.beginPath();
    pts.forEach((p, i) => i ? ctx.lineTo(x(p.recall), y(p.precision)) : ctx.moveTo(x(p.recall), y(p.precision)));
    ctx.strokeStyle = c.blue; ctx.lineWidth = 2.5; ctx.stroke();
    const best = pts.reduce((a, b) => (b.f1 > a.f1 ? b : a), pts[0]);
    ctx.fillStyle = c.red;
    ctx.beginPath(); ctx.arc(x(best.recall), y(best.precision), 5, 0, Math.PI * 2); ctx.fill();
    const cur = E.metricsAt(state.records, state.threshold);
    ctx.fillStyle = c.text;
    ctx.beginPath(); ctx.arc(x(cur.recall), y(cur.precision), 5, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = "#fff"; ctx.lineWidth = 2; ctx.stroke();
    ctx.fillStyle = c.axis; ctx.font = "11px sans-serif";
    ctx.fillText("recall", w / 2 - 16, h - 8);
    ctx.save(); ctx.translate(12, h / 2 + 24); ctx.rotate(-Math.PI / 2);
    ctx.fillText("precision", 0, 0); ctx.restore();
  }
  function drawAllCharts() { drawSeries(); drawHist(); drawMap(); drawPR(); }
  function renderAll() { renderKpis(); renderTables(); drawAllCharts(); }

  /* Stream loop */
  function schedule() {
    clearTimeout(state.timer);
    if (!state.running) return;
    const interval = Math.max(250, 60000 / controls().rate);
    state.timer = setTimeout(() => { addTransaction(true); schedule(); }, interval);
  }
  function setRunning(running) {
    state.running = running;
    $("btnPause").textContent = running ? "Pause stream" : "Resume stream";
    $("statusText").textContent = running ? "Streaming" : "Paused";
    $("statusDot").classList.toggle("is-paused", !running);
    renderKpis();
    schedule();
  }

  /* API connect */
  function disconnectApi(message) {
    state.apiBase = null; state.apiFailures = 0;
    $("btnDisconnect").disabled = true;
    $("btnConnect").disabled = false;
    $("engineName").textContent = "Local mirror";
    $("engineSub").textContent = "Rule scorer, identical weights to the backend fallback";
    const status = $("apiStatus");
    status.textContent = message || "Local engine active.";
    status.className = "api-status" + (message ? " is-error" : "");
  }
  function connectApi() {
    if (!requireSignIn("connect a backend")) return;
    const base = $("apiBase").value.trim().replace(/\/$/, "");
    const status = $("apiStatus");
    if (!/^https?:\/\/.+/.test(base)) {
      status.textContent = "Enter a valid API base URL, for example https://safepay-api.onrender.com";
      status.className = "api-status is-error";
      return;
    }
    status.textContent = "Probing " + base + "/api/v1/health/ …";
    status.className = "api-status";
    fetch(base + "/api/v1/health/").then((r) => {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json().catch(() => ({}));
    }).then(() => {
      state.apiBase = base; state.apiFailures = 0;
      $("btnDisconnect").disabled = false;
      $("btnConnect").disabled = true;
      $("engineName").textContent = "SafePay API";
      $("engineSub").textContent = base;
      status.textContent = "Connected. New transactions are scored by POST /api/v1/predictions/.";
      status.className = "api-status is-ok";
      logActivity("Connected API " + base);
      toast("Backend connected.");
    }).catch((err) => {
      status.textContent = "Could not reach that API (" + err.message + "). Local engine remains active.";
      status.className = "api-status is-error";
    });
  }

  /* ================= Wiring ================= */
  function switchView(name) {
    $$(".side-item").forEach((b) => {
      const active = b.dataset.view === name;
      b.classList.toggle("is-active", active);
      b.setAttribute("aria-selected", String(active));
    });
    $$(".view").forEach((v) => {
      const active = v.id === "view-" + name;
      v.classList.toggle("is-active", active);
      v.hidden = !active;
    });
    drawAllCharts();
  }
  function exportCsv() {
    if (!requireSignIn("export transactions")) return;
    const header = "id,time,cardholder,merchant,category,city,country,amount,risk_score,decision,ground_truth\n";
    const lines = state.records.map((r) => [
      r.id, r.txn.timestamp.toISOString(), r.userId, r.txn.merchant_id,
      r.txn.merchant_category, '"' + r.txn.location_city + '"', r.txn.location_country,
      r.txn.amount, r.probability.toFixed(4),
      r.probability >= state.threshold ? "flagged" : "approved",
      r.label === 1 ? "fraud" : "legitimate",
    ].join(",")).join("\n");
    const blob = new Blob([header + lines], { type: "text/csv" });
    const url = URL.createObjectURL ? URL.createObjectURL(blob)
      : "data:text/csv;charset=utf-8," + encodeURIComponent(header + lines);
    const a = document.createElement("a");
    a.href = url; a.download = "safepay-transactions.csv";
    document.body.appendChild(a); a.click(); a.remove();
    if (URL.revokeObjectURL) setTimeout(() => URL.revokeObjectURL(url), 1000);
    if (currentUser) { currentUser.stats.exports++; logActivity("Exported transactions CSV"); }
    toast("Exported " + state.records.length + " transactions.");
  }
  function wireConsole() {
    $$(".side-item").forEach((b) => b.addEventListener("click", () => switchView(b.dataset.view)));
    $("btnAllTxns").addEventListener("click", () => switchView("transactions"));
    $("btnPause").addEventListener("click", () => setRunning(!state.running));
    $("btnStep").addEventListener("click", () => { for (let i = 0; i < 10; i++) addTransaction(false); renderAll(); });
    const reset = () => { resetStream(controls().seed); toast("Stream reset with seed " + controls().seed + "."); };
    $("btnReset").addEventListener("click", reset);
    $("dotReset").addEventListener("click", reset);
    $("dotCollapse").addEventListener("click", () => {
      const body = $("consoleBody");
      const collapsed = body.classList.toggle("is-collapsed");
      $("dotCollapse").setAttribute("aria-expanded", String(!collapsed));
      $("dotCollapse").title = collapsed ? "Expand console" : "Collapse console";
      if (!collapsed) drawAllCharts();
    });
    $("dotExpand").addEventListener("click", () => {
      const expanded = $("consoleFrame").classList.toggle("is-expanded");
      $("dotExpand").setAttribute("aria-pressed", String(expanded));
      setTimeout(drawAllCharts, 380);
    });
    $("rate").addEventListener("input", (e) => { $("rateVal").textContent = e.target.value + "/min"; schedule(); renderKpis(); });
    $("fraudMix").addEventListener("input", (e) => { $("fraudMixVal").textContent = e.target.value + "%"; });
    $("amountScale").addEventListener("input", (e) => { $("amountScaleVal").textContent = Number(e.target.value).toFixed(1) + "×"; });
    $("seed").addEventListener("input", (e) => { $("seedVal").textContent = e.target.value; });
    $("seed").addEventListener("change", () => resetStream(controls().seed));
    const list = $("patternList");
    Object.entries(E.PATTERNS).forEach(([key, p]) => {
      const b = document.createElement("button");
      b.className = "pattern-btn";
      b.innerHTML = "<span>" + esc(p.label) + '</span><span class="pattern-go">Inject</span>';
      b.addEventListener("click", () => injectPattern(key));
      b.addEventListener("mouseenter", () => { $("patternBlurb").textContent = p.blurb; });
      b.addEventListener("focus", () => { $("patternBlurb").textContent = p.blurb; });
      list.appendChild(b);
    });
    $$("[data-series]").forEach((b) => b.addEventListener("click", () => {
      state.seriesMode = b.dataset.series;
      $$("[data-series]").forEach((x) => {
        x.classList.toggle("is-active", x === b);
        x.setAttribute("aria-pressed", String(x === b));
      });
      drawSeries();
    }));
    $("mapFlaggedOnly").addEventListener("change", drawMap);
    $$("[data-filter]").forEach((b) => b.addEventListener("click", () => {
      state.filter = b.dataset.filter;
      $$("[data-filter]").forEach((x) => {
        x.classList.toggle("is-active", x === b);
        x.setAttribute("aria-pressed", String(x === b));
      });
      renderTables();
    }));
    $("txnSearch").addEventListener("input", (e) => { state.search = e.target.value; renderTables(); });
    $("txnSort").addEventListener("change", (e) => { state.sort = e.target.value; renderTables(); });
    $("btnExport").addEventListener("click", exportCsv);
    const setThreshold = (v) => {
      state.threshold = Math.min(0.95, Math.max(0.05, v));
      $("threshold").value = state.threshold;
      renderAll();
      if (state.selectedId) selectRecord(state.selectedId, false);
    };
    $("threshold").addEventListener("input", (e) => setThreshold(Number(e.target.value)));
    $$("[data-preset]").forEach((b) => b.addEventListener("click", () => {
      setThreshold(Number(b.dataset.preset));
      toast("Threshold set to " + state.threshold.toFixed(2) + ".");
    }));
    $("btnBestF1").addEventListener("click", () => {
      const best = prPoints().reduce((a, b) => (b.f1 > a.f1 ? b : a));
      setThreshold(best.t);
      toast("Best F1 threshold: " + best.t.toFixed(2) + " (F1 " + best.f1.toFixed(3) + ").");
    });
    $("btnConnect").addEventListener("click", connectApi);
    $("btnDisconnect").addEventListener("click", () => { disconnectApi(); toast("Disconnected. Local engine active."); });
    $("btnInspectFlagged").addEventListener("click", inspectFlagged);
    $("btnFeatureInspect").addEventListener("click", inspectFlagged);
    $("btnFeatureThreshold").addEventListener("click", () => {
      switchView("threshold");
      $("console").scrollIntoView({ behavior: "smooth" });
    });
    window.addEventListener("resize", drawAllCharts);
  }
  function wirePage() {
    $("navMenu").addEventListener("click", () => {
      const links = $("navLinks");
      const open = links.classList.toggle("is-open");
      $("navMenu").setAttribute("aria-expanded", String(open));
    });
    $$("#navLinks a").forEach((a) => a.addEventListener("click", () => $("navLinks").classList.remove("is-open")));
    $$(".faq-q").forEach((q) => q.addEventListener("click", () => {
      const open = q.getAttribute("aria-expanded") === "true";
      $$(".faq-q").forEach((other) => {
        other.setAttribute("aria-expanded", "false");
        other.parentElement.querySelector(".faq-a").hidden = true;
      });
      if (!open) {
        q.setAttribute("aria-expanded", "true");
        q.parentElement.querySelector(".faq-a").hidden = false;
      }
    }));
    const reveal = $$(".reveal");
    if ("IntersectionObserver" in window) {
      const io = new IntersectionObserver((entries) => {
        entries.forEach((en) => { if (en.isIntersecting) { en.target.classList.add("is-visible"); io.unobserve(en.target); } });
      }, { threshold: 0.12 });
      reveal.forEach((el) => io.observe(el));
    } else {
      reveal.forEach((el) => el.classList.add("is-visible"));
    }
  }

  /* Init */
  seedDemoAccount();
  wireAuth();
  wireProfile();
  wireConsole();
  wirePage();
  resetStream(42);
  restoreSession();
  const autostart = !currentUser || currentUser.prefs.autostart;
  setRunning(autostart);
  // Exposed for headless verification.
  window.__safepay = { state, addTransaction, injectPattern, selectRecord, switchView,
    signOut, get currentUser() { return currentUser; } };
})();
