// Loaded in <head> WITHOUT defer/async, so it runs before the page is drawn. It only sets two
// attributes on <html>; the CSS does the rest, so the page never flashes the wrong theme.
//
//   data-theme   "light" | "dark": the saved "cronrack-theme", else the device setting
//                (prefers-color-scheme). theme.js follows the device live while nothing is
//                saved.
//   data-motion  "on" (default) | "off": "off" when Settings > Appearance > "Reduce
//                animations" is on ("cronrack-reduce-motion" = "on") or the device asks for
//                reduced motion (prefers-reduced-motion always wins).
//
// Storage can be blocked (private mode, strict settings): every read is in try/catch, and
// anything missing or unknown falls back to the default.
(function () {
  "use strict";
  const root = document.documentElement;

  function read(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (e) {
      return null; // blocked: use the default
    }
  }

  function matches(query) {
    return Boolean(window.matchMedia && window.matchMedia(query).matches);
  }

  let theme = read("cronrack-theme");
  if (theme !== "light" && theme !== "dark") {
    theme = matches("(prefers-color-scheme: dark)") ? "dark" : "light";
  }
  root.setAttribute("data-theme", theme);
  const reduce = read("cronrack-reduce-motion") === "on" || matches("(prefers-reduced-motion: reduce)");
  root.setAttribute("data-motion", reduce ? "off" : "on");
})();
