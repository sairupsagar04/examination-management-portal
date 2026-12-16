/* Examination Portal — motion layer.
   Progressive enhancement only: every page is fully usable without this file.
   - Scroll reveals for cards, stat cards, tables and notifications.
   - Count-up animation for dashboard stat numerals.
   Both respect prefers-reduced-motion. */
(function () {
  "use strict";

  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ---------- Scroll reveals ---------- */
  var revealTargets = document.querySelectorAll(
    ".card, .stat-grid, .table-wrap, .notification, .empty-state"
  );
  if (!reduced && "IntersectionObserver" in window) {
    revealTargets.forEach(function (el, i) {
      el.classList.add("reveal");
      el.style.transitionDelay = Math.min(i % 6, 5) * 55 + "ms";
    });
    var observer = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            entry.target.classList.add("in-view");
            observer.unobserve(entry.target);
          }
        });
      },
      { threshold: 0.08, rootMargin: "0px 0px -6% 0px" }
    );
    revealTargets.forEach(function (el) { observer.observe(el); });
  }

  /* ---------- Stat counters ---------- */
  var counters = document.querySelectorAll(".stat-value");
  counters.forEach(function (el) {
    var raw = el.textContent.trim();
    var target = parseFloat(raw.replace(/[^0-9.\-]/g, ""));
    if (reduced || isNaN(target) || !/^-?[\d,]+(\.\d+)?$/.test(raw)) return;

    var decimals = (raw.split(".")[1] || "").length;
    var duration = 950;
    var start = null;

    function frame(ts) {
      if (!start) start = ts;
      var progress = Math.min((ts - start) / duration, 1);
      // Ease-out expo: fast start, long gentle settle.
      var eased = progress === 1 ? 1 : 1 - Math.pow(2, -10 * progress);
      el.textContent = (target * eased).toLocaleString("en-IN", {
        minimumFractionDigits: decimals,
        maximumFractionDigits: decimals
      });
      if (progress < 1) requestAnimationFrame(frame);
      else el.textContent = raw;
    }
    requestAnimationFrame(frame);
  });
})();
