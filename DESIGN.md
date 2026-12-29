# PrepForNursingExams Design System

> Calm, clinical, and editorial: a high-trust study workspace that turns complex preparation into precise, measurable progress.

## 1. Visual Theme & Atmosphere

**Style**: Clinical Editorial

**Keywords**: calm, precise, editorial, accessible, reassuring, data-led, disciplined

**Tone**: Professional and encouraging — NOT playful, gamified, alarmist, or promotional.

**Feel**: A quiet reference desk: crisp porcelain surfaces, dark slate boundaries, and a single disciplined track accent.

**Interaction Tier**: L2 (restrained, accessible reveals below the fold only).

**Dependencies**: GSAP + ScrollTrigger, loaded from a CDN for below-the-fold reveals only; CSS handles component interaction and fallback behavior.

Above-the-fold content always starts visible at `opacity: 1`. Scroll reveals apply only below the fold.

## 2. Color Palette & Roles

```css
:root {
  --canvas: #F6F9FC;
  --surface: #FFFFFF;
  --hairline: #E2E8F0;
  --ink: #0F172A;
  --muted-slate: #475569;
  --teas-accent: #0D9488;
  --teas-hover: #0F766E;
  --teas-soft: #CCFBF1;
  --hesi-accent: #2563EB;
  --hesi-hover: #1D4ED8;
  --hesi-soft: #DBEAFE;
  --success: #166534;
  --warning: #A16207;
  --error: #B91C1C;
  --footer-muted: #CBD5E1;
  --footer-muted-strong: #94A3B8;
  --analytics-accent: #CCFBF1;
  --dark-bg: #0B1120;
  --dark-surface: #111827;
  --dark-border: #1E293B;
  --dark-ink: #F1F5F9;

  --canvas-rgb: 246, 249, 252;
  --surface-rgb: 255, 255, 255;
  --hairline-rgb: 226, 232, 240;
  --ink-rgb: 15, 23, 42;
  --muted-slate-rgb: 71, 85, 105;
  --teas-accent-rgb: 13, 148, 136;
  --teas-soft-rgb: 204, 251, 241;
  --hesi-accent-rgb: 37, 99, 235;
  --hesi-soft-rgb: 219, 234, 254;
  --success-rgb: 22, 101, 52;
  --warning-rgb: 161, 98, 7;
  --error-rgb: 185, 28, 28;
  --footer-muted-rgb: 203, 213, 225;
  --footer-muted-strong-rgb: 148, 163, 184;
  --analytics-accent-rgb: 204, 251, 241;
  --dark-bg-rgb: 11, 17, 32;
  --dark-surface-rgb: 17, 24, 39;
  --dark-border-rgb: 30, 41, 59;
  --dark-ink-rgb: 241, 245, 249;
}
```

**Color Rules:**
- All colors are referenced through CSS variables; components do not use hard-coded hex values.
- Use the TEAS teal or HESI sapphire only as a track accent, never as a decoration across unrelated tracks.
- Dark mode applies only to the Student Portal and Exam Player; public and administrative shells remain porcelain and slate.
- Status colors are text-and-icon paired and never used as the sole information signal.
- Text contrast is checked against its actual surface; TEAS teal uses slate ink at rest, while HESI sapphire uses white.

## 3. Typography Rules

**Font Stack:**
```css
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@500;600&family=Noto+Sans:wght@400;500;600;700&family=Plus+Jakarta+Sans:wght@600;700;800&display=swap');

:root {
  --font-display: "Plus Jakarta Sans", "Avenir Next", sans-serif;
  --font-body: "Inter", "Noto Sans", "Noto Sans Math", "Segoe UI", "DejaVu Sans", sans-serif;
  --font-mono: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
}
```

| Role | Font | Size | Weight | Line Height | Letter Spacing |
|------|------|------|--------|-------------|----------------|
| Hero H1 | Plus Jakarta Sans | clamp(3rem, 5vw, 4.5rem) | 800 | 1.05 | -0.02em |
| Section H2 | Plus Jakarta Sans | clamp(2rem, 3vw, 2.75rem) | 700 | 1.12 | -0.02em |
| H3 | Plus Jakarta Sans | 1.25rem | 700 | 1.3 | -0.01em |
| Body | Inter | 1rem | 400 | 1.65 | 0 |
| Label | Inter | 0.75rem | 700 | 1.35 | 0.08em |
| Mono/Code | JetBrains Mono | 0.875rem | 500 | 1.5 | 0 |

**Typography Rules:**
- Headings use Plus Jakarta Sans; body and interface copy use Inter.
- Timers, scores, and blueprint counts use JetBrains Mono.
- Full UTF-8 math and science glyph fallback remains available in the body font stack.
- **NEVER use**: decorative serif faces, condensed display faces, script fonts, or monospace for body copy.

**Text Decoration:**
- Hero and section headings use solid ink text only: no gradient fill and no text shadow.
- The home H1 may use one immediate, opacity-preserving letter-spacing settle; no characters may be hidden or delayed.
- Links use underline affordances for navigation and in-copy references; cards and buttons do not rely on colored text alone.

## 4. Component Stylings

### Buttons
```css
.button {
  min-height: 44px; padding: 0.75rem 1.125rem;
  border: 1px solid transparent; border-radius: 0.625rem;
  background: var(--ink); color: var(--surface);
  font-family: var(--font-body); font-weight: 700;
  transition: background 160ms ease, border-color 160ms ease, transform 160ms ease;
}
.button:hover { background: var(--muted-slate); transform: translateY(-1px); }
.button:active { transform: translateY(0); }
.button:focus-visible { outline: 3px solid rgba(var(--hesi-accent-rgb), 0.28); outline-offset: 2px; }
.button:disabled { cursor: not-allowed; opacity: 0.45; transform: none; }
.button--teas { background: var(--teas-accent); color: var(--ink); }
.button--teas:hover { background: var(--teas-hover); color: var(--surface); }
.button--hesi { background: var(--hesi-accent); }
.button--hesi:hover { background: var(--hesi-hover); }
```

### Cards
```css
.card {
  background: var(--surface); border: 1px solid var(--hairline);
  border-radius: 0.875rem; box-shadow: 0 1px 2px rgba(var(--ink-rgb), 0.04);
}
.card:hover { border-color: var(--muted-slate); }
.card:active { border-color: var(--ink); }
.card:focus-within { outline: 3px solid rgba(var(--hesi-accent-rgb), 0.22); outline-offset: 2px; }
.card:disabled, .card[aria-disabled="true"] { opacity: 0.55; }

.pricing-card { display: grid; grid-template-rows: 3.5rem auto 1fr auto; }
.pricing-card__badge-slot { height: 3.5rem; display: flex; align-items: center; }
.pricing-card__title, .pricing-card__price { min-height: 2.25rem; display: flex; align-items: center; }
```

### Navigation
```css
.nav { height: 72px; background: rgba(var(--surface-rgb), 0.96); border-bottom: 1px solid var(--hairline); }
.nav a { color: var(--ink); text-decoration: none; }
.nav a:hover { text-decoration: underline; text-underline-offset: 4px; }
.nav a:focus-visible { outline: 3px solid rgba(var(--hesi-accent-rgb), 0.28); outline-offset: 3px; }
.nav.is-scrolled { box-shadow: 0 4px 18px rgba(var(--ink-rgb), 0.06); }
```

### Links
```css
.text-link { color: inherit; text-decoration: underline; text-decoration-thickness: 1px; text-underline-offset: 0.18em; }
.text-link:hover { text-decoration-thickness: 2px; }
.text-link:active { color: var(--muted-slate); }
.text-link:focus-visible { outline: 3px solid rgba(var(--hesi-accent-rgb), 0.28); outline-offset: 3px; }
```

### Tags / Badges
```css
.badge { min-height: 26px; display: inline-flex; align-items: center; border: 1px solid var(--hairline); border-radius: 999px; padding: 0.25rem 0.625rem; font-size: 0.75rem; font-weight: 700; }
.badge--teas { color: var(--teas-hover); background: var(--teas-soft); }
.badge--hesi { color: var(--hesi-hover); background: var(--hesi-soft); }
.badge:disabled { opacity: 0.5; }
```

## 5. Layout Principles

**Container:**
- Max width: 1180px
- Page padding: 24px desktop, 16px mobile
- Reading measure: 68ch

**Spacing Scale:**
- 4px, 8px, 12px, 16px, 24px, 32px, 48px, 72px, 96px
- Section padding: 72px desktop, 48px mobile
- Card internal padding: 24px

**Grid:**
```css
.content-grid { display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); gap: 24px; }
.pricing-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 24px; align-items: stretch; }
```

## 6. Depth & Elevation

| Level | Treatment | Use |
|-------|-----------|-----|
| Flat | No shadow; hairline border | Tables, text blocks, quiet panels |
| Subtle | `0 1px 2px rgba(var(--ink-rgb), 0.04)` | Standard cards |
| Elevated | `0 10px 30px rgba(var(--ink-rgb), 0.08)` | Pricing, menus, dialogs |
| Floating | `0 18px 48px rgba(var(--ink-rgb), 0.12)` | Short-lived overlays and alerts |

## 7. Animation & Interaction

**Motion Philosophy**: Restrained motion of 160–240ms; no surprise movement or continuous ambient animation. Above-fold copy always paints at opacity 1.

**Tier**: L2 (GSAP + ScrollTrigger for below-the-fold content only).

### Dependencies
```html
<script src="https://cdn.jsdelivr.net/npm/gsap@3.12.5/dist/gsap.min.js" defer></script>
<script src="https://cdn.jsdelivr.net/npm/gsap@3.12.5/dist/ScrollTrigger.min.js" defer></script>
```

**Entrance Animation:**
```css
.hero { opacity: 1; }
.hero [class*="reveal"] { opacity: 1; transform: none; }
.below-fold-reveal { opacity: 1; transform: none; }
.home-page .hero h1 { animation: hero-track-settle 240ms ease-out both; }
@keyframes hero-track-settle {
  from { letter-spacing: 0.005em; }
  to { letter-spacing: -0.035em; }
}
```

**Scroll Behavior:** GSAP ScrollTrigger reveals only elements below the initial viewport once with a 12px upward settle over 220ms. Above-fold content is excluded. The navigation adds an `is-scrolled` elevation state after 16px of scroll. Native IntersectionObserver is the reveal fallback if the CDN is unavailable.

**Hover & Focus:** Motion is limited to one pixel of lift or a border/background change; focus is always a visible 3px offset ring.

**Special Effects:** One procedural Three.js clinical-glass/orbit scene is allowed on the home hero, with a static SVG fallback, reduced-motion fallback, and pause-when-offscreen behavior. Cards use a restrained CSS perspective tilt on hover. H2 and body reveals occur only below the fold. No scroll-jacking, animated gradients, custom cursors, or score counters.

**Reduced Motion:**
```css
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    scroll-behavior: auto !important;
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
  }
  .below-fold-reveal { opacity: 1 !important; transform: none !important; }
  .home-page .hero h1 { animation: none !important; letter-spacing: -0.035em; }
}
```

## 8. Do's and Don'ts

### Do
- Use generous whitespace and a 1180px maximum content width.
- Keep all study decisions measurable and easy to scan.
- Pair track accents with clear text labels.
- Preserve minimum 44px touch targets.
- Use UTF-8 math/science symbols and semantic HTML.
- Keep pricing badge slots, titles, and prices aligned.
- Maintain visible keyboard focus and reduced-motion support.
- Use real data only; distinguish illustrative or empty states clearly.

### Don't
- ❌ Use neon purple or cyan gradients.
- ❌ Use fake student reviews, fake ratings, or fabricated statistics.
- ❌ Leave unresolved template text or placeholders in shipped copy.
- ❌ Fade the above-the-fold hero in at load.
- ❌ Use continuous pulsing, flashing, or confetti-like celebration.
- ❌ Use rounded dashboard cards everywhere or oversized icon containers.
- ❌ Mix TEAS teal and HESI sapphire on the same selection.
- ❌ Hide required text solely behind hover or tooltips.
- ❌ Use unsupported street addresses or phone numbers.
- ❌ Use SVG uploads or animated images as question assets.

## 9. Responsive Behavior & Accessibility

**Breakpoints:**
| Name | Width | Key Changes |
|------|-------|-------------|
| Desktop | > 1024px | 12-column grid; full navigation; three-column pricing |
| Tablet | 641–1024px | 8-column or 2-column grids; compact navigation |
| Mobile | <= 640px | Single-column layout; 16px page padding; stacked actions |

**Touch Targets:** minimum 44 × 44px.

**Collapsing Strategy:** Navigation labels move to a compact menu; pricing cards stack; wide tables become horizontally scrollable data regions rather than overflow the page.

### Accessibility
- Use semantic landmarks, one page-level H1, ordered headings, associated form labels, and native `details` accordions.
- Keyboard focus is always visible with a 3px offset outline; skip navigation is available before the header.
- Keep text contrast at or above WCAG AA for regular text, and never rely on track color alone to convey meaning.
- Interactive targets remain at least 44 × 44px; icon-only controls include accessible names.
- Respect `prefers-reduced-motion`; reduced motion disables all reveals, tilt, and the WebGL scene while preserving static SVG hero art.
- Error, success, and empty states are announced with status/alert semantics; tables have labels and scrollable regions on narrow screens.

```css
@media (max-width: 640px) {
  .pricing-grid { grid-template-columns: 1fr; }
  .content-grid { grid-template-columns: 1fr; }
  .nav { height: 64px; }
  body { overflow-x: hidden; }
  .button, .nav a { min-height: 44px; }
}
```
