// Breakpoints, read from the --bp-* tokens (tokens/scale.css) so JS and CSS share one source of truth.
// Phone is width < bp.phone; tablet is [bp.tablet, bp.desktop); desktop >= bp.desktop; wide >= bp.wide.
const cs = getComputedStyle(document.documentElement);
const num = (name, fallback) => parseInt(cs.getPropertyValue(name), 10) || fallback;
export const bp = { phone: num("--bp-phone", 640), tablet: num("--bp-tablet", 640), desktop: num("--bp-desktop", 960), wide: num("--bp-wide", 1280) };
export const mqPhone = () => matchMedia(`(width < ${bp.phone}px)`);
export const mqTabletUp = () => matchMedia(`(width >= ${bp.tablet}px)`);
export const mqWide = () => matchMedia(`(width >= ${bp.wide}px)`);
