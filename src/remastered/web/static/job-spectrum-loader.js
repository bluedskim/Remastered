(function () {
  "use strict";

  var RETRY_MS = 2000;
  var TIMEOUT_MS = 120000;
  function failureMessage() {
    return typeof window.t === "function"
      ? window.t("spectrum.load_failed")
      : "The spectrum comparison could not be loaded. Refresh the page or try again in a few minutes.";
  }

  var inflight = new WeakMap();

  function schedule(fn, ms) {
    return window.setTimeout(fn, ms);
  }

  function cancel(id) {
    if (id) window.clearTimeout(id);
  }

  function fetchSpectrumPanel(panel, startedAt) {
    var url = panel.getAttribute("data-spectrum-fetch");
    if (!url) return;

    if (inflight.get(panel)) return;
    inflight.set(panel, true);

    var loadingEl = panel.querySelector("[data-spectrum-loading-message]");
    if (loadingEl) {
      loadingEl.textContent =
        typeof window.t === "function"
          ? window.t("spectrum.loading")
          : "Preparing spectrum comparison…";
    }

    window
      .fetch(url, { credentials: "same-origin", headers: { Accept: "text/html" } })
      .then(function (resp) {
        inflight.delete(panel);
        if (resp.status === 404) {
          if (Date.now() - startedAt >= TIMEOUT_MS) {
            if (loadingEl) loadingEl.textContent = failureMessage();
            panel.removeAttribute("data-spectrum-fetch");
            return;
          }
          schedule(function () {
            fetchSpectrumPanel(panel, startedAt);
          }, RETRY_MS);
          return;
        }
        if (!resp.ok) {
          if (loadingEl) loadingEl.textContent = failureMessage();
          panel.removeAttribute("data-spectrum-fetch");
          return;
        }
        return resp.text().then(function (html) {
          var mount = panel.closest("#job-spectrum") || panel.parentElement;
          if (!mount) return;
          mount.innerHTML = html;
          if (window.RemasteredSpectrum && typeof window.RemasteredSpectrum.initAllPanels === "function") {
            window.RemasteredSpectrum.initAllPanels(mount);
          }
        });
      })
      .catch(function () {
        inflight.delete(panel);
        if (Date.now() - startedAt >= TIMEOUT_MS) {
          if (loadingEl) loadingEl.textContent = failureMessage();
          panel.removeAttribute("data-spectrum-fetch");
          return;
        }
        schedule(function () {
          fetchSpectrumPanel(panel, startedAt);
        }, RETRY_MS);
      });
  }

  function scan(root) {
    var scope = root || document;
    scope.querySelectorAll("[data-spectrum-panel][data-spectrum-fetch]").forEach(function (panel) {
      if (panel.getAttribute("data-spectrum-poll-started")) return;
      panel.setAttribute("data-spectrum-poll-started", "1");
      fetchSpectrumPanel(panel, Date.now());
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      scan(document);
    });
  } else {
    scan(document);
  }
  document.body.addEventListener("htmx:oobAfterSwap", function (evt) {
    if (!evt.detail || !evt.detail.target) return;
    var target = evt.detail.target;
    if (target.id === "job-spectrum" || target.querySelector("[data-spectrum-fetch]")) {
      scan(target);
    }
  });
})();