(function () {
  "use strict";

  var POLL_MS = 1200;
  var POLL_MAX_FAILURES = 3;

  function findStatusEl(button) {
    var host = button.closest(".ab-downloads") || button.parentElement;
    if (!host) return null;
    return host.querySelector("[data-video-download-status]");
  }

  function setStatus(button, message, isError) {
    var el = findStatusEl(button);
    if (!el) return;
    if (!message) {
      el.hidden = true;
      el.textContent = "";
      el.classList.remove("video-download-status--error");
      return;
    }
    el.hidden = false;
    el.textContent = message;
    el.classList.toggle("video-download-status--error", !!isError);
  }

  function triggerFileDownload(url, filename) {
    var link = document.createElement("a");
    link.href = url;
    if (filename) {
      link.download = filename;
    }
    link.rel = "noopener";
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  function isUserFriendlyDetail(detail) {
    if (typeof detail !== "string") return false;
    var trimmed = detail.trim();
    if (!trimmed || trimmed.length > 280) return false;
    if (trimmed.indexOf("/") !== -1 || trimmed.indexOf("\\") !== -1) return false;
    if (trimmed.toLowerCase().indexOf("traceback") !== -1) return false;
    if (trimmed.toLowerCase().indexOf("exception") !== -1) return false;
    return true;
  }

  function tr(key, params) {
    return typeof window.t === "function" ? window.t(key, params) : null;
  }

  function videoPreparing() {
    return tr("video.preparing") || "Preparing video…";
  }

  function downloadVideoLabel() {
    return tr("player.download.video") || "Download video";
  }

  function messageForPollFailure(resp, body) {
    if (resp.status === 401) {
      return tr("video.sign_in_again") || "Please sign in again to download the video.";
    }
    if (body && isUserFriendlyDetail(body.detail)) {
      return body.detail.trim();
    }
    return tr("video.status_check_failed") || "Could not check video status. Please try again.";
  }

  function pollStatus(jobId, button, filename, consecutiveFailures) {
    consecutiveFailures = consecutiveFailures || 0;
    return fetch("/api/jobs/" + encodeURIComponent(jobId) + "/video-download", {
      credentials: "same-origin",
    })
      .then(function (resp) {
        if (!resp.ok) {
          return resp
            .json()
            .catch(function () {
              return {};
            })
            .then(function (body) {
              var failures = consecutiveFailures + 1;
              if (failures < POLL_MAX_FAILURES) {
                return new Promise(function (resolve) {
                  setTimeout(function () {
                    resolve(pollStatus(jobId, button, filename, failures));
                  }, POLL_MS);
                });
              }
              throw new Error(messageForPollFailure(resp, body));
            });
        }
        return resp.json();
      })
      .then(function (data) {
        if (data.status === "building") {
          setStatus(button, videoPreparing(), false);
          return new Promise(function (resolve) {
            setTimeout(function () {
              resolve(pollStatus(jobId, button, filename, 0));
            }, POLL_MS);
          });
        }
        if (data.status === "ready" && data.download_url) {
          setStatus(button, "", false);
          triggerFileDownload(
            data.download_url,
            data.download_filename || filename
          );
          button.disabled = false;
          button.textContent = downloadVideoLabel();
          return;
        }
        if (data.status === "failed") {
          throw new Error(data.error || tr("video.prepare_failed") || "Video preparation failed.");
        }
        setStatus(button, "Preparing video…", false);
        return new Promise(function (resolve) {
          setTimeout(function () {
            resolve(pollStatus(jobId, button, filename, 0));
          }, POLL_MS);
        });
      });
  }

  function onClick(button) {
    if (button.disabled) return;
    var jobId = button.getAttribute("data-job-id");
    if (!jobId) return;
    var filename = button.getAttribute("data-download-filename") || "";
    button.disabled = true;
    button.textContent = videoPreparing();
    setStatus(button, videoPreparing(), false);

    fetch("/api/jobs/" + encodeURIComponent(jobId) + "/video-download", {
      method: "POST",
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (resp) {
        return resp.json().then(function (body) {
          if (!resp.ok) {
            var fallback = tr("video.start_failed") || "Could not start video download.";
            var detail = body && body.detail ? body.detail : fallback;
            throw new Error(typeof detail === "string" ? detail : fallback);
          }
          return body;
        });
      })
      .then(function (data) {
        if (data.status === "ready" && data.download_url) {
          setStatus(button, "", false);
          triggerFileDownload(
            data.download_url,
            data.download_filename || filename
          );
          button.disabled = false;
          button.textContent = downloadVideoLabel();
          return;
        }
        return pollStatus(jobId, button, filename, 0);
      })
      .catch(function (err) {
        button.disabled = false;
        button.textContent = "Download video";
        setStatus(button, err.message || tr("video.prepare_failed") || "Video preparation failed.", true);
      });
  }

  if (!window.__remasteredVideoDownloadClickBound) {
    window.__remasteredVideoDownloadClickBound = true;
    document.addEventListener("click", function (event) {
      var button = event.target.closest("[data-video-download]");
      if (!button) return;
      onClick(button);
    });
  }
})();