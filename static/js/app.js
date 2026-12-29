(function () {
  "use strict";

  const menuButton = document.querySelector(".menu-toggle");
  const menu = document.querySelector(".nav-drawer");
  if (menuButton && menu) {
    menuButton.addEventListener("click", function () {
      const open = menuButton.getAttribute("aria-expanded") !== "true";
      menuButton.setAttribute("aria-expanded", String(open));
      menu.classList.toggle("is-open", open);
      menuButton.querySelector(".sr-only").textContent = open ? "Close navigation menu" : "Open navigation menu";
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && menu.classList.contains("is-open")) {
        menu.classList.remove("is-open");
        menuButton.setAttribute("aria-expanded", "false");
        menuButton.querySelector(".sr-only").textContent = "Open navigation menu";
        menuButton.focus();
      }
    });
    window.addEventListener("resize", function () {
      if (window.innerWidth > 760) {
        menu.classList.remove("is-open");
        menuButton.setAttribute("aria-expanded", "false");
      }
    });
  }

  const nav = document.querySelector(".nav");
  if (nav) {
    const updateNavElevation = function () {
      nav.classList.toggle("is-scrolled", window.scrollY > 16);
    };
    window.addEventListener("scroll", updateNavElevation, { passive: true });
    updateNavElevation();
  }

  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const revealItems = Array.from(document.querySelectorAll("[data-reveal]"))
    .filter(function (item) { return item.getBoundingClientRect().top > window.innerHeight; });
  if (!reducedMotion && revealItems.length && window.gsap && window.ScrollTrigger) {
    window.gsap.registerPlugin(window.ScrollTrigger);
    revealItems.forEach(function (item) {
      window.gsap.fromTo(item, { autoAlpha: 0, y: 12 }, {
        autoAlpha: 1,
        y: 0,
        duration: 0.22,
        ease: "power1.out",
        scrollTrigger: { trigger: item, start: "top 88%", once: true }
      });
    });
  } else if (!reducedMotion && revealItems.length && "IntersectionObserver" in window) {
    const observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        entry.target.classList.add("is-visible");
        observer.unobserve(entry.target);
      });
    }, { threshold: 0.15 });
    revealItems.forEach(function (item) {
      item.classList.add("below-fold-reveal");
      observer.observe(item);
    });
  }

  const trackButtons = document.querySelectorAll("[data-track-choice]");
  const trackCallout = document.getElementById("track-callout");
  const trackLabels = {
    teas7: "TEAS 7 ladder: Reading, Mathematics, Science, and English & Language Usage, plus a four-section simulator.",
    hesi_a2: "HESI A2 ladder: customizable required subjects with multiple practice tests per selected subject."
  };
  trackButtons.forEach(function (button) {
    button.addEventListener("click", function () {
      const selectedTrack = button.dataset.trackChoice;
      trackButtons.forEach(function (item) {
        const selected = item === button;
        item.classList.toggle("is-selected", selected);
        item.setAttribute("aria-pressed", String(selected));
      });
      if (trackCallout) trackCallout.textContent = trackLabels[selectedTrack];
      document.body.classList.toggle("pricing-page--hesi", selectedTrack === "hesi_a2");
      const featuredCta = document.querySelector(".pricing-card--featured .pricing-cta");
      if (featuredCta) {
        featuredCta.classList.remove("button--teas", "button--hesi");
        featuredCta.classList.add(selectedTrack === "teas7" ? "button--teas" : "button--hesi");
      }
      document.querySelectorAll("[data-track-link]").forEach(function (link) {
        link.href = "/register?track=" + encodeURIComponent(selectedTrack);
      });
      document.querySelectorAll("[data-checkout-track]").forEach(function (input) {
        input.value = selectedTrack;
      });
    });
  });

  const faqSearch = document.getElementById("faq-search");
  const faqButtons = document.querySelectorAll("[data-faq-category]");
  if (faqSearch) {
    let activeCategory = "all";
    const items = Array.from(document.querySelectorAll(".faq-item"));
    const categories = Array.from(document.querySelectorAll(".faq-category"));
    const emptyState = document.querySelector(".faq-no-results");
    const updateFaqs = function () {
      const query = faqSearch.value.trim().toLowerCase();
      let visibleCount = 0;
      items.forEach(function (item) {
        const category = item.closest(".faq-category").dataset.faqCategory;
        const matches = (activeCategory === "all" || category === activeCategory)
          && item.dataset.search.includes(query);
        item.hidden = !matches;
        if (matches) visibleCount += 1;
      });
      categories.forEach(function (category) {
        category.hidden = !Array.from(category.querySelectorAll(".faq-item")).some(function (item) {
          return !item.hidden;
        });
      });
      if (emptyState) emptyState.hidden = visibleCount > 0;
    };
    faqSearch.addEventListener("input", updateFaqs);
    faqButtons.forEach(function (button) {
      if (button.tagName !== "BUTTON") return;
      button.addEventListener("click", function () {
        activeCategory = button.dataset.faqCategory;
        faqButtons.forEach(function (item) {
          if (item.tagName !== "BUTTON") return;
          const selected = item === button;
          item.classList.toggle("is-selected", selected);
          item.setAttribute("aria-pressed", String(selected));
        });
        updateFaqs();
      });
    });
  }
})();
