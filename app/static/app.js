(function () {
  var shell = document.getElementById("app-shell");
  var toggle = document.getElementById("sidebar-toggle");
  var backdrop = document.getElementById("sidebar-backdrop");
  if (!shell || !toggle) return;

  var STORAGE_KEY = "donorDeskNavCollapsed";

  function isMobile() {
    return window.matchMedia("(max-width: 900px)").matches;
  }

  function setState(collapsed) {
    shell.classList.toggle("nav-collapsed", collapsed);
    // Only persist the desktop "collapsed" preference — mobile always starts closed.
    if (!isMobile()) {
      localStorage.setItem(STORAGE_KEY, collapsed ? "1" : "0");
    }
  }

  // Restore desktop preference on load; mobile always starts with the nav closed.
  if (!isMobile() && localStorage.getItem(STORAGE_KEY) === "1") {
    shell.classList.add("nav-collapsed");
  }

  toggle.addEventListener("click", function () {
    setState(!shell.classList.contains("nav-collapsed"));
  });

  if (backdrop) {
    backdrop.addEventListener("click", function () {
      setState(false);
    });
  }
})();

// Show a brief loading state on the submit button of any form — most useful
// on actions that take a moment (bulk email send, spreadsheet import).
(function () {
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!(form instanceof HTMLFormElement)) return;
    var btn = form.querySelector('button[type="submit"]');
    if (btn && !btn.classList.contains("is-loading")) {
      btn.classList.add("is-loading");
      btn.disabled = true;
    }
  });
})();
