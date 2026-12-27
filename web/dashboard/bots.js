// Everybody here is a small trading robot. Each has a tool of its trade, the colour of its department and a
// mood that follows its report. Only decoration: every fact about an agent is written beside it.

const SVG = "http://www.w3.org/2000/svg";

function shape(tag, name, options) {
  const node = document.createElementNS(SVG, tag);
  if (name) node.setAttribute("class", name);
  for (const [key, value] of Object.entries(options)) node.setAttribute(key, value);
  return node;
}
const box = (name, x, y, width, height, rx = 1) => shape("rect", name, { x, y, width, height, rx });
const line = (name, d) => shape("path", name, { d });
const dot = (name, cx, cy, r) => shape("circle", name, { cx, cy, r });

const DEPARTMENT = {
  top: ["ceo"], investment: ["cio", "research-head", "macro", "fundamentals", "technicals", "news", "quant", "bull", "bear", "stock-scout", "stock-critic", "ml-engineer", "portfolio-manager", "sim-trader", "trade-reviewer", "execution-trader"],
  risk: ["cro", "sim-checker", "model-validator"], compliance: ["compliance", "signal-scout", "community-manager"],
  technology: ["tech-lead", "web-engineer", "platform-engineer", "qa-engineer", "security-engineer", "security-auditor"],
  operations: ["trade-ops"], learning: ["performance-coach"],
};
export const department = (role) => Object.keys(DEPARTMENT).find((name) => DEPARTMENT[name].includes(role)) ?? "top";

/** What each one wears or holds. Everything is drawn on a field of 64 by 72. */
const KIT = {
  ceo: () => [line("gold", "M18 14l3-9 6 5 5-8 5 8 6-5 3 9z"), box("gold", 18, 14, 28, 3.5)],
  cio: () => [line("ink", "M32 52l-3 4 3 9 3-9z"), box("gold", 26, 2, 12, 9, 2), line("cut", "M29 8l2-3 2 2 2-3")],
  "research-head": () => [line("frame", "M17 30h12v9H17zM35 30h12v9H35zM29 33h6")],
  macro: () => [dot("sky", 54, 52, 8), line("cut", "M46 52h16M54 44c-5 5-5 11 0 16M54 44c5 5 5 11 0 16")],
  fundamentals: () => [box("paper", 45, 44, 16, 19, 2), line("mark", "M48 49h10M48 53h10M48 57h6")],
  technicals: () => [box("paper", 44, 43, 18, 18, 2), line("mark", "M49 46v11M57 47v11"), box("up-fill", 47, 49, 4, 6), box("down-fill", 55, 49, 4, 6)],
  news: () => [box("paper", 44, 44, 18, 17, 1), box("ink", 46, 46, 14, 3), line("mark", "M47 52h5M47 55h5M47 58h5"), box("mark-fill", 54, 52, 5, 6)],
  quant: () => [line("light", "M37 49H27l5 5-5 5h10")],
  bull: () => [line("horn", "M14 20C6 18 5 10 8 5c2 6 6 8 12 9zM50 20c8-2 9-10 6-15-2 6-6 8-12 9z")],
  bear: () => [dot("body", 15, 15, 7), dot("body", 49, 15, 7), dot("pink", 15, 15, 3.5), dot("pink", 49, 15, 3.5)],
  "stock-scout": () => [dot("glass", 53, 48, 7), dot("rim", 53, 48, 7), line("rod", "M48 53l-6 8")],
  "stock-critic": () => [line("rod", "M44 62l13-16"), line("down-line", "M50 42l9 9M59 42l-9 9")],
  "ml-engineer": () => [line("wire", "M22 14L32 5l10 9M22 14h20"), dot("sky", 32, 5, 3.5), dot("gold", 22, 13, 3), dot("pink", 42, 13, 3)],
  "portfolio-manager": () => [box("leather", 43, 49, 19, 14, 2), line("rim", "M49 49v-4h7v4"), box("gold", 51, 54, 3, 4)],
  "execution-trader": () => [line("rim", "M10 32C9 8 55 8 54 32"), box("ink", 6, 29, 6, 10, 3), box("ink", 52, 29, 6, 10, 3), line("rim", "M55 39c0 6-6 8-12 7")],
  "trade-reviewer": () => [line("paper", "M46 42h16l-6 10 6 11H46l6-11z"), line("gold", "M49 60l5-5 5 5z"), line("rim", "M45 42h18M45 63h18")],
  "sim-trader": () => [box("ink", 43, 48, 19, 12, 5), dot("sky", 57, 54, 2), dot("pink", 53, 56, 1.8), line("cut", "M48 51v6M45 54h6"), line("rim", "M52 48c0-5 4-3 4-8")],
  "sim-checker": () => [box("paper", 44, 44, 17, 18, 2), line("up-line", "M47 50l2 2 4-4"), line("down-line", "M48 55l4 4M52 55l-4 4")],
  cro: () => [line("sky", "M54 42l8 3v7c0 6-4 9-8 11-4-2-8-5-8-11v-7z"), line("cut", "M50 52l3 3 5-6")],
  "model-validator": () => [box("paper", 45, 44, 16, 19, 2), line("up-line", "M48 53l4 4 7-9")],
  compliance: () => [line("rim", "M53 42v20M45 47h16M47 62h12"), line("gold", "M41 53h8l-4 5zM57 53h8l-4 5z")],
  "signal-scout": () => [line("sky", "M44 6c0 9 6 14 14 13z"), line("rim", "M50 13l6-7M50 15l-3 6"), dot("gold", 57, 5, 2)],
  "community-manager": () => [line("paper", "M42 4h20v13H52l-5 4v-4h-5z"), line("mark", "M46 8h12M46 12h8")],
  "tech-lead": () => [line("cap", "M13 20c0-16 38-16 38 0z"), box("cap", 40, 17, 18, 4, 2)],
  "web-engineer": () => [line("rod", "M45 63l10-14"), line("pink", "M53 50l3-9 6 5-5 7z")],
  "platform-engineer": () => [line("tool", "M44 62l9-10a6 6 0 017-8l-4 4 3 3 4-3a6 6 0 01-8 7l-8 10z")],
  "qa-engineer": () => [dot("glass", 53, 49, 8), dot("rim", 53, 49, 8), box("down-fill", 50, 46, 6, 7, 3), line("mark", "M48 47l2 1M48 52l2-1M58 47l-2 1M58 52l-2-1")],
  "security-engineer": () => [line("rim", "M49 51v-4a5 5 0 0110 0v4"), box("gold", 45, 51, 18, 12, 2), dot("ink", 54, 56, 2), line("mark", "M54 56v4")],
  "security-auditor": () => [line("cap", "M18 14C19 0 45 0 46 14z"), box("ink", 18, 11, 28, 3), box("cap", 10, 14, 44, 4, 2)],
  "trade-ops": () => [line("helmet", "M14 19C14 2 50 2 50 19z"), box("helmet", 10, 18, 44, 4, 2), line("cut", "M32 5v13")],
  "performance-coach": () => [box("cap", 14, 16, 36, 4, 2), line("gold", "M54 42l2.6 5.6 6 .7-4.500 4.200 1.200 6L54 55.500l-5.300 3 1.200-6-4.500-4.200 6-.7z")],
};
const HAT = new Set(["ceo", "cio", "bull", "ml-engineer", "tech-lead", "security-auditor", "trade-ops", "performance-coach"]);

const FACE = {
  fine: () => [dot("eye", 24, 33, 3.4), dot("eye", 40, 33, 3.4), dot("glint", 25, 32, 1.1), dot("glint", 41, 32, 1.1), line("smile", "M28 39c2 2.500 6 2.500 8 0")],
  working: () => [dot("eye", 24, 33, 3.4), dot("eye", 40, 33, 3.4), line("smile", "M26 40l3-2 3 2 3-2 3 2")],
  look: () => [dot("eye", 24, 33, 3.4), dot("eye", 40, 33, 3.4), line("smile", "M20 27l6 1M44 27l-6 1M29 40h6")],
  needs_you: () => [dot("eye", 24, 33, 4.200), dot("eye", 40, 33, 4.200), dot("glint", 25, 31.500, 1.4), dot("glint", 41, 31.500, 1.4), dot("mouth", 32, 40, 2)],
  idle: () => [line("smile", "M20 33c2 2 6 2 8 0M36 33c2 2 6 2 8 0M30 40h4")],
};

/** mood: fine, working, look, needs_you or idle. */
export function bot(role, mood = "fine") {
  const svg = shape("svg", "bot", { viewBox: "0 0 64 72", "aria-hidden": "true", focusable: "false", "data-dept": department(role), "data-mood": mood });
  svg.append(
    ...(HAT.has(role) ? [] : [line("wire", "M32 7v10"), box("candle", 29, 4, 6, 9, 1.5)]),
    box("limb", 6, 28, 6, 12, 3), box("limb", 52, 28, 6, 12, 3),
    box("limb", 13, 50, 6, 13, 3), box("limb", 45, 50, 6, 13, 3),
    box("body", 19, 47, 26, 18, 7), box("limb", 21, 65, 9, 5, 2.5), box("limb", 34, 65, 9, 5, 2.5),
    box("body", 10, 17, 44, 31, 13), box("screen", 15, 23, 34, 21, 9),
    dot("cheek", 19.500, 39, 2.200), dot("cheek", 44.500, 39, 2.200),
    ...(FACE[mood] ?? FACE.fine)(),
    ...(KIT[role]?.() ?? []));
  if (mood === "needs_you") svg.append(dot("alarm", 55, 12, 7), line("alarm-mark", "M55 8v5M55 15.500v.1"));
  if (mood === "idle") svg.append(line("sleep", "M50 12h6l-6 7h6"));
  return svg;
}
