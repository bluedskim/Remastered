(function () {
  "use strict";

  function setInFlight(root, inFlight) {
    if (!root) return;
    root.querySelectorAll("[data-feedback-rating]").forEach(function (btn) {
      btn.disabled = !!inFlight;
      if (inFlight) btn.dataset.feedbackInFlight = "1";
      else delete btn.dataset.feedbackInFlight;
    });
  }

  function applyRating(root, rating) {
    root.querySelectorAll("[data-feedback-rating]").forEach(function (btn) {
      var v = Number(btn.getAttribute("data-feedback-rating"));
      var active = rating !== null && rating === v;
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.classList.toggle("job-feedback-btn--active", active);
    });
    if (rating === null || rating === undefined) {
      root.removeAttribute("data-user-rating");
    } else {
      root.setAttribute("data-user-rating", String(rating));
    }
    // My jobs rows only ever show the selected icon, so a cleared vote
    // leaves nothing to show.
    if (root.classList.contains("job-feedback--list")) {
      root.hidden = rating === null || rating === undefined;
    }
  }

  function currentRating(root) {
    var v = root.getAttribute("data-user-rating");
    if (v === null || v === "") return null;
    var n = Number(v);
    return n === 1 || n === -1 ? n : null;
  }

  function sendVote(root, jobId, rating) {
    if (!jobId || root.dataset.feedbackInFlight === "1") return;
    setInFlight(root, true);
    fetch("/api/jobs/" + encodeURIComponent(jobId) + "/feedback", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ rating: rating }),
    })
      .then(function (resp) {
        if (!resp.ok) {
          return resp.json().catch(function () {
            return {};
          }).then(function (data) {
            var msg =
              (data && data.detail) ||
              (typeof window.t === "function"
                ? window.t("feedback.save_failed")
                : "Could not save your feedback. Try again.");
            throw new Error(msg);
          });
        }
        return resp.json();
      })
      .then(function (data) {
        applyRating(root, data.rating == null ? null : Number(data.rating));
      })
      .catch(function (err) {
        var fallback =
          typeof window.t === "function"
            ? window.t("feedback.save_failed")
            : "Could not save your feedback. Try again.";
        window.alert(err && err.message ? err.message : fallback);
      })
      .finally(function () {
        setInFlight(root, false);
      });
  }

  function initFeedbackRoot(root) {
    if (!root || root.dataset.feedbackReady === "1") return;
    root.dataset.feedbackReady = "1";
    var jobId = root.getAttribute("data-job-id");
    var initial = root.getAttribute("data-user-rating");
    var rating =
      initial === "" || initial === null || initial === undefined
        ? null
        : Number(initial);
    if (rating !== 1 && rating !== -1) rating = null;
    applyRating(root, rating);
    root.querySelectorAll("[data-feedback-rating]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var v = Number(btn.getAttribute("data-feedback-rating"));
        if (v !== 1 && v !== -1) return;
        // Clicking the icon that is already selected clears the vote
        // (sent as an explicit null so the server never has to guess).
        sendVote(root, jobId, currentRating(root) === v ? null : v);
      });
    });
  }

  function scan() {
    document.querySelectorAll("[data-job-feedback]").forEach(initFeedbackRoot);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", scan);
  } else {
    scan();
  }
  document.body.addEventListener("htmx:afterSwap", scan);
  document.body.addEventListener("htmx:oobAfterSwap", scan);
  document.body.addEventListener("remastered:job-list-appended", scan);
})();
