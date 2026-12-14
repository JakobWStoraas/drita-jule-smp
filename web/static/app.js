(() => {
  "use strict";

  const statusPill = document.getElementById("status-pill");
  const statusText = document.getElementById("status-text");
  const serverAddressEl = document.getElementById("server-address");
  const downloadBtn = document.getElementById("download-btn");
  const downloadFilenameEl = document.getElementById("download-filename");
  const packMetaHintEl = document.getElementById("pack-meta-hint");
  const metaMc = document.getElementById("meta-mc");
  const metaFabric = document.getElementById("meta-fabric");
  const metaMods = document.getElementById("meta-mods");
  const metaVersion = document.getElementById("meta-version");
  const toastEl = document.getElementById("toast");
  const toastMsgEl = document.getElementById("toast-message");

  let currentServerAddress = serverAddressEl ? serverAddressEl.textContent.trim() : "mc.drita.no";
  let toastTimer = null;

  function showToast(message) {
    if (!toastEl || !toastMsgEl) return;
    toastMsgEl.textContent = message;
    toastEl.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.classList.remove("show");
    }, 2600);
  }

  async function copyToClipboard(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
  }

  function setupCopyButtons() {
    document.querySelectorAll("[data-copy-ip]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await copyToClipboard(currentServerAddress);
          showToast(`Kopierte ${currentServerAddress} til utklippstavlen!`);
          btn.classList.add("copied");
          const label = btn.querySelector(".copy-label");
          if (label) {
            const original = label.innerHTML;
            label.textContent = "Kopiert! ✓";
            setTimeout(() => {
              label.innerHTML = original;
              btn.classList.remove("copied");
            }, 2000);
          }
        } catch {
          showToast(`Klarte ikke å kopiere automatisk – kopier ${currentServerAddress} manuelt.`);
        }
      });
    });
  }

  function updateServerAddress(addr) {
    if (!addr) return;
    currentServerAddress = addr;
    if (serverAddressEl) serverAddressEl.textContent = addr;
    document.querySelectorAll("[data-ip-display]").forEach((el) => {
      el.textContent = addr;
    });
  }

  function updateModpackUI(pack) {
    if (!pack) {
      if (packMetaHintEl) packMetaHintEl.textContent = "Ingen .mrpack funnet";
      return;
    }
    if (metaMc && pack.mcVersion) metaMc.textContent = pack.mcVersion;
    if (metaFabric && pack.fabricVersion) metaFabric.textContent = pack.fabricVersion;
    if (metaMods && pack.modCount) metaMods.textContent = String(pack.modCount);
    if (metaVersion && pack.version) metaVersion.textContent = `v${pack.version}`;

    if (downloadFilenameEl && pack.filename) {
      downloadFilenameEl.textContent = pack.sizeFormatted
        ? `${pack.filename} • ${pack.sizeFormatted}`
        : pack.filename;
    }
    if (packMetaHintEl) {
      packMetaHintEl.textContent = `v${pack.version} • ${pack.sizeFormatted || "Klar"}`;
    }
    if (downloadBtn && pack.downloadUrl) {
      downloadBtn.href = pack.downloadUrl;
      downloadBtn.setAttribute("download", pack.filename || "Drita-Jule-SMP.mrpack");
    }
  }

  function updateStatusUI(status) {
    if (!statusPill || !statusText) return;
    statusPill.classList.remove("status-loading", "status-online", "status-offline");

    if (status && status.online) {
      statusPill.classList.add("status-online");
      const online = Number(status.playersOnline ?? 0);
      const max = Number(status.playersMax ?? 12);
      const playerLabel = online === 1 ? "spiller" : "spillere";
      statusText.textContent = `Serveren er ONLINE • ${online} / ${max} ${playerLabel}`;
    } else {
      statusPill.classList.add("status-offline");
      statusText.textContent = "Serveren er OFFLINE akkurat nå";
    }
  }

  async function fetchInfo() {
    try {
      const resp = await fetch("/api/info", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (data.serverAddress) updateServerAddress(data.serverAddress);
      if (data.modpack) updateModpackUI(data.modpack);
      updateStatusUI(data.status);
    } catch {
      updateStatusUI({ online: false });
    }
  }

  // -------------------------------------------------------------------------
  // Subtil snøfall-animasjon med av/på-knapp
  // -------------------------------------------------------------------------
  function setupSnowfall() {
    const canvas = document.getElementById("snow-canvas");
    const toggleBtn = document.getElementById("snow-toggle");
    const toggleLabel = toggleBtn ? toggleBtn.querySelector(".snow-toggle-label") : null;
    if (!canvas) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const prefersReduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const savedPref = localStorage.getItem("drita-snow");
    let enabled = savedPref !== null ? savedPref === "on" : !prefersReduced;
    let animId = null;
    let flakes = [];

    function resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.floor(window.innerWidth * dpr);
      canvas.height = Math.floor(window.innerHeight * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const count = Math.min(90, Math.max(36, Math.floor(window.innerWidth / 18)));
      flakes = Array.from({ length: count }, () => createFlake(true));
    }

    function createFlake(randomY) {
      const r = 1.1 + Math.random() * 2.5;
      return {
        x: Math.random() * window.innerWidth,
        y: randomY ? Math.random() * window.innerHeight : -10,
        r,
        vy: 0.35 + Math.random() * 0.75 + r * 0.12,
        vx: (Math.random() - 0.5) * 0.35,
        swayAmp: 0.2 + Math.random() * 0.5,
        swayPhase: Math.random() * Math.PI * 2,
        opacity: 0.25 + Math.random() * 0.5,
      };
    }

    function draw() {
      if (!enabled) return;
      ctx.clearRect(0, 0, window.innerWidth, window.innerHeight);

      for (const f of flakes) {
        f.swayPhase += 0.012;
        f.x += f.vx + Math.sin(f.swayPhase) * f.swayAmp;
        f.y += f.vy;

        if (f.y > window.innerHeight + 10) {
          Object.assign(f, createFlake(false));
        }
        if (f.x < -10) f.x = window.innerWidth + 10;
        if (f.x > window.innerWidth + 10) f.x = -10;

        ctx.beginPath();
        ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(225, 243, 255, ${f.opacity})`;
        ctx.fill();
      }

      animId = requestAnimationFrame(draw);
    }

    function applyState() {
      if (toggleBtn) toggleBtn.setAttribute("aria-pressed", String(enabled));
      if (toggleLabel) toggleLabel.textContent = enabled ? "Snø: På" : "Snø: Av";
      canvas.classList.toggle("snow-hidden", !enabled);

      if (enabled) {
        if (!animId) animId = requestAnimationFrame(draw);
      } else if (animId) {
        cancelAnimationFrame(animId);
        animId = null;
        ctx.clearRect(0, 0, window.innerWidth, window.innerHeight);
      }
    }

    resize();
    window.addEventListener("resize", resize, { passive: true });

    if (toggleBtn) {
      toggleBtn.addEventListener("click", () => {
        enabled = !enabled;
        localStorage.setItem("drita-snow", enabled ? "on" : "off");
        applyState();
      });
    }

    applyState();
  }

  setupCopyButtons();
  setupSnowfall();
  fetchInfo();
  setInterval(fetchInfo, 30000);
})();
