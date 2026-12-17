// PLACEHOLDER — Apo owns the final version.
// Overview auto-refresh. Loaded with defer, on the overview page only.
//
// Every 60s while the tab is visible, and once when it becomes visible again, fetch
// /api/v1/overview.json and update, in page order: the headline and subline, Butter, the
// network strip, the problems table, the hosts table (host rows with their peek rows, then the
// cluster rows), the totals and "While you were away". "Check all" / "Check now" (actions.js)
// ask for one refresh with a "cronrack:refresh" event; this file puts a promise on
// event.detail.promise that resolves once the page shows the new data.
//
// All host data is untrusted. Everything is built from clones of the page's <template>s and
// filled with textContent / setAttribute / className only. No HTML string is ever parsed, so
// text like <script> is shown as text and can't become markup. SVG path and polyline values
// are checked to be numbers and M/L letters only before they are set. Nothing is logged.
//
// The peek (the compact expand under a host row): its key toggles aria-expanded and the
// hidden peek row (one delegated listener on the table). Peeks the visitor opened stay open
// across refreshes, and keyboard focus moves to the same control of the rebuilt row.
//
// The Welcome example (0 hosts) is rendered by the server only: when hosts appear (or all
// disappear), or the first cluster appears / the last one goes, the page reloads once so the
// server renders the right rows and links.
//
// No refresh animation: a calm overview changes its words and numbers in place.
(function () {
  "use strict";

  const OVERVIEW_URL = "/api/v1/overview.json";
  const REFRESH_EVERY_MS = 60000;
  const RELOAD_KEY = "cronrack-overview-reloaded";
  const ACTIVITY_ROWS = 10;
  const HOST_STATUSES = ["red", "yellow", "green", "offline", "waiting", "maintenance", "unknown"];
  const PROBLEM_STATUSES = ["red", "yellow", "offline"];
  const LEVELS = ["red", "yellow"];
  const NET_STATUSES = ["ok", "down", "slow", "untested"];
  const NET_LINES = ["ok", "slow", "off"];
  const NET_KINDS = ["you", "switch", "router", "box", "internet"];
  const ROLE_WORDS = { server: "k8s server", agent: "k8s worker", node: "k8s node" };
  const SPARK_PATH = /^[ML0-9., ]*$/; // metrics.sparks.spark_path: M/L, digits, dots, commas
  const TREND_POINTS = /^[0-9., ]*$/; // network.presenters._trend: "x,y x,y …"

  const rack = document.getElementById("rack");
  const clusterRack = document.getElementById("cluster-rack");
  if (!rack) {
    return;
  }

  // --- Small helpers ------------------------------------------------------------------------------

  function byId(id) {
    return document.getElementById(id);
  }

  function setText(id, value) {
    const el = byId(id);
    if (el) {
      el.textContent = value;
    }
  }

  function plural(n, word) {
    return n + " " + word + (n === 1 ? "" : "s");
  }

  function count(value) {
    return Number.isInteger(value) && value >= 0 ? value : 0;
  }

  function text(value) {
    return typeof value === "string" ? value : "";
  }

  function validId(value) {
    return Number.isInteger(value) && value > 0;
  }

  function oneOf(list, value, fallback) {
    return list.includes(value) ? value : fallback;
  }

  // One row per id, so ids built from it (aria-controls, peek ids) are never duplicated.
  function unique(rows) {
    const ids = new Set();
    return rows.filter((row) => !ids.has(row.id) && ids.add(row.id));
  }

  function objects(value) {
    return (Array.isArray(value) ? value : []).filter((item) => item && typeof item === "object");
  }

  function clone(templateId) {
    const template = byId(templateId);
    return template ? template.content.firstElementChild.cloneNode(true) : null;
  }

  // Links: only a same-site /hosts/<id>/ or /clusters/<id>/ path is accepted, so a bad value
  // can never become a javascript: or off-site link.
  function safeUrl(url, kind, id) {
    const pattern = kind === "cluster" ? /^\/clusters\/\d+\/$/ : /^\/hosts\/\d+\/$/;
    if (typeof url === "string" && pattern.test(url)) {
      return url;
    }
    return validId(id) ? "/" + (kind === "cluster" ? "clusters" : "hosts") + "/" + id + "/" : "/";
  }

  // "OK" for green, the server's label for the rest (Needs you, Heads up, Offline, …).
  function statusWord(row) {
    return row.status === "green" ? "OK" : text(row.status_label);
  }

  function setStatus(span, status, words) {
    span.className = "st st--" + status;
    span.textContent = words;
  }

  // --- Headline ---------------------------------------------------------------------------------

  function headline(data, hostCount) {
    const attention = count(data.attention_count);
    if (!hostCount) {
      return "No hosts yet";
    }
    return attention ? plural(attention, "thing") + (attention === 1 ? " needs you" : " need you") : "All good";
  }

  function renderHead(data, hostCount, clusterCount) {
    const title = byId("overview-title");
    const answer = headline(data, hostCount);
    if (title && title.textContent !== answer) {
      setText("host-announce", answer); // once, politely: only when the answer changed
    }
    setText("overview-title", answer);
    let sub = plural(hostCount, "host");
    if (clusterCount) {
      sub += " · " + plural(clusterCount, "cluster");
    }
    if (hostCount) {
      sub += " · " + count(data.hosts_online) + " online · updated " + text(data.updated_human);
    }
    setText("overview-sub", sub);
  }

  // --- Network strip ------------------------------------------------------------------------------

  function netLine(point) {
    const li = document.createElement("li");
    li.className = "net-ln net-ln--" + oneOf(NET_LINES, point.line, "off");
    li.setAttribute("aria-hidden", "true");
    return li;
  }

  function fillNetPoint(li, point) {
    li.className = "net-pt net-pt--" + oneOf(NET_STATUSES, point.status, "untested");
    li.querySelector(".net-pt__label").textContent = text(point.name);
    li.querySelector(".net-pt__word").textContent = ": " + text(point.word);
  }

  function buildNetPoint(point) {
    const li = clone("net-point-template");
    const kind = oneOf(NET_KINDS, point.kind, "internet");
    li.setAttribute("data-kind", kind);
    const icons = byId("net-icons");
    const icon = icons && icons.content.querySelector('[data-kind="' + kind + '"] svg');
    if (icon) {
      li.querySelector(".net-pt__icon").replaceChildren(icon.cloneNode(true));
    }
    fillNetPoint(li, point);
    return li;
  }

  function renderNetwork(net) {
    let strip = byId("net-strip");
    if (!net || typeof net !== "object") {
      if (strip) {
        strip.remove();
      }
      return;
    }
    if (!strip) {
      strip = clone("net-strip-template");
      if (!strip) {
        return;
      }
      byId("net-strip-template").before(strip);
    }
    const status = byId("net-status");
    const before = status.textContent;
    const now = text(net.text);
    status.textContent = now;
    status.className = "net-strip__status";
    if (LEVELS.includes(net.status)) {
      status.classList.add("is-" + net.status);
    }
    byId("net-more").setAttribute("href", "/network/"); // a fixed path, never from data

    const chain = byId("net-chain");
    const points = objects(net.points);
    const shown = Array.from(chain.querySelectorAll(".net-pt"));
    const same =
      shown.length === points.length &&
      shown.every((li, i) => li.getAttribute("data-kind") === oneOf(NET_KINDS, points[i].kind, "internet"));
    if (same) {
      shown.forEach((li, i) => fillNetPoint(li, points[i]));
      Array.from(chain.querySelectorAll(".net-ln")).forEach((line, i) => {
        const next = points[i + 1];
        line.className = "net-ln net-ln--" + oneOf(NET_LINES, next && next.line, "off");
      });
    } else {
      const items = [];
      points.forEach((point, i) => {
        if (i) {
          items.push(netLine(point));
        }
        items.push(buildNetPoint(point));
      });
      chain.replaceChildren(...items);
    }

    const trend = net.trend && typeof net.trend === "object" ? net.trend : {};
    const line = text(trend.line);
    byId("net-trend-line").setAttribute("points", TREND_POINTS.test(line) ? line : "");
    setText("net-latency", text(net.latency) || "—");
    setText("net-dns", text(net.dns) || "—");
    setText("net-loss", text(net.loss) || "—");

    if (before && before !== now) {
      setText("net-announce", now); // once: only when the state changed
    }
  }

  // --- Problems table ------------------------------------------------------------------------------

  function buildProblem(problem) {
    const tr = clone("problem-row-template");
    const status = oneOf(PROBLEM_STATUSES, problem.status, "yellow");
    tr.classList.add("prob--" + status);
    setStatus(tr.querySelector(".prob__sev .st"), status, text(problem.status_label));
    const link = tr.querySelector(".prob__link");
    link.textContent = text(problem.name);
    if (problem.kind === "network") {
      link.setAttribute("href", "/network/");
    } else {
      link.setAttribute("href", safeUrl(problem.url, problem.kind === "cluster" ? "cluster" : "host", null));
    }
    tr.querySelector(".prob__text").textContent = text(problem.text);
    tr.querySelector(".prob__since").textContent = text(problem.since);
    return tr;
  }

  function renderProblems(rows) {
    const box = byId("problems");
    const body = byId("problems-body");
    if (!box || !body) {
      return;
    }
    replaceKeepingFocus(body, rows.map(buildProblem), problemKey);
    box.hidden = rows.length === 0;
  }

  function problemKey(tr) {
    const link = tr.querySelector(".prob__link");
    return link ? link.getAttribute("href") + "|" + tr.querySelector(".prob__text").textContent : "";
  }

  // --- Hosts table ----------------------------------------------------------------------------------

  function meterFor(row, key) {
    const m = row.meter_by_key && typeof row.meter_by_key === "object" ? row.meter_by_key[key] : null;
    return m && typeof m === "object" && Number.isFinite(m.percent) ? m : null;
  }

  function percent(m) {
    return Math.min(100, Math.max(0, Math.round(m.percent)));
  }

  function fillNumber(span, m) {
    span.className = span.className.replace(/\s?is-(red|yellow)/g, "");
    span.textContent = m ? percent(m) + "%" : "–";
    if (m && LEVELS.includes(m.level)) {
      span.classList.add("is-" + m.level);
    }
  }

  function fillMeter(tr, key, m) {
    const bar = tr.querySelector(".hrow__" + key + "-meter");
    bar.setAttribute("value", m ? String(percent(m)) : "0");
    bar.hidden = !m; // not reported: the dash alone, no empty bar
    bar.classList.toggle("meter--red", !!m && m.level === "red");
    bar.classList.toggle("meter--amber", !!m && m.level === "yellow");
    fillNumber(tr.querySelector(".hrow__" + key), m);
  }

  function fillHostCells(tr, host) {
    const status = oneOf(HOST_STATUSES, host.status, "unknown");
    tr.className = "hrow hrow--" + status;
    tr.setAttribute("data-unit", "host");
    tr.setAttribute("data-id", String(host.id));
    const link = tr.querySelector(".hrow__link");
    link.textContent = text(host.name);
    link.setAttribute("href", safeUrl(host.url, "host", host.id));
    tr.querySelector(".hrow__role").textContent = ROLE_WORDS[text(host.k8s_role)] || "";
    setStatus(tr.querySelector(".hrow__status .st"), status, statusWord(host));

    const cpu = meterFor(host, "cpu");
    const spark = tr.querySelector(".spark");
    const d = text(host.cpu_spark);
    spark.querySelector("path").setAttribute("d", SPARK_PATH.test(d) ? d : "");
    spark.setAttribute("class", "spark" + (cpu && LEVELS.includes(cpu.level) ? " spark--" + cpu.level : ""));
    fillNumber(tr.querySelector(".hrow__cpu"), cpu);
    fillMeter(tr, "ram", meterFor(host, "ram"));
    fillMeter(tr, "disk", meterFor(host, "disk"));

    const updates = tr.querySelector(".hrow__updates");
    const u = host.updates && typeof host.updates === "object" ? host.updates : null;
    if (u) {
      const security = count(u.security);
      const parts = [String(count(u.total))];
      if (security) {
        const red = document.createElement("span");
        red.className = "is-red";
        red.textContent = "(" + security + " security)";
        parts.push(" ", red);
      }
      updates.replaceChildren(...parts);
    } else {
      updates.textContent = "–";
    }

    const containers = tr.querySelector(".hrow__containers");
    const c = host.containers && typeof host.containers === "object" ? host.containers : null;
    const failing = c ? count(c.failing) : 0;
    containers.classList.toggle("is-red", failing > 0);
    containers.textContent = c ? count(c.running) + (failing ? " · " + failing + " failing" : "") : "–";
    tr.querySelector(".hrow__seen").textContent = text(host.last_seen_human);
  }

  function peekNote(host) {
    if (host.status === "offline") {
      return "No report since " + text(host.last_seen_human) + ".";
    }
    if (host.status === "waiting") {
      return "Waiting for the first report.";
    }
    return "No issues. Every check passed.";
  }

  function fillPeek(peek, host) {
    const id = host.id;
    peek.id = "more-host-" + id;
    const issues = objects(host.issues);
    const list = peek.querySelector(".peek__issues");
    const note = peek.querySelector(".peek__note");
    if (issues.length) {
      list.replaceChildren(
        ...issues.map((issue) => {
          const li = document.createElement("li");
          li.className = "peek__issue";
          li.textContent = text(issue.text);
          return li;
        })
      );
      note.remove();
    } else {
      list.remove();
      note.textContent = peekNote(host);
    }

    const facts = peek.querySelector(".peek__facts");
    const seenFact = facts.querySelector(".peek__seen").parentElement;
    objects(host.meters)
      .filter((m) => Number.isFinite(m.percent))
      .forEach((m) => {
        const div = document.createElement("div");
        div.className = "peek__fact peek__fact--metric";
        const dt = document.createElement("dt");
        dt.textContent = text(m.label);
        const dd = document.createElement("dd");
        dd.textContent = percent(m) + "%";
        div.append(dt, dd);
        facts.insertBefore(div, seenFact);
      });
    peek.querySelector(".peek__seen").textContent = text(host.last_seen_human);

    const offline = host.status === "offline";
    const form = peek.querySelector(".peek__check");
    const off = peek.querySelector(".peek__check-off");
    const offNote = peek.querySelector(".peek__off-note");
    if (offline) {
      form.remove();
      offNote.id = "peek-off-" + id;
      off.setAttribute("aria-describedby", offNote.id);
    } else {
      off.remove();
      offNote.remove();
      form.setAttribute("action", "/hosts/" + id + "/collect/");
      form.setAttribute("data-status-url", "/api/v1/hosts/" + id + "/status.json");
    }
    peek.querySelector(".peek__open").setAttribute("href", safeUrl(host.url, "host", id));
  }

  // A host's two rows: [row, peek].
  function buildHost(host) {
    const holder = byId("host-row-template");
    const rows = Array.from(holder.content.children, (el) => el.cloneNode(true));
    const tr = rows.find((el) => el.classList.contains("hrow"));
    const peek = rows.find((el) => el.classList.contains("peek"));
    fillHostCells(tr, host);
    fillPeek(peek, host);
    const key = tr.querySelector(".peek-key");
    key.setAttribute("aria-controls", peek.id);
    key.setAttribute("aria-label", "More about " + text(host.name));
    return [tr, peek];
  }

  function buildCluster(cluster) {
    const tr = clone("cluster-row-template");
    const status = oneOf(HOST_STATUSES, cluster.status, "unknown");
    tr.className = "hrow crow hrow--" + status;
    tr.setAttribute("data-unit", "cluster");
    tr.setAttribute("data-id", String(cluster.id));
    const link = tr.querySelector(".hrow__link");
    link.textContent = text(cluster.name);
    link.setAttribute("href", safeUrl(cluster.url, "cluster", cluster.id));
    setStatus(tr.querySelector(".hrow__status .st"), status, statusWord(cluster));
    const nodes = cluster.nodes && typeof cluster.nodes === "object" ? cluster.nodes : {};
    const pods = count(cluster.problem_pods);
    tr.querySelector(".crow__facts").textContent =
      count(nodes.ready) + "/" + count(nodes.total) + " nodes ready · " + plural(pods, "problem pod");
    tr.querySelector(".crow__version").textContent = text(cluster.version);
    tr.querySelector(".crow__seen").textContent = text(cluster.last_seen_human);
    return tr;
  }

  // --- The peek ---------------------------------------------------------------------------------

  function setPeek(key, open) {
    const peek = byId(key.getAttribute("aria-controls") || "");
    if (!peek || !peek.classList.contains("peek")) {
      return;
    }
    key.setAttribute("aria-expanded", open ? "true" : "false");
    peek.hidden = !open;
    const row = key.closest("tr");
    if (row) {
      row.classList.toggle("is-open", open);
    }
  }

  rack.addEventListener("click", (event) => {
    const key = event.target.closest(".peek-key");
    if (key && rack.contains(key)) {
      setPeek(key, key.getAttribute("aria-expanded") !== "true");
    }
  });

  // Escape inside an open peek closes it and returns focus to its key.
  rack.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") {
      return;
    }
    let peek = event.target.closest("tr.peek");
    if (!peek && event.target.classList.contains("peek-key")) {
      peek = byId(event.target.getAttribute("aria-controls") || "");
    }
    const key = peek && rack.querySelector('.peek-key[aria-controls="' + peek.id + '"]');
    if (key && !peek.hidden) {
      setPeek(key, false);
      key.focus();
    }
  });

  function openPeeks() {
    return new Set(
      Array.from(rack.querySelectorAll('.peek-key[aria-expanded="true"]'), (key) => key.getAttribute("aria-controls"))
    );
  }

  function reopen(rows, keys) {
    rows.forEach((tr) => {
      const key = tr.querySelector && tr.querySelector(".peek-key");
      if (key && keys.has(key.getAttribute("aria-controls"))) {
        const peek = rows.find((el) => el.id === key.getAttribute("aria-controls"));
        key.setAttribute("aria-expanded", "true");
        tr.classList.add("is-open");
        if (peek) {
          peek.hidden = false;
        }
      }
    });
  }

  // --- Totals and activity ------------------------------------------------------------------------

  function renderTotals(totals) {
    const t = totals && typeof totals === "object" ? totals : {};
    setText("total-updates", String(count(t.updates)));
    setText("total-containers", String(count(t.containers_running)));
    const security = byId("total-security");
    if (security) {
      security.textContent = count(t.security) + " security";
      security.hidden = count(t.security) === 0;
    }
  }

  function buildActivity(entry) {
    const li = clone("activity-row-template");
    li.querySelector(".activity__time").textContent = text(entry.time_human);
    li.querySelector(".activity__text").textContent = text(entry.text);
    return li;
  }

  function renderActivity(rows) {
    const list = byId("away-list");
    if (!list) {
      return;
    }
    list.replaceChildren(...rows);
    const empty = byId("away-empty");
    if (empty) {
      empty.hidden = rows.length > 0;
    }
  }

  // --- Keeping focus across a rebuild ---------------------------------------------------------------

  // The row key: "host:3" for a host row or its peek, "cluster:2" for a cluster row.
  function rowKey(tr) {
    if (tr.classList.contains("peek")) {
      return "peek:" + tr.id;
    }
    return tr.getAttribute("data-unit") + ":" + tr.getAttribute("data-id");
  }

  // Replace a body's rows; if one held keyboard focus, focus the same control (by its
  // position among the row's links and buttons) in the rebuilt row with the same key.
  function replaceKeepingFocus(body, rows, keyOf) {
    const focused = document.activeElement;
    const old = focused && body.contains(focused) ? focused.closest("tr") : null;
    let index = -1;
    let key = null;
    if (old) {
      key = keyOf(old);
      index = Array.from(old.querySelectorAll("a, button")).indexOf(focused);
    }
    body.replaceChildren(...rows);
    if (key !== null && index >= 0) {
      const again = rows.find((tr) => keyOf(tr) === key);
      const control = again && again.querySelectorAll("a, button")[index];
      if (control) {
        control.focus({ preventScroll: true });
      }
    }
  }

  // --- Reload rules ---------------------------------------------------------------------------------

  // Reload at most once in a row: if the page still disagrees after reloading (e.g. the
  // dev preview, which always shows sample data), stay on it instead of reloading again.
  function reloadOnce() {
    try {
      if (window.sessionStorage.getItem(RELOAD_KEY)) {
        return;
      }
      window.sessionStorage.setItem(RELOAD_KEY, "1");
    } catch (e) {
      return; // storage blocked: never risk a reload loop
    }
    window.location.reload(); // the same fixed page
  }

  function clearReloadMark() {
    try {
      window.sessionStorage.removeItem(RELOAD_KEY);
    } catch (e) {
      // storage blocked: nothing to clear
    }
  }

  function showFailed(on) {
    const line = byId("refresh-failed");
    if (line) {
      line.hidden = !on;
    }
  }

  // Butter the Cat (components/butter.html): show the mood from the JSON. Only the four
  // server moods are accepted; anything else is "on_call". A failed refresh passes
  // "offline" itself (worried). Never asleep unless the server said so.
  const BUTTER_MOODS = ["asleep", "awake", "on_call", "alarmed"];
  function setButter(mood, offline) {
    const img = byId("butter");
    const moods = byId("butter-moods");
    if (!img || !moods) {
      return;
    }
    const known = offline ? "offline" : BUTTER_MOODS.includes(mood) ? mood : "on_call";
    const choice =
      moods.querySelector('[data-mood="' + known + '"]') || moods.querySelector('[data-mood="on_call"]');
    if (!choice || img.dataset.mood === choice.dataset.mood) {
      return;
    }
    img.src = choice.dataset.src;
    img.alt = choice.dataset.alt;
    img.dataset.mood = choice.dataset.mood;
  }

  // --- The refresh ----------------------------------------------------------------------------------

  let running = null; // the refresh in progress

  async function load() {
    const response = await fetch(OVERVIEW_URL, {
      credentials: "same-origin",
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    // A logged-out session gets the login page (HTML), which is not an overview.
    const data = response.ok ? await response.json() : null;
    if (!data || !Array.isArray(data.hosts)) {
      throw new Error("bad response");
    }
    // sound.js listens: a soft tone when a new "needs you" issue shows up (if turned on).
    document.dispatchEvent(new CustomEvent("cronrack:overview-data", { detail: data }));
    return data;
  }

  async function update() {
    let data;
    try {
      data = await load();
    } catch (e) {
      showFailed(true); // keep the current content, try again on the next tick
      setButter(null, true);
      return;
    }
    showFailed(false);

    const showsWelcome = rack.querySelector(".ov-welcome") !== null;
    const hosts = unique(objects(data.hosts).filter((h) => validId(h.id)));
    const clusters = unique(objects(data.clusters).filter((c) => validId(c.id)));
    const clustersShown = clusterRack !== null && clusterRack.querySelector("tr.crow") !== null;
    if (showsWelcome !== (hosts.length === 0) || clustersShown !== (clusters.length > 0)) {
      // The Welcome row shows but hosts exist (or the other way round), or the clusters
      // link should appear or go: the server renders those. If the reload was already
      // tried, keep the page as it is rather than show a mix.
      reloadOnce();
      return;
    }
    clearReloadMark();

    renderHead(data, hosts.length, clusters.length);
    setButter(data.butter && data.butter.mood); // with the headline, never ahead of it
    renderNetwork(data.network);
    renderProblems(objects(data.problems));
    if (!showsWelcome) {
      const keep = openPeeks();
      // A "Check now" still running (actions.js) keeps its key disabled in the new row.
      const busy = new Set(
        Array.from(rack.querySelectorAll(".peek__check button[disabled]"), (b) => b.closest("tr.peek").id)
      );
      const rows = hosts.flatMap(buildHost);
      reopen(rows, keep);
      rows.forEach((tr) => {
        const button = busy.has(tr.id) && tr.querySelector(".peek__check button[type=submit]");
        if (button) {
          button.disabled = true;
        }
      });
      replaceKeepingFocus(rack, rows, rowKey);
    }
    if (clusterRack) {
      const head = clusterRack.querySelector("tr.crow-head");
      const rows = clusters.map(buildCluster);
      replaceKeepingFocus(clusterRack, head ? [head, ...rows] : rows, rowKey);
    }
    renderTotals(data.totals);
    renderActivity(objects(data.activity).slice(0, ACTIVITY_ROWS).map(buildActivity));
  }

  // One refresh at a time: a request while one runs gets the running one's promise.
  function refresh() {
    if (!running) {
      running = update().finally(() => {
        running = null;
      });
    }
    return running;
  }

  let timer = null;

  function start() {
    window.clearInterval(timer);
    timer = window.setInterval(refresh, REFRESH_EVERY_MS);
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      refresh();
      start();
    } else {
      window.clearInterval(timer);
      timer = null;
    }
  });

  // actions.js asks for a refresh after "Check all" / "Check now". preventDefault() tells it
  // the event was handled (so it doesn't reload the page); detail.promise resolves once the
  // page shows the new data.
  document.addEventListener("cronrack:refresh", (event) => {
    event.preventDefault();
    const promise = refresh();
    if (event.detail && typeof event.detail === "object") {
      event.detail.promise = promise;
    }
  });

  if (document.visibilityState === "visible") {
    start();
  }
})();
