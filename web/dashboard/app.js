// The frame around every page: the menu, the top bar, number formats, and the data, which arrives by itself.
import { bot } from "./bots.js";

/** [api name, file, menu name, group, icon, what the page is for] */
const PAGES = [
  ["overview", "index.html", "Home", "Today", "M3 11l9-7 9 7v9h-6v-6H9v6H3z", "What needs you, how the money is doing, and what your company reports."],
  ["approvals", "approvals.html", "Approvals", "Today", "M4 12l5 5L20 6", "Trades, changes and posts that wait for your yes or no."],
  ["trades", "trades.html", "Trades", "Money", "M7 3v4M7 15v6M5 7h4v8H5zM17 3v6M17 17v4M15 9h4v8h-4z", "Every trade from the plan to the sale, with its stop, its target and what it earned."],
  ["risk", "risk.html", "Risk", "Money", "M12 3l8 3v6c0 5-4 8-8 9-4-1-8-4-8-9V6z", "How close the desk is to each limit, and every time trading was halted."],
  ["research", "research.html", "Research", "Ideas", "M10.5 4a6.5 6.5 0 100 13 6.5 6.5 0 000-13zM15.5 15.5L21 21", "The whole market scan, what stands out in it, and the team's ideas for and against."],
  ["runs", "runs.html", "Decisions", "Ideas", "M5 5h5v5H5zM14 14h5v5h-5zM10 7.5h6.5V14", "Every trading cycle, step by step: what the agents said and what the code decided."],
  ["models", "models.html", "Models", "Ideas", "M12 4v5M6 19l5-9M18 19l-5-9M12 4a2 2 0 100 .1zM5 20a2 2 0 100 .1zM19 20a2 2 0 100 .1z", "The prediction models, and how each did in its exams."],
  ["simulation", "simulation.html", "Simulation", "Ideas", "M4 19V5M4 19h16M7 15l4-5 3 3 5-7M19 6v4M19 6h-4", "Pretend money on real prices: the agents, the models, an index fund and pure luck, side by side."],
  ["agents", "agents.html", "Company", "Company", "M8 11a3 3 0 100-6 3 3 0 000 6zM2.5 20c0-4 2.5-6 5.5-6s5.5 2 5.5 6M16 11a2.5 2.5 0 100-5M16.5 14c3 0 5 2 5 5", "Who works here, who reports to whom, and what each of them reported."],
  ["community", "community.html", "Community", "Company", "M4 5h16v11H10l-5 4v-4H4z", "Draft posts, and what other traders say and do."],
  ["operations", "operations.html", "Systems", "Company", "M12 9a3 3 0 100 6 3 3 0 000-6zM12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1", "Whether everything is running, and what the tech team did."],
  ["security", "security.html", "Security", "Company", "M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 017 0v3", "What the security team found, who came to the door, and what each rank may see."],
];
const PAUSE = 1000; // between two questions, however fast the answers come
const RETRY = 4000;

// --- making elements ---------------------------------------------------------

const SVG = "http://www.w3.org/2000/svg";

function listen(node, type, act) {
  if (!node.acts) node.acts = {};
  if (!node.acts[type]) node.addEventListener(type, (event) => node.acts[type]?.(event));
  node.acts[type] = act;
}

function fill(node, options, children) {
  const { text, ...rest } = options;
  for (const [name, value] of Object.entries(rest)) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) listen(node, name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : value);
  }
  if (text !== undefined && text !== null) node.textContent = text;
  node.append(...children.flat(3).filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

/** Make an element. Text always goes in as text, never as HTML, because some of it was written by outsiders. */
export const el = (tag, options = {}, ...children) => fill(document.createElement(tag), options, children);
export const svg = (tag, options = {}, ...children) => fill(document.createElementNS(SVG, tag), options, children);
export const icon = (path) => svg("svg", { class: "icon", viewBox: "0 0 24 24", "aria-hidden": "true" }, svg("path", { d: path }));

/** A box that keeps its drawing until `what` is different. */
export function keep(node, what) {
  node.what = JSON.stringify(what);
  return node;
}

/**
 * Turn the old tree into the new one and touch only what is different, so that a hover, a scroll position or
 * the keyboard's place survives a price that moves. A figure in [data-ticks] lights up when it changes.
 */
function morph(old, fresh) {
  if (old.nodeType !== fresh.nodeType || old.nodeName !== fresh.nodeName || old.what !== fresh.what
    || old.getAttribute?.("data-key") !== fresh.getAttribute?.("data-key")) {
    old.replaceWith(fresh);
    return;
  }
  if (old.nodeType === Node.TEXT_NODE) {
    if (old.data === fresh.data) return;
    old.data = fresh.data;
    const box = old.parentElement?.closest("[data-ticks]");
    if (box) {
      box.classList.remove("ticked");
      requestAnimationFrame(() => box.classList.add("ticked"));
    }
    return;
  }
  if (old.what !== undefined) return;
  for (const { name } of [...old.attributes]) if (!fresh.hasAttribute(name)) old.removeAttribute(name);
  for (const { name, value } of [...fresh.attributes]) if (old.getAttribute(name) !== value) old.setAttribute(name, value);
  for (const [type, act] of Object.entries(fresh.acts ?? {})) listen(old, type, act);
  for (const type of Object.keys(old.acts ?? {})) if (!fresh.acts?.[type]) delete old.acts[type];
  morphChildren(old, [...fresh.childNodes]);
}
function morphChildren(old, fresh) {
  const before = [...old.childNodes];
  fresh.forEach((node, i) => (before[i] ? morph(before[i], node) : old.append(node)));
  before.slice(fresh.length).forEach((node) => node.remove());
}
export const redraw = (box, ...children) => morphChildren(box, children.flat(3).filter(Boolean));

// --- numbers and times -------------------------------------------------------

let currency = "INR";
const locale = () => (currency === "INR" ? "en-IN" : "en-US");

/** ₹1,00,000 in India, $100,000 in the US. Paise are shown only when asked for. */
export function money(value, digits = 0) {
  const style = { style: "currency", currency, minimumFractionDigits: digits, maximumFractionDigits: digits };
  return new Intl.NumberFormat(locale(), style).format(Number(value));
}
export const signed = (value, digits = 0) =>
  (Number(value) > 0 ? "+" : "") + money(Number(value) === 0 ? 0 : value, digits);
export const percent = (value, digits = 2) => `${Number(value) > 0 ? "+" : ""}${Number(value).toFixed(digits)}%`;
export const price = (value) =>
  new Intl.NumberFormat(locale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(Number(value));
export const direction = (value) => (Number(value) > 0 ? "up" : Number(value) < 0 ? "down" : "");
export const many = (n, one, more = `${one}s`) => `${n} ${n === 1 ? one : more}`;

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
/** "24 Dec, 17:05", in the market's own time, which is what the server sends. */
export function when(moment, withTime = true) {
  if (!moment) return "never";
  const day = `${Number(moment.slice(8, 10))} ${MONTHS[Number(moment.slice(5, 7)) - 1]}`;
  return withTime && moment.length > 10 ? `${day}, ${moment.slice(11, 16)}` : day;
}
export function took(seconds) {
  if (seconds === null || seconds === undefined) return "";
  return seconds < 90 ? `${Math.round(seconds)} s` : `${Math.round(seconds / 60)} min`;
}
export const nice = (role) => {
  const words = role.replaceAll("-", " ").replace(/^(ceo|cio|cro|qa|ml)\b/, (short) => short.toUpperCase());
  return words[0].toUpperCase() + words.slice(1);
};

// --- building blocks ---------------------------------------------------------

export const tag = (text, tone) => el("span", { class: "tag", "data-tone": tone, text });
export const chip = (text, tone) => el("span", { class: "chip", "data-tone": tone, text });
export const stock = (row) =>
  el("span", {}, el("b", { text: row.symbol }), row.made_up ? el("span", { class: "made-up", text: "made up" }) : null);
export const quiet = (text) => el("p", { class: "quiet", text });
export const STATES = {
  needs_you: ["needs you", "critical"], look: ["worth a look", "warning"], working: ["working", "active"],
  fine: ["all fine", "good"], idle: ["nothing to do", null],
};

/** A card, `size` of 12 columns wide. A very wide screen has 24 columns, so twice as many fit beside each other. */
export function card(title, note, ...content) {
  const heading = title ? el("header", {}, el("h2", { text: title }), note ? el("p", { text: note }) : null) : null;
  return el("section", { class: "card" }, heading, ...content);
}
export function sized(size, node, more = {}) {
  node.setAttribute("data-size", size);
  for (const [name, value] of Object.entries(more)) if (value) node.setAttribute(name, value === true ? "" : value);
  return node;
}
/** Several cards on top of each other in one place of the board. */
export const pile = (size, ...cards) => {
  const real = cards.flat().filter(Boolean);
  for (const one of real) one.removeAttribute("data-size");
  return real.length ? sized(size, el("div", { class: "pile" }, real)) : null;
};
export const board = (...cards) => el("div", { class: "board" }, cards);

/** An empty place says what will be here and how to get it. */
export const empty = (role, title, text, command) =>
  el("div", { class: "empty" }, bot(role, "idle"),
    el("div", {}, el("b", { text: title }), el("p", { class: "quiet", text }),
      command ? el("p", {}, el("code", { text: command })) : null));

/** Big figures side by side: [[name, value, tone, small print]]. */
export const figures = (rows) =>
  el("dl", { class: "figures" }, rows.filter(Boolean).map(([name, value, tone, note]) =>
    el("div", { class: "figure" }, el("dt", { text: name }),
      el("dd", { class: tone || null, "data-ticks": true }, value instanceof Node ? value : String(value)),
      note ? el("dd", { class: "note", text: note }) : null)));

/** columns: [heading, row => node or text, is it a number]. */
export function table(rows, columns, nothing) {
  if (!rows.length) return quiet(nothing);
  const head = el("tr", {}, columns.map(([name, , number]) => el("th", { class: number && "number", text: name })));
  const body = rows.map((row) =>
    el("tr", {}, columns.map(([, cell, number, wide]) => {
      const content = cell(row);
      const box = el("td", { class: number ? "number" : wide && "wide" });
      box.append(content instanceof Node ? content : String(content ?? ""));
      return box;
    })));
  return el("div", { class: "scroll" }, el("table", {}, el("thead", {}, head), el("tbody", {}, body)));
}

// --- the frame ---------------------------------------------------------------

const drawers = {};
const memory = new Map(); // the last answer for each page, so that going back is instant
let here = null;
let eyes = null; // whose rank to look with
let turn = 0;
let ask = null;
let desk = null;
let offset = 0; // between this computer's clock and the market's

const file = () => location.pathname.split("/").pop() || "index.html";
const pageOf = (name) => PAGES.find((p) => p[0] === name);
export const link = (name, hash = "") => `${pageOf(name)[1]}${eyes ? `?as=${eyes}` : ""}${hash}`;
const visible = () => new Promise((done) => {
  if (!document.hidden) return done();
  document.addEventListener("visibilitychange", done, { once: true });
});
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

/** A page's module hands over how to draw it. */
export function show(name, draw) {
  drawers[name] = draw;
}

/** Another question to the server, with the same eyes. */
export async function read(path, signal) {
  const [address, query] = path.split("?");
  const params = new URLSearchParams(query);
  if (eyes) params.set("as", eyes);
  const text = params.toString();
  const reply = await fetch(`/api/${address}${text ? `?${text}` : ""}`, { signal, headers: { accept: "application/json" } });
  const data = await reply.json();
  if (!reply.ok) throw Object.assign(new Error(data.error), { locked: data.locked, status: reply.status });
  return data;
}

function menu() {
  const allowed = desk?.viewer.pages ?? [];
  let group = "";
  const items = PAGES.filter(([name]) => allowed.includes(name) || name === here).flatMap(([name, , label, part, path]) => {
    const waits = name === "approvals" && desk?.waiting ? el("span", { class: "count", text: desk.waiting }) : null;
    const item = el("a", { href: link(name), "data-page": name, "aria-current": name === here && "page" },
      el("span", { class: "tile" }, icon(path)), el("span", { text: label }), waits);
    const head = part === group ? [] : [el("p", { class: "group", text: part })];
    group = part;
    return [...head, item];
  });
  return [el("a", { class: "brand", href: link("overview"), "aria-label": "QTrader, home" }, bot("ceo", "fine"), el("span", { text: "QTrader" })), el("nav", { "aria-label": "Pages" }, items)];
}

const clock = () => new Date(Date.now() + offset);
/** "opens in 2 d 4 h", from the market's own calendar. */
function until(moment) {
  const minutes = Math.max(0, Math.round((new Date(moment) - clock()) / 60000));
  const [d, h, m] = [Math.floor(minutes / 1440), Math.floor((minutes % 1440) / 60), minutes % 60];
  return d ? `${d} d ${h} h` : h ? `${h} h ${m} min` : `${m} min`;
}

function lookAs(viewer) {
  if (!viewer.may_look_as.length) return null;
  const own = viewer.signed_in_as;
  const choice = el("select", { "aria-label": "See the site as", onchange: (event) => {
    const role = event.target.value;
    eyes = role === own ? null : role;
    go(here, "", true);
  } }, [own, ...viewer.may_look_as].map((role) =>
    el("option", { value: role, selected: role === viewer.role, text: role === own ? "Your own view" : `As ${nice(role)}` })));
  choice.value = viewer.role;
  return choice;
}

function bar() {
  const [, , label, , , about] = pageOf(here);
  const title = el("div", { class: "title" }, el("h1", { text: label }), el("p", { class: "quiet", text: about }));
  if (!desk) return [title];
  const open = desk.session === "regular";
  const { viewer } = desk;
  return [title, el("div", { class: "status" },
    el("span", { class: "pill", "data-tone": open ? "good" : null }, el("b", { text: `${desk.market} ${open ? "is open" : desk.session}` }),
      open ? null : el("span", { text: `opens in ${until(desk.next_open)}` })),
    el("span", { class: "pill", "data-tone": desk.watch_running ? "good" : "warning" }, el("b", { text: desk.watch_running ? "Watch running" : "Watch off" })),
    el("span", { class: "pill", "data-tone": "paper" }, el("b", { text: "Paper money" })),
    el("span", { class: "me" }, viewer.role === "you" ? null : bot(viewer.role, "fine"),
      el("span", {}, el("b", { text: viewer.role === "you" ? "You" : nice(viewer.role) }), el("span", { class: "quiet small", text: `rank ${viewer.rank}` })),
      lookAs(viewer)))];
}

function notices() {
  const found = desk.halts.map((reason) =>
    el("p", { class: "notice", "data-level": "critical" }, el("b", { text: "Trading is halted." }), reason));
  if (!desk.watch_running) {
    found.push(el("p", { class: "notice" }, el("b", { text: "The watch is not running." }),
      "Nothing sends orders or guards stops. Start it with: uv run python -m qtrader watch"));
  }
  if (desk.viewer.role !== desk.viewer.signed_in_as) {
    found.push(el("p", { class: "notice", "data-level": "eyes" }, el("b", { text: `You see what the ${nice(desk.viewer.role)} sees.` }),
      "The server leaves out the rest, exactly as it would for them. ",
      el("button", { class: "button", type: "button", text: "Back to your own view", onclick: () => { eyes = null; go(here, "", true); } })));
  }
  return found;
}

function paint(data) {
  desk = data.desk;
  currency = desk.currency;
  redraw(document.querySelector(".side"), menu());
  redraw(document.querySelector(".bar"), bar());
  document.title = `${desk.waiting ? `(${desk.waiting}) ` : ""}${pageOf(here)[2]}, QTrader`;
  const main = document.querySelector("main");
  main.removeAttribute("data-old");
  main.setAttribute("data-page", here);
  redraw(main, notices(), drawers[here](data.page, desk));
}

function trouble(error, mine) {
  const main = document.querySelector("main");
  const above = error.status === 403;
  if (!above) main.setAttribute("data-old", "");
  if (above || !memory.has(mine)) {
    redraw(document.querySelector(".bar"), bar());
    redraw(main, el("div", { class: "empty" }, bot("security-engineer", "look"),
      el("div", {}, el("b", { text: error.locked ? "You are signed out." : above ? "This is above your rank." : "No answer." }),
        quiet(error.message), eyes ? el("button", { class: "button", type: "button", text: "Back to your own view", onclick: () => { eyes = null; go("overview", "", true); } }) : null)));
  }
}

/** Follow one page. The server answers as soon as something is new, and this asks again at once. */
async function follow() {
  const mine = ++turn;
  const name = here;
  const slot = `${name}?${eyes ?? ""}`;
  ask?.abort();
  ask = new AbortController();
  const { signal } = ask;
  const known = memory.get(slot);
  if (known && drawers[name]) paint(known);
  if (!drawers[name]) await import(`./${name}.js`);
  let tag = known?.tag;
  while (mine === turn) {
    await visible();
    const began = performance.now();
    let rest = PAUSE;
    try {
      const data = await read(name + (tag ? `?seen=${tag}` : ""), signal);
      if (mine !== turn) return;
      if (!data.same) {
        const mark = data.tag ?? JSON.stringify(data.page);
        const now = new Date(data.desk.now) - Date.now();
        if (Number.isFinite(now)) offset = now;
        if (mark !== memory.get(slot)?.mark) {
          memory.set(slot, { ...data, mark });
          paint(data);
        }
        tag = data.tag;
      }
      document.querySelector("main").removeAttribute("data-old");
    } catch (error) {
      if (mine !== turn || error.name === "AbortError") return;
      if (error.status !== 403) console.error(error);
      trouble(error, slot);
      if (error.status === 403) return;
      tag = undefined;
      memory.delete(slot);
      rest = RETRY;
    }
    await sleep(Math.max(rest - (performance.now() - began), 0));
  }
}

function go(name, hash = "", stay = false) {
  const address = link(name, hash);
  history[stay ? "replaceState" : "pushState"](null, "", address);
  arrive();
  if (!stay) scrollTo(0, 0);
}
function arrive() {
  eyes = new URLSearchParams(location.search).get("as");
  here = PAGES.find((p) => p[1] === file())?.[0] ?? "overview";
  redraw(document.querySelector(".side"), menu());
  redraw(document.querySelector(".bar"), bar());
  follow();
}

function start() {
  document.body.replaceChildren(
    el("aside", { class: "side" }),
    el("div", { class: "stage" }, el("header", { class: "bar" }), el("main", { "aria-live": "off" })));
  addEventListener("popstate", arrive);
  // A link to another page of this site changes the page without loading everything again.
  document.addEventListener("click", (event) => {
    const target = event.target.closest?.("a[href]");
    if (!target || event.defaultPrevented || event.button || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const to = new URL(target.href);
    const page = PAGES.find((p) => p[1] === to.pathname.split("/").pop());
    if (to.origin !== location.origin || !page) return;
    event.preventDefault();
    go(page[0], to.hash);
  });
  // The page behind a menu item is loaded while the mouse is still on its way.
  document.addEventListener("pointerover", (event) => {
    const name = event.target.closest?.("a[data-page]")?.dataset.page;
    if (name && !drawers[name]) import(`./${name}.js`);
  });
  setInterval(() => desk && !document.hidden && redraw(document.querySelector(".bar"), bar()), 20000);
  arrive();
}
start();
