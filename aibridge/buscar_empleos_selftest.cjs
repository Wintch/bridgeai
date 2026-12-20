// Offline checks of buscar-empleos.cjs's pure parts (no browser, no network): node buscar_empleos_selftest.cjs
// The inputs in another language are in locales/<tag>/buscar_empleos_selftest.cjs.data.json.
const assert = require("assert");
const textsOf = (lang) => require(`./locales/${lang}/buscar_empleos_selftest.cjs.data.json`);
const ES = textsOf("es"), RU = textsOf("ru");
const { postingKey, parseArgs, makeExcluder, deadReason, postingText, pickPostingText, postingAge, zeroStreak, requirementText } = require("./buscar-empleos.cjs");
let n = 0; const t = (name, f) => { f(); n++; };

t("same posting on ZonaJobs and Bumeran (two ids, utm query) has one key; another job does not", () => {
  const a = postingKey("https://www.zonajobs.com.ar/empleos/line-cook-night-shift-example-bistro-1000001.html");
  const b = postingKey("https://www.bumeran.com.ar/empleos/line-cook-night-shift-example-bistro-2000002.html?utm_source=zonajobs&utm_medium=free");
  assert.strictEqual(a, b);
  assert.notStrictEqual(a, postingKey("https://www.bumeran.com.ar/empleos/pastry-chef--part-time-example-bistro-3000003.html"));
  assert.notStrictEqual(postingKey("https://ar.linkedin.com/jobs/view/a-1"), postingKey("https://ar.linkedin.com/jobs/view/a-2"));
});
t("long dash is an option, unknown -> error that names --exclude", () => {
  const p = parseArgs(["cook", "—night", "–weekend"]);
  assert.deepStrictEqual(p.positional, ["cook"]);
  assert.strictEqual(p.errors.length, 2);
  assert.ok(/--exclude/.test(p.errors[0]));
});
t("known options with values", () => {
  const p = parseArgs(["--excluir", "bar,4x4", "pastry", "chef", "--n", "4", "--json"]);
  assert.deepStrictEqual(p.positional, ["pastry", "chef"]);
  assert.deepStrictEqual(p.opts, { excluir: "bar,4x4", n: "4", json: true });
});
t("the English flags (shown) are read as the older Spanish ones (hidden): same options", () => {
  const en = parseArgs(["--review", "https://a.example/1", "--exclude", "bar", "--require", "weekends", "--max-days", "14", "--json", "--text"]);
  const es = parseArgs(["--revisar", "https://a.example/1", "--excluir", "bar", "--requerir", "weekends", "--max-dias", "14", "--json", "--texto"]);
  assert.deepStrictEqual(en, es);
  const en2 = parseArgs(["cook", "--zone", "caba", "--portals", "bumeran", "--no-verify", "--no-cache"]);
  assert.deepStrictEqual(en2.opts, { zona: "caba", portales: "bumeran", "no-verificar": true, "sin-cache": true });
  assert.strictEqual(en2.errors.length, 0);
});
t("the usage shows the English name and flags only", () => {
  const usage = /const USAGE = '([^\n]*)';/.exec(require("fs").readFileSync(__dirname + "/buscar-empleos.cjs", "utf8"))[1];
  assert.ok(/job-search "words" \[--zone/.test(usage) && /--review/.test(usage) && /--max-days/.test(usage));
  assert.ok(!/buscar-empleos|--zona|--excluir|--revisar|--sin-cache|--no-verificar|--texto|--max-dias/.test(usage));
});
t("--texto is a flag next to --json", () => {
  const p = parseArgs(["--revisar", "https://a.example/1", "--json", "--texto"]);
  assert.strictEqual(p.opts.texto, true);
  assert.deepStrictEqual(p.positional, ["https://a.example/1"]);
});
t("--revisar is a flag; the URLs stay positional", () => {
  const p = parseArgs(["--revisar", "https://a.example/1", "https://b.example/2", "--excluir", "bar"]);
  assert.deepStrictEqual(p.positional, ["https://a.example/1", "https://b.example/2"]);
  assert.strictEqual(p.opts.revisar, true);
});
t("a requirement found only in the page title counts (the title says part time, the body never does)", () => {
  const partTime = makeExcluder(["part time", "weekends", "training"]);
  const body = "We are looking for a cook to join our small kitchen. Knife skills, food safety, 3+ years.";
  assert.ok(!partTime(body), "the body alone has no requirement term");
  assert.ok(partTime(requirementText(body, "Line Cook - Part Time at Example Bistro | Example Jobs")), "the title brings it");
  assert.ok(!partTime(requirementText(body, "Line Cook at Example Bistro | Example Jobs")), "a title without it still fails");
  assert.ok(!partTime(requirementText(body, "")), "no title: as before");
});
t("a requirement matches the opposite way (at least one term present)", () => {
  const has = makeExcluder(["part time", "weekends", ES.required_term]);
  assert.ok(has("We offer weekends off at our Montréal café"));
  assert.ok(has("Part time (any city)"));
  assert.strictEqual(has("Full time in Austin, TX"), null);
  assert.ok(has(ES.required_unaccented));   // accents folded
});
t("option without value", () => assert.ok(parseArgs(["x", "--zona"]).errors.length === 1));
t("exclusion: whole word, accents, case", () => {
  const ex = makeExcluder(["bar", ES.short_term, "4x4", "VIP", ES.long_term]);
  assert.strictEqual(ex("Bar Manager - Talent Pool"), "bar");
  assert.strictEqual(ex(ES.acronym_title), "vip");
  assert.strictEqual(ex(ES.digits_title), "4x4");
  assert.strictEqual(ex(ES.long_title), ES.long_term);
  assert.strictEqual(ex(ES.inside_words), null);   // bar inside words is not a hit
  assert.strictEqual(makeExcluder([])("Bar Manager"), null);
});
t("dead: status, text, redirect", () => {
  assert.strictEqual(deadReason({ status: 404, text: "x".repeat(500) }, "bumeran"), "HTTP 404");
  assert.ok(deadReason({ status: 200, text: "Line Cook Example Bistro This position has been closed. POSTED MARCH 3" + " ".repeat(200) }, "other"));
  assert.ok(!deadReason({ status: 200, text: "We are hiring. Our closed terrace needs a position filler for the role of cook. " + "Part time, contract, send your references and hours to join the small team in the kitchen. ".repeat(3) }, "other"));
  assert.ok(/ended/.test(deadReason({ status: 200, text: "This listing has ended. Jobs stay on the board for 45 days." + " ".repeat(200) }, "other")));
  assert.ok(/no longer accepting/i.test(deadReason({ status: 200, text: "No longer accepting applications " + "y".repeat(300), finalUrl: "https://ar.linkedin.com/jobs/view/1" }, "linkedin")));
  assert.ok(/redirects/.test(deadReason({ status: 200, text: "z".repeat(500), finalUrl: "https://ar.linkedin.com/jobs/search" }, "linkedin")));
  assert.ok(new RegExp(ES.closed_stem, "i").test(deadReason({ status: 200, text: ES.closed_ad + " " + "w".repeat(300) }, "zonajobs")));
});
t("dead: no evidence -> not dead (alive, anti-bot or network error are 'unchecked')", () => {
  assert.strictEqual(deadReason({ status: 200, text: "Cook wanted. ".repeat(60), finalUrl: "https://ar.linkedin.com/jobs/view/9" }, "linkedin"), null);
  assert.strictEqual(deadReason({ error: "net::ERR_TIMED_OUT" }, "x"), null);
  assert.strictEqual(deadReason({ status: 403, text: "Just a moment..." }, "x"), null);
});
t("429/403/5xx are 'could not check', 404/410 are death", () => {
  for (const st of [429, 403, 401, 500, 503]) assert.strictEqual(deadReason({ status: st, text: "x".repeat(500) }, "linkedin"), null);
  assert.strictEqual(deadReason({ status: 410, text: "x".repeat(500) }, "bumeran"), "HTTP 410");
});
t("similar-jobs cards do not count against the posting", () => {
  const ex = makeExcluder(["bar"]), body = "Line Cook. " + (ES.posting_sentence + " ").repeat(20) + ES.similar_heading + "\nBar Manager";
  assert.strictEqual(ex(body), "bar");             // the whole page would be dropped...
  assert.strictEqual(ex(postingText(body)), null); // ...the posting text alone is clean
  assert.strictEqual(postingText("short Similar jobs x"), "short Similar jobs x");   // a marker near the start is not a cut
  // the posting itself, not the page around it: a term that only the side list of other openings has must not drop the ad
  const desc = "Line Cook. We run a small family restaurant. You prepare starters and main courses by hand. ".repeat(4);
  const side = "Other openings: 4x4 Delivery Driver (Depot, mornings). ";
  assert.deepStrictEqual(pickPostingText({ jsonld: "<p>" + desc + "</p>", main: side + desc, body: side + desc }), { text: desc.trim(), from: "jsonld" });
  assert.strictEqual(pickPostingText({ jsonld: "", main: desc + desc, body: side + desc }).from, "main");
  assert.strictEqual(pickPostingText({ jsonld: "short", main: "tiny", body: side + desc }).from, "body");   // stubs fall through
  const ex4x4 = makeExcluder(["4x4"]);
  assert.strictEqual(ex4x4(pickPostingText({ jsonld: desc, main: "", body: side + desc }).text), null);   // the side list no longer excludes
  assert.ok(ex4x4(pickPostingText({ jsonld: "", main: "", body: side + desc }).text));                   // with only the body, it still would
  assert.strictEqual(postingText("x".repeat(400) + " Related jobs: 4x4 driver"), "x".repeat(400) + " ");
});
t("zero streak counts different queries in 2 h", () => {
  const now = 10 * 3600 * 1000, h = [{ ts: now - 1000, portal: "zonajobs", query: "a", n: 0 }, { ts: now - 2000, portal: "zonajobs", query: "b", n: 0 },
    { ts: now - 3000, portal: "zonajobs", query: "a", n: 0 }, { ts: now - 4 * 3600 * 1000, portal: "zonajobs", query: "old", n: 0 }, { ts: now - 5, portal: "linkedin", query: "z", n: 0 }];
  assert.strictEqual(zeroStreak(h, "zonajobs", "c", now), 3);   // a, b, and this one; "old" is out of the window, linkedin is another portal
});
t("posting age: the board's datePosted first, a past validThrough is expired", () => {
  assert.deepStrictEqual(postingAge({ datePosted: "2030-02-27T10:00:00Z", text: "" }, "2030-03-31"), { posted: "2030-02-27", age_days: 32, expired: false, from: "jsonld" });
  assert.strictEqual(postingAge({ datePosted: "2030-03-22", validThrough: "2030-03-27" }, "2030-03-31").expired, true);
  assert.strictEqual(postingAge({ validThrough: "2030-04-25" }, "2030-03-31").expired, false);
  assert.strictEqual(postingAge({ datePosted: "2031-01-01" }, "2030-03-31").posted, null);   // a date in the future is not trusted
});
t("posting age from the page text in en/es/ru; none -> null, never a guess", () => {
  assert.strictEqual(postingAge({ text: "Pastry cook · Posted 32 days ago · Part time" }, "2030-03-31").age_days, 32);
  assert.strictEqual(postingAge({ text: ES.ago_two_weeks }, "2030-03-31").age_days, 14);
  assert.strictEqual(postingAge({ text: ES.ago_one_month }, "2030-03-31").age_days, 30);
  assert.strictEqual(postingAge({ text: RU.ago_five_days }, "2030-03-31").age_days, 5);
  assert.strictEqual(postingAge({ text: "Posted today by the kitchen" }, "2030-03-31").age_days, 0);
  assert.strictEqual(postingAge({ text: ES.yesterday }, "2030-03-31").posted, "2030-03-30");
  assert.strictEqual(postingAge({ text: ES.today }, "2030-03-31").age_days, 0);
  assert.strictEqual(postingAge({ text: RU.today }, "2030-03-31").age_days, 0);
  assert.strictEqual(postingAge({ text: RU.yesterday }, "2030-03-31").age_days, 1);
  assert.strictEqual(postingAge({ text: RU.ago_two_weeks }, "2030-03-31").age_days, 14);
  assert.deepStrictEqual(postingAge({ text: "Line cook, full time, on site" }, "2030-03-31"), { posted: null, age_days: null, expired: false, from: null });
});
t("--max-dias takes a value", () => {
  const p = parseArgs(["--revisar", "https://a.example/1", "--max-dias", "14"]);
  assert.strictEqual(p.opts["max-dias"], "14");
});
t("without the language packs the English pages are still understood, the other languages are not", () => {
  const code = `const m = require(${JSON.stringify(__dirname + "/buscar-empleos.cjs")});
    const age = (text) => m.postingAge({ text }, "2030-03-31").age_days, dead = (text) => !!m.deadReason({ status: 200, text: text + " w".repeat(200) }, "other");
    console.log(JSON.stringify([age("Posted 3 weeks ago"), age("Posted today"), dead("This listing has ended."), age(${JSON.stringify(ES.ago_two_weeks)}), dead(${JSON.stringify(ES.closed_ad)})]));`;
  const r = require("child_process").spawnSync(process.execPath, ["-e", code], { encoding: "utf8", env: { ...process.env, AIBRIDGE_LOCALES_DIR: __dirname + "/no-such-folder" } });
  assert.deepStrictEqual(JSON.parse(r.stdout), [21, 0, true, null, false]);
});
t("a posting that bans AI is not excluded for naming it; one that asks for it still is", () => {
  const ex = makeExcluder(["ai", "generative", ES.ai_short, ES.ai_long, "3d"]);
  for (const s of ["No AI use; we do not condone any use of generative AI.", "An AI-free studio.", "Hand-drawn only, without any AI tools.",
    "AI art is not allowed.", "We don't accept generative AI.", ...ES.ai_banned]) assert.strictEqual(ex(s), null, s);
  assert.strictEqual(makeExcluder(RU.ai_banned.length ? ["ai", "\u0438\u0438"] : [])(RU.ai_banned[0]), null);
  assert.strictEqual(ex("No AI art in final assets, but we use AI daily."), "ai");
  assert.strictEqual(ex("We do not only use AI, we build it."), "ai");
  assert.strictEqual(ex("No AI use. 3D artist wanted."), "3d");
  assert.strictEqual(ex("No 3D needed."), "3d");
  const why = ex("No AI here. Later: our AI Artist team.", true);
  assert.ok(/AI Artist/.test(why.ctx), why.ctx);
});

console.log(`buscar_empleos_selftest: ${n} groups OK`);
