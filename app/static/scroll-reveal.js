// Lightweight scroll-reveal for the landing page sections that come after
// the hero (the hero itself uses Framer Motion — see landing.js). No CDN
// dependency here on purpose: plain IntersectionObserver + a CSS class,
// nothing to fail if a third-party import is blocked.
(function () {
  // Header gets a border + shadow only once scrolled, so it sits flush
  // against the hero at the top of the page.
  var header = document.querySelector(".public-header");
  if (header) {
    var onScroll = function () {
      header.classList.toggle("is-stuck", window.scrollY > 8);
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
  }

  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var items = document.querySelectorAll("[data-reveal]");
  if (!items.length) return;

  if (reduceMotion || !("IntersectionObserver" in window)) {
    items.forEach(function (el) { el.classList.add("revealed"); });
    return;
  }

  var observer = new IntersectionObserver(
    function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        var el = entry.target;
        var delay = parseInt(el.dataset.revealDelay || "0", 10);
        setTimeout(function () { el.classList.add("revealed"); }, delay);
        observer.unobserve(el);
      });
    },
    { threshold: 0.15, rootMargin: "0px 0px -60px 0px" }
  );

  items.forEach(function (el) { observer.observe(el); });
})();
