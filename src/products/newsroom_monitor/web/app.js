import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";

const api = (path, ...rest) => call("/newsroom-monitor" + path, ...rest);
const PAGE = 50, POLL_MS = 1500, POLLS = 40;
const BRIEFING = { working: "Being written", review: "Waits for review", approved: "Approved", rejected: "Rejected", failed: "Not written" };
let story = null, briefing = null, visit = 0;

const p = (textContent, className = "") => el("p", { textContent, className });
const when = (iso) => new Date(iso).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const link = (url, textContent) => (/^https?:\/\//i.test(url) ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer", textContent }) : null);
const pause = () => new Promise((done) => setTimeout(done, POLL_MS));

// Ask again until the work is done. Stops when the person opens another view.
async function poll(load, done) {
  const mine = visit;
  for (let i = 0; i < POLLS; i++) {
    const found = await load();
    if (mine !== visit) return null;
    if (done(found)) return found;
    await pause();
    if (mine !== visit) return null;
  }
  throw new Error("This takes longer than usual. Come back in a few minutes.");
}
function pager(box, button, path, row, empty) {
  let last = null;
  const load = async (more = false) => {
    const url = path(), rows = await api(`${url}limit=${PAGE}${more && last ? `&before=${last}` : ""}`);
    if (url !== path()) return rows;
    last = rows.at(-1)?.id ?? last;
    button.hidden = rows.length < PAGE;
    if (!more) box.replaceChildren();
    box.append(...rows.map(row));
    if (!more && !rows.length) box.append(el("li", { className: "soft" }, ...empty()));
    return rows;
  };
  button.onclick = (e) => busy(e.target, "Loading…", async () => { await load(true); });
  return load;
}
function pick(current, onclick, ...children) {
  const button = action("", onclick);
  button.append(...children);
  if (current) button.setAttribute("aria-current", "true");
  return el("li", {}, button);
}

// Stories
const loadStories = pager($("stories"), $("more-stories"), () => `/stories?view=${$("view").value}&q=${encodeURIComponent($("filter").value.trim())}&`,
  (s) => pick(s.id === story?.id, () => go("stories", s.id), el("strong", { textContent: s.title }), el("small", { textContent: `${count(s.item_count, "item")}, ${when(s.latest_at)}` }), el("small", { className: s.unseen ? "new" : "", textContent: s.why.join(" · ") })),
  () => ($("filter").value || $("view").value !== "active" ? ["No story matches."] : ["No stories yet. ", el("a", { href: "#sources", textContent: "Add a feed first." })]));
$("view").onchange = () => loadStories().catch((e) => say(e.message, true));
let typing = 0;
$("filter").oninput = () => { clearTimeout(typing); typing = setTimeout(() => loadStories().catch((e) => say(e.message, true)), 300); };
$("refresh").onclick = (e) => busy(e.target, "Asking for new items…", async () => {
  const { feeds } = await api("/refresh", "POST");
  if (!feeds) return "All feeds were read in the last 5 minutes.";
  setTimeout(() => loadStories().catch(() => {}), 5000);
  return `Reading ${count(feeds, "feed")}. New items appear here in a moment.`;
});

function renderStory() {
  const s = story, related = el("div");
  const change = (label, path, body, note) => action(label, (e) => busy(e.target, "Saving…", async () => { story = await api(`/stories/${s.id}/${path}`, "POST", body); renderStory(); await loadStories(); return note; }));
  const status = (label, value, note) => change(label, "status", { version: s.version, status: value }, note);
  $("story").replaceChildren(
    el("h1", { textContent: s.title }), p(`${count(s.sources.length, "source")}, ${count(s.independent_texts, "independent text")}. First report ${when(s.first_at)}.`, "soft"),
    el("div", { className: "row" }, s.unseen > 0 && change("Mark as seen", "seen", { version: s.version }, "Marked as seen."),
      s.status === "followed" ? status("Stop following", "open", "No longer followed.") : status("Follow", "followed", "Followed. It stays when the desk is full."),
      s.status !== "archived" && status("Archive", "archived", "Archived."), action("Find the same event", (e) => busy(e.target, "Comparing…", () => showRelated(s.id, related)))),
    related, ...s.disagreements.map((d) => p(`Reports differ on “${d.label}”: ${d.reports.map((r) => `${r.source} says ${r.value} (${when(r.published)})`).join("; ")}.`, "note")),
    ...[...s.items].reverse().map((i) => el("article", { className: `line${!i.seen && i.developments.length ? " fresh" : ""}` },
      el("small", { textContent: `${when(i.published)}, ${i.source}${i.revision > 1 ? `, version ${i.revision}` : ""}` }), el("h3", { textContent: i.title }), p(i.summary),
      ...i.developments.map((d) => p(`+ ${d.message}`, `change${i.seen ? "" : " fresh"}`)),
      el("div", { className: "row" }, link(i.url, "Open original"), s.items.length > 1 && action("Not this story", (e) => busy(e.target, "Moving…", async () => { const own = await api(`/stories/${s.id}/items/${i.id}/split`, "POST"); go("stories", own.id); }), "link")))));
}
async function showRelated(id, box) {
  const found = await api(`/stories/${id}/related`);
  box.replaceChildren(...(found.length ? found.map((r) => el("div", { className: "card" }, el("a", { href: `#stories/${r.id}`, textContent: r.title }),
    p([r.words && `word similarity ${r.words}`, r.meaning && `similarity of meaning ${r.meaning}`].filter(Boolean).join(", "), "soft"),
    action("Merge into this story", (e) => busy(e.target, "Merging…", async () => { story = await api(`/stories/${r.id}/merge`, "POST", { into: id }); renderStory(); await loadStories(); return "Merged."; })))) : [p("No other story looks like the same event.", "soft")]));
}

// Search
$("search").onsubmit = (e) => {
  e.preventDefault();
  const q = $("search").elements.q.value, mine = ++visit;
  busy(e.submitter, "Searching…", async () => {
    const path = `/search?q=${encodeURIComponent(q)}`, first = await api(path);
    if (mine !== visit) return;
    showHits(first);
    if (first.meaning === "pending") { const full = await poll(() => api(path), (r) => r.meaning === "used"); if (full) showHits(full); }
  });
};
function showHits({ results, meaning }) {
  $("hits").replaceChildren(...(meaning === "pending" ? [p("These items have your words. Looking for items with a similar meaning…", "soft")] : []),
    ...results.map((h) => el("article", { className: "card" }, h.story_id ? el("a", { href: `#stories/${h.story_id}`, textContent: h.title }) : el("strong", { textContent: h.title }), p(h.summary), p(`${h.source}, ${when(h.published)}. Found by ${h.found_by.join(" and ")}.`, "soft"))),
    ...(!results.length && meaning === "used" ? [p("Nothing found.")] : []));
}

// Briefings
const loadBriefings = pager($("briefings"), $("more-briefings"), () => "/briefings?",
  (b) => pick(b.id === briefing?.id, () => go("briefings", b.id), el("strong", { textContent: when(b.created_at) }), el("small", { className: b.status === "review" ? "new" : "", textContent: `${BRIEFING[b.status]}. By ${b.created_by}` })), () => ["No briefings yet."]);
$("brief-form").onsubmit = (e) => {
  e.preventDefault();
  const f = $("brief-form").elements;
  busy(e.submitter, "Starting…", async () => { const b = await api("/briefings", "POST", { hours: Number(f.hours.value), use_ai: f.use_ai.checked }); go("briefings", b.id); });
};
async function openBriefing(id) {
  const load = async () => { briefing = await api(`/briefings/${id}`); return briefing; };
  await load(); renderBriefing();
  if (briefing.status === "working" && await poll(load, (b) => b.status !== "working")) { renderBriefing(); await loadBriefings(); }
}
function renderBriefing() {
  const b = briefing, note = el("textarea", { rows: 2, maxLength: 2000, ariaLabel: "What the AI should change", placeholder: "Lead with the injuries" });
  const decide = (label, decision, className = "") => action(label, (e) => busy(e.target, "Saving…", async () => { await api(`/briefings/${b.id}/review`, "POST", { version: b.version, decision, note: note.value }); await openBriefing(b.id); await loadBriefings(); }), className);
  $("briefing").replaceChildren(...[
    b.status === "working" && p("Writing. This can take a minute.", "note"),
    b.error && p(b.markdown ? `The AI wrote nothing new: ${b.error}` : b.error, "note"),
    b.status === "review" && el("div", { className: "note" }, p(b.withheld ? `Read it before you approve. ${count(b.withheld, "AI sentence")} failed the checks and ${b.withheld === 1 ? "is" : "are"} listed at the end.` : "Read it before you approve."),
      el("div", { className: "row" }, decide("Approve", "approve", "main"), decide("Reject", "reject")),
      el("details", {}, el("summary", { textContent: "Ask the AI for a new version" }), note, el("div", { className: "row" }, decide("Write again", "revise")), el("small", { textContent: "Sends the items to Anthropic." }))),
    b.handled_by && p(`${BRIEFING[b.status]} by ${b.handled_by}.`, "soft"),
    el("div", { className: "row" }, b.markdown && b.status !== "working" && el("a", { href: `/api/v1/newsroom-monitor/briefings/${b.id}/markdown`, download: "", textContent: "Download Markdown" }),
      b.status !== "working" && action("Delete", (e) => { if (confirm("Delete this briefing?")) busy(e.target, "Deleting…", async () => { await api(`/briefings/${b.id}`, "DELETE"); go("briefings"); }); })),
    el("div", { className: "text" }, ...markdown(b.markdown)),
  ].filter(Boolean));
}
// Only the few forms that our own briefings use. Everything becomes text, never markup.
function markdown(source) {
  const plain = (s) => s.replace(/\\([\\`*_[\]<>#|])/g, "$1"), out = [];
  let list = null;
  for (const line of source.split("\n")) {
    if (line.startsWith("- ")) {
      if (!list) out.push(list = el("ul"));
      const url = line.match(/ <(https?:\/\/[^<>\s]+)>$/);
      list.append(el("li", {}, plain(url ? line.slice(2, url.index) : line.slice(2)), " ", url && link(url[1], "Open")));
      continue;
    }
    list = null;
    const head = line.match(/^(#+) (.*)/);
    if (head) out.push(el(head[1].length === 1 ? "h1" : "h2", { textContent: plain(head[2]) }));
    else if (line && !line.startsWith("> ")) out.push(p(plain(line), line.startsWith("Check:") ? "note" : ""));
  }
  return out;
}

// Sources and watch list
async function loadSources() {
  const rows = await api("/sources");
  $("sources").replaceChildren(...(rows.length ? rows.map((s) => el("div", { className: "card" }, el("strong", { textContent: s.name }),
    p(`${count(s.items, "item")}. ${s.url || "From files"}${s.url ? (s.last_checked ? `, read ${when(s.last_checked)}` : ", being read now") : ""}.`, "soft"), s.last_error && p(`Could not be read: ${s.last_error}`, "bad"),
    action(s.url ? "Stop following" : "Remove from list", (e) => busy(e.target, "Saving…", async () => { await api(`/sources/${s.id}`, "DELETE"); await loadSources(); return "Its items stay on the desk."; })))) : [p("No sources yet.", "soft")]));
  return rows;
}
$("follow").onsubmit = (e) => {
  e.preventDefault();
  const form = $("follow");
  busy(e.submitter, "Reading the feed…", async () => {
    const added = await api("/sources", "POST", { url: form.elements.url.value }), before = added.last_checked;
    form.reset();
    const rows = await poll(loadSources, (all) => { const s = all.find((x) => x.id === added.id); return !s || s.last_checked !== before; });
    const now = rows?.find((s) => s.id === added.id);
    if (now?.last_error) throw new Error(`${now.name} could not be read: ${now.last_error} It is tried again later.`);
    return now && `Following ${now.name}. ${count(now.items, "item")}.`;
  });
};
async function readFiles(uploads) {
  const done = await Promise.all(uploads.map((u) => poll(() => api(`/files/${u.id}`), (f) => f.status !== "working")));
  if (done.includes(null)) return "";
  await loadSources();
  const failed = done.filter((f) => f.error).map((f) => `${f.file_name}: ${f.error}`), text = `${count(done.reduce((n, f) => n + f.added, 0), "new item")}. ${failed.join(" ")}`;
  if (failed.length) throw new Error(text);
  return text;
}
$("files").onchange = (e) => { const data = new FormData(); for (const f of e.target.files) data.append("files", f); busy(e.target, "Reading files…", async () => { try { return await readFiles(await api("/files", "POST", data)); } finally { e.target.value = ""; } }); };
$("sample").onclick = (e) => busy(e.target, "Reading files…", async () => readFiles(await api("/files/sample", "POST")));
function showWatch(terms) {
  $("watch").replaceChildren(...(terms.length ? terms.map((t) => el("li", {}, t.term, action("Remove", (e) => busy(e.target, "Saving…", async () => { await api(`/watch/${t.id}`, "DELETE"); showWatch(await api("/watch")); })))) : [el("li", { className: "soft", textContent: "Nothing is watched yet." })]));
}
$("watch-form").onsubmit = (e) => { e.preventDefault(); busy(e.submitter, "Saving…", async () => { showWatch(await api("/watch", "POST", { term: $("watch-form").elements.term.value })); $("watch-form").reset(); }); };

const go = (view, id = "") => { const hash = `#${view}${id ? `/${id}` : ""}`; if (location.hash === hash) route(); else location.hash = hash; };
const VIEWS = {
  stories: async (id) => { if (id) { story = await api(`/stories/${id}`); renderStory(); } const rows = await loadStories(); if (!id) $("story").replaceChildren(p(rows.length ? "Choose a story to see its reports in order." : "", "soft")); },
  search: async () => {},
  briefings: async (id) => { if (!id) $("briefing").replaceChildren(p("Write a briefing or choose one.", "soft")); await loadBriefings(); if (id) { const open = openBriefing(id); await Promise.race([open, pause()]); await loadBriefings(); await open; } },
  sources: async () => { await loadSources(); showWatch(await api("/watch")); },
};
async function route() {
  const [name, id] = location.hash.slice(1).split("/"), view = VIEWS[name] ? name : "stories", mine = ++visit;
  for (const v of Object.keys(VIEWS)) $(`${v}-view`).hidden = v !== view;
  document.querySelectorAll("nav a").forEach((a) => (a.hash === `#${view}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  story = null; briefing = null; say("Loading…");
  try {
    await VIEWS[view](id);
    if (mine !== visit) return;
    say("");
    if (id) { $(view === "stories" ? "story" : "briefing").focus({ preventScroll: true }); if (innerWidth <= 800) $(view === "stories" ? "story" : "briefing").scrollIntoView(); }
  } catch (e) { if (mine === visit) say(e.message, true); }
}
addEventListener("hashchange", route);
showUser().then(route, (e) => say(e.message, true));
