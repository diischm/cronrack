// Appearance: the top-bar light/dark key and Settings > Appearance. Every control shows the
// same state and stays in sync, also across tabs.
//   Theme       Light / Dark saved as "cronrack-theme"; System removes the key and the page
//               follows prefers-color-scheme, also when the device switches while it's open.
//   Reduce animations  "cronrack-reduce-motion": "on" turns the little motion there is off
//               (data-motion="off"). prefers-reduced-motion does the same; the switch shows
//               only the saved choice.
// theme-init.js already set the <html> attributes before first paint; this file only reacts.
// Storage can be blocked (private mode): every access is in try/catch, and a choice then
// still works for this page. Loaded with defer.
(function () {
  "use strict";
  const root = document.documentElement;
  const KEYS = { theme: "cronrack-theme", motion: "cronrack-reduce-motion" };
  const buttons = document.querySelectorAll("[data-theme-toggle]");
  const themePicker = document.getElementById("theme-picker");
  const motionField = document.getElementById("pref-motion-field");
  const themeRadios = themePicker ? themePicker.querySelectorAll("input[type=radio][name=theme]") : [];
  const motionSwitch = document.getElementById("pref-reduce-motion");
  const media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  const reduced = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
  const unsaved = {}; // the choices made while storage is blocked, for this page only

  function read(name) {
    let value = Object.prototype.hasOwnProperty.call(unsaved, name) ? unsaved[name] : null;
    try {
      value = window.localStorage.getItem(KEYS[name]);
    } catch (e) {
      // blocked: keep the in-page choice
    }
    return value;
  }

  function save(name, value) {
    unsaved[name] = value;
    try {
      if (value) {
        window.localStorage.setItem(KEYS[name], value);
      } else {
        window.localStorage.removeItem(KEYS[name]);
      }
    } catch (e) {
      // blocked: the choice works for this page only
    }
  }

  function savedTheme() {
    const value = read("theme");
    return value === "light" || value === "dark" ? value : null;
  }

  function apply() {
    const choice = savedTheme();
    const theme = choice || (media && media.matches ? "dark" : "light");
    const reduce = read("motion") === "on";
    root.setAttribute("data-theme", theme);
    root.setAttribute("data-motion", reduce || (reduced && reduced.matches) ? "off" : "on");
    buttons.forEach((button) => {
      button.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
    });
    themeRadios.forEach((radio) => {
      radio.checked = radio.value === (choice || "system");
    });
    if (motionSwitch) {
      motionSwitch.checked = reduce; // the saved choice only, not the device's setting
    }
  }

  buttons.forEach((button) => {
    button.addEventListener("click", () => {
      save("theme", root.getAttribute("data-theme") === "dark" ? "light" : "dark");
      apply();
    });
  });
  themeRadios.forEach((radio) => {
    radio.addEventListener("change", () => {
      if (radio.checked) {
        save("theme", radio.value === "system" ? null : radio.value);
        apply();
      }
    });
  });
  if (motionSwitch) {
    motionSwitch.addEventListener("change", () => {
      save("motion", motionSwitch.checked ? "on" : null);
      apply();
    });
  }
  if (media) {
    media.addEventListener("change", apply); // only changes the page while nothing is saved
  }
  if (reduced) {
    reduced.addEventListener("change", apply);
  }
  window.addEventListener("storage", (event) => {
    if (event.key === null || Object.values(KEYS).includes(event.key)) {
      apply();
    }
  });

  // Settings: the controls need JS, so they stay hidden until here.
  if (themePicker) {
    themePicker.hidden = false;
  }
  if (motionField) {
    motionField.hidden = false;
  }
  const note = document.getElementById("theme-nojs");
  if (note && themePicker) {
    note.hidden = true;
  }
  apply();
})();
