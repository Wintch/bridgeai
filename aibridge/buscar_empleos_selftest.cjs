// Offline checks of buscar-empleos.cjs's pure parts (no browser, no network): node buscar_empleos_selftest.cjs
const assert = require("assert");
const { postingKey, parseArgs, makeExcluder, deadReason, postingText, pickPostingText, postingAge, zeroStreak, requirementText } = require("./buscar-empleos.cjs");
let n = 0; const t = (name, f) => { f(); n++; };

t("same posting on ZonaJobs and Bumeran (two ids, utm query) has one key; another job does not", () => {
  const a = postingKey("https://www.zonajobs.com.ar/empleos/software-engineer-python-ia-remoto-1731-acme-2191997.html");
  const b = postingKey("https://www.bumeran.com.ar/empleos/software-engineer-python-ia-remoto-1731-acme-1118481729.html?utm_source=zonajobs&utm_medium=free");
  assert.strictEqual(a, b);
  assert.notStrictEqual(a, postingKey("https://www.bumeran.com.ar/empleos/backend-software-engineer--java-python-example-co-1118421641.html"));
  assert.notStrictEqual(postingKey("https://ar.linkedin.com/jobs/view/a-1"), postingKey("https://ar.linkedin.com/jobs/view/a-2"));
});
t("long dash is an option, unknown -> error that names --exclude", () => {
  const p = parseArgs(["ilustrador", "—3D", "–render"]);
  assert.deepStrictEqual(p.positional, ["ilustrador"]);
  assert.strictEqual(p.errors.length, 2);
  assert.ok(/--exclude/.test(p.errors[0]));
});
t("known options with values", () => {
  const p = parseArgs(["--excluir", "ai,3d", "concept", "art", "--n", "4", "--json"]);
  assert.deepStrictEqual(p.positional, ["concept", "art"]);
  assert.deepStrictEqual(p.opts, { excluir: "ai,3d", n: "4", json: true });
});
t("the English flags (shown) are read as the older Spanish ones (hidden): same options", () => {
  const en = parseArgs(["--review", "https://a.example/1", "--exclude", "ai", "--require", "remote", "--max-days", "14", "--json", "--text"]);
  const es = parseArgs(["--revisar", "https://a.example/1", "--excluir", "ai", "--requerir", "remote", "--max-dias", "14", "--json", "--texto"]);
  assert.deepStrictEqual(en, es);
  const en2 = parseArgs(["devops", "--zone", "caba", "--portals", "bumeran", "--no-verify", "--no-cache"]);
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
  const p = parseArgs(["--revisar", "https://a.example/1", "https://b.example/2", "--excluir", "ai"]);
  assert.deepStrictEqual(p.positional, ["https://a.example/1", "https://b.example/2"]);
  assert.strictEqual(p.opts.revisar, true);
});
t("a requirement found only in the page title counts (\"Graphic Designer - Remote\", body never says remote)", () => {
  const remote = makeExcluder(["remote", "remoto", "relocation"]);
  const body = "We are looking for a graphic designer to join our marketing team. Figma, Illustrator, 3+ years.";
  assert.ok(!remote(body), "the body alone has no requirement term");
  assert.ok(remote(requirementText(body, "Graphic Designer - Remote at Anyone AI | Himalayas")), "the title brings it");
  assert.ok(!remote(requirementText(body, "Graphic Designer at Anyone AI")), "a title without it still fails");
  assert.ok(!remote(requirementText(body, "")), "no title: as before");
});
t("a requirement matches the opposite way (at least one term present)", () => {
  const has = makeExcluder(["remote", "relocation", "reubicación"]);
  assert.ok(has("We offer relocation support to Montréal"));
  assert.ok(has("Remote (worldwide)"));
  assert.strictEqual(has("On-site in Austin, TX"), null);
  assert.ok(has("Ofrecemos reubicacion"));   // accents folded
});
t("option without value", () => assert.ok(parseArgs(["x", "--zona"]).errors.length === 1));
t("exclusion: whole word, accents, case", () => {
  const ex = makeExcluder(["ai", "IA", "3D", "UI", "inteligencia artificial"]);
  assert.strictEqual(ex("AI Artist - Banco de Talentos"), "ai");
  assert.strictEqual(ex("Diseñador UI/UX"), "ui");
  assert.strictEqual(ex("Ilustrador 3D senior"), "3d");
  assert.strictEqual(ex("Experto en Inteligencía Artificial"), "inteligencia artificial");
  assert.strictEqual(ex("Ilustrador de paisaje, mail y email, Dubai"), null);   // ai inside words is not a hit
  assert.strictEqual(makeExcluder([])("AI Artist"), null);
});
t("dead: status, text, redirect", () => {
  assert.strictEqual(deadReason({ status: 404, text: "x".repeat(500) }, "bumeran"), "HTTP 404");
  assert.ok(deadReason({ status: 200, text: "Environment Concept Artist Seedbound This position has been closed. POSTED OCTOBER 2" + " ".repeat(200) }, "other"));
  assert.ok(!deadReason({ status: 200, text: "We are hiring. Our closed beta needs a position filler for the role of artist. " + "Remote, contract, send your portfolio and rates to join the small team making the game. ".repeat(3) }, "other"));
  assert.ok(/ended/.test(deadReason({ status: 200, text: "This listing has ended. Jobs stay on the board for 45 days." + " ".repeat(200) }, "other")));
  assert.ok(/no longer accepting/i.test(deadReason({ status: 200, text: "No longer accepting applications " + "y".repeat(300), finalUrl: "https://ar.linkedin.com/jobs/view/1" }, "linkedin")));
  assert.ok(/redirects/.test(deadReason({ status: 200, text: "z".repeat(500), finalUrl: "https://ar.linkedin.com/jobs/search" }, "linkedin")));
  assert.ok(/Oferta finalizada|finalizad/i.test(deadReason({ status: 200, text: "Oferta finalizada. " + "w".repeat(300) }, "zonajobs")));
});
t("dead: no evidence -> not dead (alive, anti-bot or network error are 'unchecked')", () => {
  assert.strictEqual(deadReason({ status: 200, text: "Illustrator wanted. ".repeat(40), finalUrl: "https://ar.linkedin.com/jobs/view/9" }, "linkedin"), null);
  assert.strictEqual(deadReason({ error: "net::ERR_TIMED_OUT" }, "x"), null);
  assert.strictEqual(deadReason({ status: 403, text: "Just a moment..." }, "x"), null);
});
t("429/403/5xx are 'could not check', 404/410 are death", () => {
  for (const st of [429, 403, 401, 500, 503]) assert.strictEqual(deadReason({ status: st, text: "x".repeat(500) }, "linkedin"), null);
  assert.strictEqual(deadReason({ status: 410, text: "x".repeat(500) }, "bumeran"), "HTTP 410");
});
t("similar-jobs cards do not count against the posting", () => {
  const ex = makeExcluder(["ai"]), body = "Render Artist. " + "Dibujás y pintás escenarios. ".repeat(20) + "Ofertas de empleo similares\nAI Image Designer";
  assert.strictEqual(ex(body), "ai");              // the whole page would be dropped...
  assert.strictEqual(ex(postingText(body)), null); // ...the posting text alone is clean
  assert.strictEqual(postingText("short Similar jobs x"), "short Similar jobs x");   // a marker near the start is not a cut
  // the posting itself, not the page around it (2026-11-27: a 2D ad excluded for a 3D role in the side list)
  const desc = "2D Game Artist. We make a fantasy roguelike. You paint characters and environments by hand. ".repeat(4);
  const side = "Other openings: 3D Environment Artist (Blender, Unreal). ";
  assert.deepStrictEqual(pickPostingText({ jsonld: "<p>" + desc + "</p>", main: side + desc, body: side + desc }), { text: desc.trim(), from: "jsonld" });
  assert.strictEqual(pickPostingText({ jsonld: "", main: desc + desc, body: side + desc }).from, "main");
  assert.strictEqual(pickPostingText({ jsonld: "short", main: "tiny", body: side + desc }).from, "body");   // stubs fall through
  const ex3d = makeExcluder(["3D"]);
  assert.strictEqual(ex3d(pickPostingText({ jsonld: desc, main: "", body: side + desc }).text), null);   // the side list no longer excludes
  assert.ok(ex3d(pickPostingText({ jsonld: "", main: "", body: side + desc }).text));                   // with only the body, it still would
  assert.strictEqual(postingText("x".repeat(400) + " Related jobs: 3D artist"), "x".repeat(400) + " ");
});
t("zero streak counts different queries in 2 h", () => {
  const now = 10 * 3600 * 1000, h = [{ ts: now - 1000, portal: "zonajobs", query: "a", n: 0 }, { ts: now - 2000, portal: "zonajobs", query: "b", n: 0 },
    { ts: now - 3000, portal: "zonajobs", query: "a", n: 0 }, { ts: now - 4 * 3600 * 1000, portal: "zonajobs", query: "old", n: 0 }, { ts: now - 5, portal: "linkedin", query: "z", n: 0 }];
  assert.strictEqual(zeroStreak(h, "zonajobs", "c", now), 3);   // a, b, and this one; "old" is out of the window, linkedin is another portal
});
t("posting age (hereug 29/11): the board's datePosted first, a past validThrough is expired", () => {
  assert.deepStrictEqual(postingAge({ datePosted: "2026-10-28T10:00:00Z", text: "" }, "2026-11-29"), { posted: "2026-10-28", age_days: 32, expired: false, from: "jsonld" });
  assert.strictEqual(postingAge({ datePosted: "2026-11-20", validThrough: "2026-11-25" }, "2026-11-29").expired, true);
  assert.strictEqual(postingAge({ validThrough: "2026-12-25" }, "2026-11-29").expired, false);
  assert.strictEqual(postingAge({ datePosted: "2027-01-01" }, "2026-11-29").posted, null);   // a date in the future is not trusted
});
t("posting age from the page text in en/es/ru; none -> null, never a guess", () => {
  assert.strictEqual(postingAge({ text: "Retro-futuristic artist · Posted 32 days ago · Remote" }, "2026-11-29").age_days, 32);
  assert.strictEqual(postingAge({ text: "Publicado hace 2 semanas" }, "2026-11-29").age_days, 14);
  assert.strictEqual(postingAge({ text: "Publicado hace un mes" }, "2026-11-29").age_days, 30);
  assert.strictEqual(postingAge({ text: "Опубликовано 5 дней назад" }, "2026-11-29").age_days, 5);
  assert.strictEqual(postingAge({ text: "Posted today by the studio" }, "2026-11-29").age_days, 0);
  assert.strictEqual(postingAge({ text: "Publicado ayer" }, "2026-11-29").posted, "2026-11-28");
  assert.deepStrictEqual(postingAge({ text: "Concept artist, full time, remote" }, "2026-11-29"), { posted: null, age_days: null, expired: false, from: null });
});
t("--max-dias takes a value", () => {
  const p = parseArgs(["--revisar", "https://a.example/1", "--max-dias", "14"]);
  assert.strictEqual(p.opts["max-dias"], "14");
});
console.log(`buscar_empleos_selftest: ${n} groups OK`);
