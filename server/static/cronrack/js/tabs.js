// Host page tabs (WAI-ARIA tabs pattern). Loaded with defer on the host page only
// (hosts/detail.html). Without JS the page stays one long column of panels.
//
// Groups the page's existing sections into tabs:
//   Overview    "Needs your attention" + System + Disks
//   Metrics / Docker / Systemd / Kubernetes   that app's panel, when the host has it
// Fewer than two groups: no tabs. Each group's sections move into one role="tabpanel"; the
// tabs are buttons in a role="tablist" with a roving tabindex (Left / Right / Home / End,
// automatic activation). The selected tab is underlined by CSS from aria-selected. The last
// tab chosen for a host is remembered for this browser session, so "Check now" (which
// reloads the page) keeps it. Labels are fixed words; no host data is read or written.
(function () {
  "use strict";
  const attention = document.querySelector(".attention");
  const panels = document.querySelector(".app-panels");
  if (!attention || !panels) {
    return; // no report yet: nothing to tab between
  }

  function panel(app) {
    return panels.querySelector('section[aria-labelledby="panel-' + app + '"]');
  }

  const groups = [
    { key: "overview", label: "Overview", sections: [attention, panel("system"), panel("disks")] },
    { key: "metrics", label: "Metrics", sections: [panel("metrics")] },
    { key: "docker", label: "Docker", sections: [panel("docker")] },
    { key: "systemd", label: "Systemd", sections: [panel("systemd")] },
    { key: "kubernetes", label: "Kubernetes", sections: [panel("kubernetes")] },
  ]
    .map((group) => Object.assign(group, { sections: group.sections.filter(Boolean) }))
    .filter((group) => group.sections.length > 0);
  if (groups.length < 2) {
    return;
  }

  const STORE_KEY = "cronrack-host-tab:" + window.location.pathname;
  const list = document.createElement("div");
  list.className = "tabs";
  list.setAttribute("role", "tablist");
  list.setAttribute("aria-label", "Host sections");

  const tabs = [];
  const tabpanels = [];
  groups.forEach((group) => {
    const tab = document.createElement("button");
    tab.type = "button";
    tab.className = "tab";
    tab.id = "tab-" + group.key;
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-controls", "tabpanel-" + group.key);
    tab.textContent = group.label;
    list.appendChild(tab);
    tabs.push(tab);

    const box = document.createElement("div");
    box.className = "tabpanel";
    box.id = "tabpanel-" + group.key;
    box.setAttribute("role", "tabpanel");
    box.setAttribute("aria-labelledby", tab.id);
    box.tabIndex = 0;
    tabpanels.push(box);
  });

  // Tabs + panels go where "Needs your attention" was; the sections move into their panel.
  attention.before(list);
  let anchor = list;
  tabpanels.forEach((box, i) => {
    anchor.after(box);
    anchor = box;
    groups[i].sections.forEach((section) => box.appendChild(section));
  });
  panels.hidden = true; // now empty

  function select(index, focus) {
    tabs.forEach((tab, i) => {
      const on = i === index;
      tab.setAttribute("aria-selected", on ? "true" : "false");
      tab.tabIndex = on ? 0 : -1;
      tabpanels[i].hidden = !on;
    });
    // On a phone the strip scrolls sideways: never leave the selected tab half hidden.
    tabs[index].scrollIntoView({ inline: "nearest", block: "nearest" });
    if (focus) {
      tabs[index].focus();
    }
    try {
      window.sessionStorage.setItem(STORE_KEY, groups[index].key);
    } catch (e) {
      // storage blocked: the choice lasts for this page only
    }
  }

  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => select(i, false));
    tab.addEventListener("keydown", (event) => {
      let next = null;
      if (event.key === "ArrowRight") {
        next = (i + 1) % tabs.length;
      } else if (event.key === "ArrowLeft") {
        next = (i - 1 + tabs.length) % tabs.length;
      } else if (event.key === "Home") {
        next = 0;
      } else if (event.key === "End") {
        next = tabs.length - 1;
      }
      if (next !== null) {
        event.preventDefault();
        select(next, true);
      }
    });
  });

  let start = 0;
  try {
    const saved = window.sessionStorage.getItem(STORE_KEY);
    const found = groups.findIndex((group) => group.key === saved);
    start = found >= 0 ? found : 0;
  } catch (e) {
    start = 0;
  }
  // A time range link (#panel-metrics) always opens the Metrics tab.
  const metrics = groups.findIndex((group) => group.key === "metrics");
  if (window.location.hash === "#panel-metrics" && metrics >= 0) {
    start = metrics;
  }
  select(start, false);
  // A time range link reloads the page with #panel-metrics. The browser tried to scroll there
  // while the panel was still hidden, so do it now that the tab is open.
  if (window.location.hash === "#panel-metrics") {
    const metricsTitle = document.getElementById("panel-metrics");
    if (metricsTitle) {
      metricsTitle.scrollIntoView({ block: "center" });
    }
  }
})();
