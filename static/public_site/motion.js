(() => {
  if (!window.matchMedia) return;
  const motionPreference = window.matchMedia("(prefers-reduced-motion: reduce)");
  if (motionPreference.matches || !("IntersectionObserver" in window)) return;

  const root = document.documentElement;
  const timers = [];
  const revealObserver = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (!entry.isIntersecting) return;
      entry.target.classList.add("is-visible");
      revealObserver.unobserve(entry.target);
    });
  }, {
    threshold: 0.12,
    rootMargin: "0px",
  });

  root.classList.add("motion-ready");

  function revealGroup(selector, stagger = 105) {
    document.querySelectorAll(selector).forEach((element, index) => {
      element.classList.add("motion-reveal");
      element.style.setProperty("--motion-delay", `${index * stagger}ms`);
      revealObserver.observe(element);
    });
  }

  function enter(element, delay, extraClass = "") {
    if (!element) return;
    element.classList.add("motion-entry");
    if (extraClass) element.classList.add(extraClass);
    element.style.setProperty("--motion-entry-delay", `${delay}ms`);
    timers.push(window.setTimeout(() => element.classList.add("is-entered"), 40 + delay));
  }

  const homeHero = document.querySelector(".home-hero");
  if (homeHero) {
    const lines = homeHero.querySelector(".home-hero-lines");
    enter(lines, 110, "motion-line-art");
    enter(homeHero.querySelector(".home-kicker"), 185);
    enter(homeHero.querySelector(".home-title"), 270);
    enter(homeHero.querySelector(".home-lede"), 385);
    enter(homeHero.querySelector(".home-appointment-button"), 505);
    enter(homeHero.querySelector(".home-hero-photo-wrap"), 635);
    timers.push(window.setTimeout(() => homeHero.classList.add("motion-bg-visible"), 70));
  }

  [".booking-intro", ".contact-hero"].forEach((selector) => {
    const intro = document.querySelector(selector);
    if (!intro) return;
    enter(intro.querySelector(".intro-eye-art"), 70, "motion-line-art");
    enter(intro.querySelector(".eyebrow"), 150);
    enter(intro.querySelector("h1"), 250);
    enter(intro.querySelector(".page-hero-lede"), 365);
  });

  revealGroup(".home-contact-item", 115);
  revealGroup(".home-service-card", 125);
  revealGroup(".booking-form-card, .booking-aside", 135);
  revealGroup(".contact-info-card", 115);
  revealGroup(".visit-feature", 0);
  revealGroup(".before-visit h2, .before-visit-item", 95);
  revealGroup(".public-footer-inner > .footer-brand-block, .public-footer-inner > .footer-links, .public-footer-inner > .footer-contact", 115);

  motionPreference.addEventListener?.("change", (event) => {
    if (!event.matches) return;
    timers.forEach(window.clearTimeout);
    revealObserver.disconnect();
    root.classList.remove("motion-ready");
    document.querySelectorAll(".motion-entry, .motion-reveal").forEach((element) => {
      element.classList.remove("motion-entry", "motion-reveal", "is-entered", "is-visible", "motion-line-art");
      element.style.removeProperty("--motion-entry-delay");
      element.style.removeProperty("--motion-delay");
    });
    document.querySelectorAll(".home-hero.motion-bg-visible").forEach((element) => element.classList.remove("motion-bg-visible"));
  });
})();
