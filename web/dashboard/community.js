import { board, card, el, percent, quiet, show, table, tag, when } from "./app.js";

const TONES = { posted: "good", "waiting for you": "active", "goes out soon": "active", "trying again": "warning", "not posted": "critical" };
const VERDICTS = { "earned money after costs": "good", "lost money after costs": "critical", "its prices cannot be true": "critical" };
const share = (value) => (value === null ? "" : percent(value));

function draw(page) {
  const state = page.read_at
    ? `Last read ${when(page.read_at)}. Nothing goes out unless you approve it.`
    : "Not connected. Put the token of your AI-Trader account into .env as AI_TRADER_TOKEN and restart the watch. README.md says how.";
  return board([
    card("AI-Trader", "Where trading agents share what they do", quiet(state)),
    card("The desk's posts", "Every trade in a real US stock gets one, the losing ones too",
      table(page.posts, [
        ["Post", (p) => el("b", { text: `${p.id}` })],
        ["Kind", (p) => p.kind],
        ["Text", (p) => p.text ?? "", false, true],
        ["State", (p) => tag(p.status, TONES[p.status])],
        ["When", (p) => when(p.at)],
        ["Note", (p) => p.note ?? "", false, true],
      ], "None yet. Have some drafted with /community in the desk window.")),
    card("Other traders", "What following them would have earned, worked out at our own prices and after costs",
      table(page.leaders, [
        ["Trader", (l) => el("b", { text: l.name })],
        ["Watched", (l) => (l.watched ? "yes" : "")],
        ["Closed trades", (l) => l.closed_trades, true],
        ["Each on average", (l) => share(l.average_result_pct), true],
        ["Won", (l) => (l.won_pct === null ? "" : `${l.won_pct}%`), true],
        ["Record", (l) => tag(l.verdict, VERDICTS[l.verdict])],
        ["Our scout says", (l) => l.opinion ?? "", false, true],
      ], "Nobody is known yet.")),
    card("What they bought in the last day", "The controls page can have the desk look at one. It then builds its own trade or passes",
      table(page.purchases, [
        ["Trader", (b) => b.name],
        ["Bought", (b) => el("b", { text: b.symbol })],
        ["At", (b) => b.price, true],
        ["When", (b) => when(b.at)],
        ["Can be copied", (b) => (b.not_now ? `no, ${b.not_now}` : "yes"), false, true],
      ], "Nothing.")),
    page.inbox && card("Messages", "Written by strangers. Only you and the signal scout see them",
      table(page.inbox, [
        ["From", (m) => m.from ?? "AI-Trader"],
        ["When", (m) => when(m.at)],
        ["Text", (m) => m.text, false, true],
        ["About", (m) => m.topic ?? "not read yet"],
      ], "None yet.")),
  ].filter(Boolean).map((node) => (node.classList.add("wide"), node)));
}

show("community", draw);
