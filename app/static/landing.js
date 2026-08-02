// Animated landing page hero + feature grid, using Framer Motion.
// Progressive enhancement only: app/templates/landing.html renders the same
// content as plain server-rendered HTML first (#landing-static). This script
// hides that and mounts an animated version in its place — if this file fails
// to load (CDN blocked, JS disabled), the static page underneath still works.
//
// Timing/easing follows the same principles as the rest of the app's motion
// (see app.css): ~150-300ms for hover feedback, ~300-500ms staggered reveals,
// small (8-24px) translate distances so it reads as a fade, not a slide.

const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
if (reduceMotion) {
  // Respect the OS setting by doing nothing — the static, unanimated
  // content stays exactly as rendered.
} else {
  mount();
}

async function mount() {
  let React, createRoot, motion, htm;
  try {
    [{ default: React }, { createRoot }, { motion }, { default: htm }] = await Promise.all([
      import("react"),
      import("react-dom/client"),
      import("framer-motion"),
      import("htm"),
    ]);
  } catch (err) {
    console.error("Donor Desk: landing animation failed to load; static page remains visible.", err);
    return;
  }

  const html = htm.bind(React.createElement);
  const container = document.getElementById("landing-animated");
  const staticEl = document.getElementById("landing-static");
  if (!container) return;

  const loginUrl = container.dataset.loginUrl || "/login";
  const easeOut = [0.16, 1, 0.3, 1];

  const heroItem = {
    hidden: { opacity: 0, y: 16 },
    show: { opacity: 1, y: 0, transition: { duration: 0.5, ease: easeOut } },
  };
  const heroContainer = {
    hidden: {},
    show: { transition: { staggerChildren: 0.1 } },
  };

  function Hero() {
    return html`
      <${motion.section} class="hero" initial="hidden" animate="show" variants=${heroContainer}>
        <${motion.h1} variants=${heroItem}>One place to trust your donor community.</${motion.h1}>
        <${motion.p} class="lead" variants=${heroItem}>
          Donor Desk turns Harbour Lights' donation spreadsheet into something you can actually rely on —
          clean records, timely thank-yous, and instant answers for the director, without an afternoon of manual work.
        </${motion.p}>
        <${motion.a}
          href=${loginUrl}
          role="button"
          variants=${heroItem}
          whileHover=${{ y: -2, boxShadow: "0 8px 20px rgba(8,145,178,0.28)" }}
          whileTap=${{ y: 0, scale: 0.98 }}
          transition=${{ duration: 0.15, ease: easeOut }}
        >Admin Login</${motion.a}>
      </${motion.section}>
    `;
  }

  const FEATURES = [
    { title: "Trust the data", body: "Messy dates, mismatched amounts, and probable duplicate donors are flagged automatically — nothing is changed without your confirmation." },
    { title: "Catch lapsing donors", body: "Regular givers who've gone quiet, and first-time donors no one followed up with, surface on their own — no more relying on memory." },
    { title: "Never miss a thank-you", body: "Send a thank-you and receipt to every unthanked donor in one click, with a full record of what was sent and when." },
    { title: "Answer the director in seconds", body: "Top donors and totals by campaign, ready instantly — no more piecing it together from the spreadsheet by hand." },
  ];

  const gridContainer = { hidden: {}, show: { transition: { staggerChildren: 0.08 } } };
  const cardItem = {
    hidden: { opacity: 0, y: 20 },
    show: { opacity: 1, y: 0, transition: { duration: 0.4, ease: easeOut } },
  };

  function FeatureGrid() {
    return html`
      <${motion.section}
        class="feature-grid"
        initial="hidden"
        whileInView="show"
        viewport=${{ once: true, amount: 0.2 }}
        variants=${gridContainer}
      >
        ${FEATURES.map(
          (f) => html`
            <${motion.div}
              key=${f.title}
              class="feature-card"
              variants=${cardItem}
              whileHover=${{ y: -6, boxShadow: "0 14px 28px rgba(8,145,178,0.18)" }}
              transition=${{ duration: 0.2, ease: easeOut }}
            >
              <h3>${f.title}</h3>
              <p>${f.body}</p>
            </${motion.div}>
          `
        )}
      </${motion.section}>
    `;
  }

  function App() {
    return html`<${React.Fragment}><${Hero} /><${FeatureGrid} /></${React.Fragment}>`;
  }

  const root = createRoot(container);
  root.render(html`<${App} />`);
  if (staticEl) staticEl.style.display = "none";
}
