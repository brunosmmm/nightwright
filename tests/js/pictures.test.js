"use strict";
// SPEC-0796: the pictures of a spec or idea (static/pictures.js): the stamp, where the boxes go,
// the three drawings and their arrows. Assertions compare text and plain values.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { Document, Element } = require("./fakedom.js");

const FILE = path.join(__dirname, "..", "..", "src", "nightwright", "agentic", "dashboard", "static", "pictures.js");
const P = require(FILE);

Object.defineProperty(Element.prototype, "offsetWidth", {
  configurable: true,
  get() {
    if (this.classList.contains("g")) return this.doc.shut && this.doc.shut(this) ? 0 : 600;
    return this.textContent.length * 6;
  },
});

/* a box sits where its grid place says, 100 by 100 per half column and row */
function doc() {
  const d = new Document([]);
  d.layout = (e) => {
    const rect = (left, top, width, height) => ({ left, top, width, height, right: left + width, bottom: top + height });
    if (e.classList.contains("g")) return rect(0, 0, 1200, 500);
    if (e.classList.contains("bx")) return rect((parseInt(e.style.gridColumn, 10) - 1) * 100 + 20, (Number(e.style.gridRow) - 1) * 100, 160, 40);
    return rect(parseFloat(e.style.left), parseFloat(e.style.top), e.offsetWidth, 12);
  };
  return d;
}

const has = (c) => (e) => e.classList.contains(c);
const texts = (list) => list.map((e) => e.textContent);
const tag = (t) => (e) => e.tag === t;
const places = (r) => Object.fromEntries(r.at);
const links = (...pairs) => pairs.map((p) => [p[0], p[1]]);

function drawn(picture, d = doc()) {
  const made = P.createPictures(d).drawing(picture);
  made.wire();
  const all = made.node.all();
  return { d, made, frame: made.node, all, boxes: all.filter(has("bx")),
           lines: () => made.node.find((e) => e.tag === "path" && /^w\b/.test(e.attrs.class)),
           tips: () => made.node.find((e) => e.tag === "path" && /^tp\b/.test(e.attrs.class)),
           labels: () => made.node.find(has("lb")) };
}

const change = (more) => ({ type: "design change", title: "t", parts: [
  { name: "Launcher", says: "starts", file: "a/runner.py" },
  { name: "Wrapper", mark: "changed", says: "starts inside", file: "runproc.py" },
  { name: "Tmp", mark: "new", says: "own folder", file: "src/private/" },
  { name: "Old", mark: "removed" }],
  links: [["Launcher", "Wrapper", "starts"], ["Wrapper", "Tmp", "sets up"], ["Wrapper", "Old"]], ...more });

test("the stamp says the stage", () => {
  assert.deepEqual(["sketch", "planned", "built"].map(P.stamp), ["Sketch, before the spec", "As planned", "As built"]);
});

/* the literal places are layout.py's for the same input */
test("layout: a chain goes left to right, a wide row splits and centers, crossings are fewest", () => {
  assert.deepEqual([places(P.layout(["a", "b", "c"], links("ab", "bc"))), P.layout(["a", "b", "c"], links("ab", "bc")).cols],
                   [{ a: [1, 1], b: [3, 1], c: [5, 1] }, 3]);
  const names = ["top", "one", "two", "three", "four", "five"];
  const wide = P.layout(names, names.slice(1).map((n) => ["top", n]));
  assert.deepEqual([places(wide), wide.cols],
                   [{ top: [4, 1], one: [1, 2], two: [3, 2], three: [5, 2], four: [7, 2], five: [4, 3] }, 4]);
  const some = P.layout(["a", "b", "c", "d", "e"], links("ad", "bc", "ed", "be"));
  assert.deepEqual([places(some), some.cols], [{ b: [3, 1], a: [1, 2], e: [3, 2], c: [5, 2], d: [3, 3] }, 3]);
});

test("layout ends on cyclic links, is the same on a second call and leaves its input alone", () => {
  const names = ["a", "b", "c", "d"], round = links("ab", "bc", "ca", "cd");
  const before = JSON.stringify([names, round]);
  const first = P.layout(names, round);
  assert.deepEqual(places(first), { a: [3, 1], b: [3, 2], c: [3, 3], d: [3, 4] });
  assert.deepEqual(places(P.layout(names, round)), places(first));
  assert.equal(JSON.stringify([names, round]), before);
  assert.equal(Object.keys(places(P.layout(["a", "b"], links("ab", "ba")))).length, 2);
  assert.deepEqual(places(P.layout(["__proto__", "constructor"], [["__proto__", "constructor"]]))["constructor"], [3, 1]);
});

test("a design change: marked boxes say what they are, the others are dimmed to their name", () => {
  const got = drawn(change());
  assert.deepEqual(got.boxes.map((b) => b.classList.toString()),
                   ["bx dim", "bx mk mk-changed", "bx mk mk-new", "bx mk mk-removed"]);
  assert.deepEqual(texts(got.boxes), ["Launcher", "Wrapper Changedstarts insiderunproc.py", "Tmp Newown folderprivate", "Old Removed"]);
  assert.ok(got.frame.find(has("g"))[0].classList.contains("chg"));
  assert.deepEqual(texts(got.labels()), ["starts", "sets up"]);
  assert.deepEqual([got.lines().length, got.tips().length], [3, 3]);
  assert.ok(got.boxes.every((b) => /^\d+ \/ span 2$/.test(b.style.gridColumn) && Number(b.style.gridRow) >= 1));
});

test("with no mark every box shows what it has and nothing is dimmed; `inside` draws nothing", () => {
  const parts = change().parts.slice(0, 3).map(({ mark, ...p }) => p);
  const got = drawn(change({ parts, links: [["Launcher", "Wrapper"]], inside: "Agent runs" }));
  assert.deepEqual(texts(got.boxes), ["Launcherstartsrunner.py", "Wrapperstarts insiderunproc.py", "Tmpown folderprivate"]);
  assert.deepEqual(got.boxes.map((b) => b.classList.toString()), ["bx", "bx", "bx"]);
  assert.ok(!got.frame.find(has("g"))[0].classList.contains("chg"));
  assert.equal(got.frame.textContent.includes("Agent runs"), false);
  assert.deepEqual(got.lines().map((p) => p.attrs.class), ["w"]);
  assert.equal(got.labels().length, 0);
  assert.equal(drawn(change({ links: undefined })).lines().length, 0);
});

test("stored data: square boxes with where, fields and the mark, and the links", () => {
  const got = drawn({ type: "stored data", title: "t", records: [
    { name: "Idea", where: "ideas file", fields: ["title", "open questions"] },
    { name: "Spec", where: "docs/specs", fields: ["design"], mark: "changed" },
    { name: "Run" }], links: [["Idea", "Spec", "becomes"], ["Spec", "Run", "has many"]] });
  assert.ok(got.boxes.every(has("ent")));
  assert.deepEqual(texts(got.boxes), ["Ideaideas filetitleopen questions", "Spec Changeddocs/specsdesign", "Run"]);
  assert.deepEqual(got.boxes.map(has("mk")), [false, true, false]);
  assert.deepEqual(got.boxes.map(has("dim")), [true, false, true]);
  assert.deepEqual(texts(got.boxes[0].find(tag("li"))), ["title", "open questions"]);
  assert.equal(got.boxes[2].find(tag("ul")).length, 0);
  assert.deepEqual(texts(got.labels()), ["becomes", "has many"]);
});

test("order of events: a column per actor, arrows, notes, marked and removed steps", () => {
  const got = drawn({ type: "order of events", title: "t", actors: ["Queue", "Writer", "You"], steps: [
    { from: "Queue", to: "Writer", says: "starts it" },
    { from: "You", to: "Queue", says: "asks", mark: "new" },
    { at: "Writer", says: "keeps writing" },
    { at: "Queue", says: "stops", mark: "changed" },
    { at: "You", says: "waits", mark: "removed" },
    { from: "Writer", to: "You", says: "old way", mark: "removed" }] });
  const actors = got.all.filter(tag("b")), rails = got.all.filter(tag("s")), steps = got.all.filter(tag("p"));
  assert.deepEqual(actors.map((b) => [b.textContent, b.style.gridColumn]), [["Queue", "1"], ["Writer", "2"], ["You", "3"]]);
  assert.deepEqual(rails.map((s) => s.style.gridRow), ["2 / 8", "2 / 8", "2 / 8"]);
  assert.deepEqual(steps.map((p) => [p.classList.toString(), p.style.gridColumn, p.style.gridRow]), [
    ["ar r", "1 / 3", "2"], ["ar l hot", "1 / 4", "3"], ["nt", "2", "4"], ["nt end", "1", "5"],
    ["nt end gone", "3", "6"], ["ar r hot gone", "2 / 4", "7"]]);
  assert.deepEqual(texts(steps), ["starts it", "asks", "keeps writing", "stops", "waits", "old way"]);
  assert.deepEqual([steps[0].style["--w"], steps[1].style["--w"]], ["2", "3"]);
});

test("every link has its arrow and label: down, up a cycle, past rows and along a chain", () => {
  const parts = ["a", "b", "c", "d"].map((name) => ({ name }));
  const tall = drawn({ type: "design change", title: "t", parts,
    links: [["a", "b", "ab"], ["b", "c", "bc"], ["c", "d", "cd"], ["d", "a", "up"], ["a", "c", "skips"]] });
  assert.deepEqual([tall.lines().length, tall.tips().length], [5, 5]);
  assert.deepEqual(texts(tall.labels()).sort(), ["ab", "bc", "cd", "skips", "up"]);
  const chain = drawn({ type: "design change", title: "t", parts: parts.slice(0, 3),
    links: [["a", "b", "go"], ["b", "a", "back"], ["b", "c", "on"], ["a", "c", "past"]] });
  assert.ok(chain.frame.find(has("g"))[0].classList.contains("chain"));
  assert.deepEqual([chain.lines().length, chain.tips().length], [4, 4]);
  assert.deepEqual(texts(chain.labels()).sort(), ["back", "go", "on", "past"]);
  const ds = chain.lines().map((p) => p.attrs.d);
  assert.equal(new Set(ds).size, 4);
  assert.notEqual(ds[0].split(" ")[1].split("H")[0], ds[1].split(" ")[1].split("H")[0]);   /* two heights */
});

test("a second wire replaces the arrows; a hidden drawing waits until it is shown", () => {
  const got = drawn(change());
  got.made.wire();
  assert.deepEqual([got.lines().length, got.labels().length, got.frame.find(tag("svg")).length], [3, 2, 1]);
  const d = doc();
  let hidden = true;
  d.shut = () => hidden;
  const later = drawn(change(), d);
  assert.deepEqual([later.frame.find(tag("svg")).length, later.labels().length], [0, 0]);
  hidden = false;
  later.made.wire();
  assert.deepEqual([later.lines().length, later.labels().length], [3, 2]);
});

const block = (pictures) => ({ part: "Queue", pictures });
const section = (content, folds = new Set(), d = doc()) =>
  P.createPictures(d).section(content, "planned", folds, (e) => e);

test("a block: the first picture with its title, type and stamp, the second a closed fold", () => {
  const two = block([change({ title: "one" }), change({ type: "design change", title: "two" })]);
  assert.equal(section(block([])), null);
  const one = section(block([change({ title: "one" })]));
  assert.equal(one.node.find(tag("h2"))[0].textContent, "one");
  assert.equal(one.node.find(has("muted"))[0].textContent, "Change to the design. As planned.");
  assert.equal(one.node.find(tag("details")).length, 0);
  const folds = new Set(), both = section(two, folds);
  const fold = both.node.find(tag("details"))[0];
  assert.equal(fold.children[0].textContent, "Also: two Change to the design");
  assert.ok(!fold.open);
  const types = ["stored data", "order of events"].map((type) => section(block([
    type === "stored data" ? { type, title: "d", records: [{ name: "a" }, { name: "b" }] }
      : { type, title: "o", actors: ["a", "b"], steps: [] }])).node.find(has("muted"))[0].textContent);
  assert.deepEqual(types, ["Data model. As planned.", "Order of events. As planned."]);
});

test("opening the second fold draws its arrows and labels, and the fold is remembered", () => {
  const d = doc();
  let fold = null;
  d.shut = (g) => !!fold && fold.contains(g) && !fold.open;
  const folds = new Set();
  const got = section(block([change(), change({ title: "two" })]), folds, d);
  fold = got.node.find(tag("details"))[0];
  got.wire();
  assert.deepEqual([fold.find(tag("svg")).length, fold.find(has("lb")).length], [0, 0]);
  fold.open = true;
  fold.fire("toggle");
  assert.deepEqual([fold.find((e) => e.tag === "path" && /^w\b/.test(e.attrs.class)).length, fold.find(has("lb")).length], [3, 2]);
  assert.deepEqual([...folds], ["second"]);
  assert.ok(section(block([change(), change()]), folds).node.find(tag("details"))[0].open);
  fold.open = false;
  fold.fire("toggle");
  assert.deepEqual([...folds], []);
});

test("HTML in author text shows as characters; no markup or style attribute is written", () => {
  const bad = '<img src=x onerror="alert(1)">';
  const d = doc();
  const made = [
    change({ title: bad, parts: [{ name: bad, mark: "new", says: bad, file: bad }, { name: "b" }], links: [[bad, "b", bad]] }),
    { type: "stored data", title: bad, records: [{ name: bad, where: bad, fields: [bad] }, { name: "b" }] },
    { type: "order of events", title: bad, actors: [bad, "b"], steps: [{ from: bad, to: "b", says: bad }, { at: bad, says: bad }] },
  ].map((p) => section(block([p, p]), new Set(), d));
  made.forEach((m) => { m.wire(); assert.ok(m.node.textContent.includes(bad)); });
  assert.equal(d.created.filter(tag("img")).length, 0);
  assert.equal(d.attrWrites.filter((w) => w[1] === "style").length, 0);
  const source = fs.readFileSync(FILE, "utf-8");
  assert.deepEqual(["innerHTML", "insertAdjacentHTML", 'setAttribute("style"'].filter((t) => source.includes(t)), []);
});

/* SPEC-0800 */
test("the system map: kinds, pale and selected boxes, buttons that select, and an arrow for each link", () => {
  const d = doc(), pressed = [], kept = [];
  const items = [{ name: "A", does: "a does", kind: "part", count: 2, file: "a.py", selected: true },
                 { name: "S", does: "keeps", kind: "store" }, { name: "O", does: "far", kind: "outside" },
                 { name: "P", does: "hidden", kind: "part", pale: true, file: "p.py" }];
  const made = P.createPictures(d).map(items, [["A", "S", "writes"], ["A", "O", ""], ["P", "A", "asks"]],
                                       (n) => pressed.push(n), (node, key) => kept.push(key));
  made.wire();
  const boxes = made.node.find(has("bx"));
  assert.deepEqual(boxes.map((b) => [b.tag, b.textContent]), [["button", "Aa doesa.py2 in progress"],
    ["button", "Skeeps"], ["div", "Ofar"], ["div", "P"]]);
  assert.deepEqual(boxes.map((b) => ["store", "out", "dim"].filter((c) => b.classList.contains(c))),
                   [[], ["store"], ["out"], ["dim"]]);
  assert.deepEqual(boxes.map((b) => b.attrs["aria-current"]), ["true", undefined, undefined, undefined]);
  assert.deepEqual(kept, ["map:A", "map:S"]);
  boxes.forEach((b) => b.click());
  assert.deepEqual(pressed, ["A", "S"]);
  const lines = () => made.node.find((e) => e.tag === "path" && /^w\b/.test(e.attrs.class));
  assert.equal(lines().length, 3);
  assert.ok(lines().every((p) => p.attrs.class === "w"));       /* no link is greyed */
  assert.deepEqual(texts(made.node.find(has("lb"))).sort(), ["asks", "writes"]);
  made.wire();
  assert.equal(lines().length, 3);                              /* drawn again, not twice */
  assert.ok(made.node.classList.contains("frame"));
});

test("a picture's link to the system map stands in its caption, the second one's inside its fold", () => {
  const d = doc(), seen = [];
  const see = (p) => { seen.push(p.title); const a = d.createElement("a"); a.classList.add("see"); return a; };
  const out = P.createPictures(d).section({ pictures: [change({ title: "one" }), change({ title: "two" })] },
                                          "built", new Set(), (s) => s, see).node;
  assert.deepEqual(seen, ["one", "two"]);
  const caption = out.find(tag("figcaption"))[0], fold = out.find(tag("details"))[0];
  assert.equal(caption.find(has("see")).length, 1);
  assert.deepEqual(fold.children.map((c) => c.tag), ["summary", "a", "div"]);
  const none = P.createPictures(d).section({ pictures: [change()] }, "built", new Set(), (s) => s, () => null).node;
  assert.equal(none.find(has("see")).length, 0);
});

/* SPEC-0801: what a narrow screen's rules read */
const narrow = (pairs, names) => {
  const parts = (names || [...new Set(pairs.flatMap((p) => [p[0], p[1]]))]).map((name) => ({ name }));
  const got = drawn({ type: "design change", title: "t", parts, links: pairs });
  const g = got.frame.find(has("g"))[0];
  return { u: g.style["--u"], c: got.boxes.map((b) => b.style["--c"]).join(" "),
           cls: ["few", "one", "lane"].filter((c) => g.classList.contains(c)).join(" "),
           place: got.boxes.map((b) => b.style.gridColumn) };
};

/* SPEC-0805 */
test("placing by rows: empty places stay empty, a row with nothing drawn leaves no gap", () => {
  const got = P.placeRows(["a", "b", "c"], [["a", "", "b"], ["gone", ""], [], ["", "c"]]);
  assert.deepEqual(places(got), { a: [1, 1], b: [5, 1], c: [3, 2] });    /* half columns, not centered */
  assert.equal(got.cols, 3);
  assert.equal(P.placeRows(["a"], [["", "", "", "a"]]).cols, 4);
  assert.deepEqual(places(P.placeRows(["a"], [["", "a"]])), { a: [3, 1] });
  assert.deepEqual(places(P.placeRows(["a", "b"], [["a"], ["a", "b"]])), { a: [1, 1], b: [3, 2] });
});

test("placing by rows: names the rows do not hold follow below, four in a row, in drawn order", () => {
  const got = P.placeRows(["u", "a", "v", "w", "x", "y"], [["", "a"]]);
  assert.deepEqual(places(got), { a: [3, 1], u: [1, 2], v: [3, 2], w: [5, 2], x: [7, 2], y: [1, 3] });
  assert.equal(got.cols, 4);
  assert.deepEqual(places(P.placeRows(["a", "b"], [["gone"]])), { a: [1, 1], b: [3, 1] });   /* no empty row */
});

const system = (links, rows, show) => {
  const items = ["A", "B", "C"].map((name) => ({ name, kind: "part" }));
  const made = P.createPictures(doc()).map(items, links, () => {}, () => {}, show, rows);
  made.wire();
  return { g: made.node.find(has("g"))[0],
           at: made.node.find(has("bx")).map((b) => [b.style.gridColumn, b.style.gridRow]),
           lines: made.node.find((e) => e.tag === "path" && /^w\b/.test(e.attrs.class)).map((p) => p.attrs.d),
           labels: texts(made.node.find(has("lb"))) };
};

test("the system map: rows place the boxes, without them `layout` does", () => {
  const uses = [["A", "B", "to b"], ["B", "C", "to c"]];
  const by = system(uses, [["C"], ["B", "A"]]);
  assert.deepEqual(by.at, [["3 / span 2", "2"], ["1 / span 2", "2"], ["1 / span 2", "1"]]);
  const at = P.layout(["A", "B", "C"], uses).at;
  assert.deepEqual(system(uses, null).at, ["A", "B", "C"].map((n) => [at.get(n)[0] + " / span 2", String(at.get(n)[1])]));
  assert.ok(by.g.classList.contains("map"));
  const picture = drawn(change()).frame.find(has("g"))[0];
  assert.ok(!picture.classList.contains("map"));                         /* a spec's picture is not one */
});

test("the system map: neighbors in a row are joined by one straight horizontal line", () => {
  const got = system([["A", "B", "to b"], ["C", "B", "back"]], [["A", "B", "C"]]);
  assert.equal(got.lines.length, 2);
  got.lines.forEach((d) => assert.match(d, /^M[\d.]+ [\d.]+H[\d.]+$/));
});

test("the system map: only shown links get an arrow and a label, and the places count all links", () => {
  const uses = [["A", "B", "to b"], ["B", "C", "to c"], ["C", "A", "up"]];
  const all = system(uses, null), some = system(uses, null, uses.slice(0, 1));
  assert.deepEqual([some.lines.length, some.labels], [1, ["to b"]]);
  assert.deepEqual(some.at, all.at);
  assert.deepEqual(["map", "chain", "few", "one", "lane"].map((c) => some.g.classList.contains(c)),
                   ["map", "chain", "few", "one", "lane"].map((c) => all.g.classList.contains(c)));
});

test("a narrow screen gets the occupied columns, each box's place in them and the classes", () => {
  const shape = narrow(links("ac", "bc", "cd"));                    /* the names are a, c, b, d */
  assert.deepEqual([shape.u, shape.c, shape.cls], ["2", "1 2 3 2", "few"]);
  assert.deepEqual(shape.place, ["2 / span 2", "3 / span 2", "4 / span 2", "3 / span 2"]);
  const chain = narrow(links("ab", "ba"));
  assert.deepEqual([chain.u, chain.c, chain.cls], ["2", "1 3", "few"]);
  const skip = narrow(links("ab", "bc", "cd", "ac"));
  const up = narrow(links("ab", "bc", "cd", "da"));
  const column = narrow(links("ab", "bc", "cd"));
  assert.deepEqual([skip.u, skip.c, skip.cls], ["1", "1 1 1 1", "few one lane"]);
  assert.deepEqual([up.cls, column.cls], ["few one lane", "few one"]);
  const rows = narrow(links("ax", "ay", "xz", "yz", "zd", "ad"));   /* a, x, y, z, d */
  assert.deepEqual([rows.u, rows.c, rows.cls], ["2", "2 1 3 2 2", "few lane"]);
  const wide = narrow(links("ab", "ac", "ad"));
  assert.deepEqual([wide.u, wide.c, wide.cls], ["3", "3 1 3 5", ""]);
});

test("SPEC-0808: the records of a project: a `where` of none is not drawn, empty rows place automatically", () => {
  const items = ["A", "B", "C"].map((name) => ({ name, where: "none", fields: [] }));
  const spots = (rows) => {
    const made = P.createPictures(doc()).records(items, [["A", "B", "x"]], rows);
    return made.node.find(has("bx")).map((b) => [b.textContent, b.style.gridColumn, b.style.gridRow]);
  };
  const auto = P.layout(["A", "B", "C"], [["A", "B", "x"]]).at;
  const placed = ["A", "B", "C"].map((n) => [n, auto.get(n)[0] + " / span 2", String(auto.get(n)[1])]);
  assert.deepEqual(spots([]), placed);
  assert.deepEqual(spots(undefined), placed);
  assert.deepEqual(spots([["", "", "C"], ["B"]]), [["A", "1 / span 2", "3"], ["B", "1 / span 2", "2"], ["C", "5 / span 2", "1"]]);
});

/* SPEC-0815: backtick text as code, and no sideways step under 12 px */
const run = (text, code = false) => ({ code, text });
const codes = (under) => texts(under.find((e) => e.tag === "code" && e.classList.contains("in")));

test("codeRuns: pairs are code; a lone backtick and an empty pair stay as written; HTML is text", () => {
  assert.deepEqual(P.codeRuns("The `boardwright` command"), [run("The "), run("boardwright", true), run(" command")]);
  assert.deepEqual(P.codeRuns("`a``b`"), [run("a", true), run("b", true)]);
  assert.deepEqual(P.codeRuns("one ` alone"), [run("one ` alone")]);
  assert.deepEqual(P.codeRuns("`x` and ` y"), [run("x", true), run(" and ` y")]);
  assert.deepEqual(P.codeRuns("``"), [run("``")]);
  assert.deepEqual(P.codeRuns("an `` empty pair and `word`"), [run("an `` empty pair and "), run("word", true)]);
  assert.deepEqual(P.codeRuns("`<img>` <b>"), [run("<img>", true), run(" <b>")]);
  assert.deepEqual(P.codeRuns(""), []);
});

test("backtick text is a code element in a map box, a picture's boxes and a label", () => {
  const d = doc();
  const made = P.createPictures(d).map(
    [{ name: "`nm` line", does: "The `cmd` command, `` and `", kind: "part", file: "a.py" },
     { name: "B", does: "`<img src=x>`", kind: "part" }],
    [["`nm` line", "B", "runs `go`"]], () => {}, () => {});
  made.wire();
  const boxes = made.node.find(has("bx")), label = made.node.find(has("lb"))[0];
  assert.equal(boxes[0].textContent, "nm lineThe cmd command, `` and `a.py");
  assert.deepEqual(codes(boxes[0]), ["nm", "cmd"]);
  assert.deepEqual(texts(boxes[0].find((e) => e.tag === "code" && !e.classList.contains("in"))), ["a.py"]);
  assert.deepEqual([boxes[1].textContent, codes(boxes[1])], ["B<img src=x>", ["<img src=x>"]]);
  assert.deepEqual([label.textContent, codes(label)], ["runs go", ["go"]]);
  assert.equal(d.created.filter(tag("img")).length, 0);

  const kept = drawn({ type: "stored data", title: "t", records: [
    { name: "`Run`", where: "in `runs/`", fields: ["its `id`", "`state`"], mark: "new" }, { name: "B" }] });
  assert.equal(kept.boxes[0].textContent, "Run Newin runs/its idstate");
  assert.deepEqual(codes(kept.boxes[0]), ["Run", "runs/", "id", "state"]);

  const designed = drawn(change({ parts: [{ name: "`A`", mark: "new", says: "runs `x`" }, { name: "B" }],
                                  links: [["`A`", "B"]] }));
  assert.deepEqual(codes(designed.boxes[0]), ["A", "x"]);
});

/* each box 100 by 40 where `at` says, by name; `rows` decides which links pass a row */
function shaped(rows, at, uses) {
  const d = doc(), plain = d.layout;
  d.layout = (e) => {
    if (!e.classList.contains("bx")) return plain(e);
    const [left, top] = at[e.textContent];
    return { left, top, width: 100, height: 40, right: left + 100, bottom: top + 40 };
  };
  const items = Object.keys(at).map((name) => ({ name, kind: "part" }));
  const made = P.createPictures(d).map(items, uses, () => {}, () => {}, undefined, rows);
  made.wire();
  return { lines: made.node.find((e) => e.tag === "path" && /^w\b/.test(e.attrs.class)).map((p) => p.attrs.d),
           tips: made.node.find((e) => e.tag === "path" && /^tp\b/.test(e.attrs.class)).map((p) => p.attrs.d),
           labels: made.node.find(has("lb")) };
}

/* the sideways places of a path: where it starts and every place it steps to */
const xs = (d) => [...d.matchAll(/[MH]([\d.]+)/g)].map((m) => Number(m[1]));

test("a line past a row with a free way is straight: down, up, and in the other lanes", () => {
  const rows = [["A", "", "B", "", "E"], ["", "M"], ["C", "", "D", "", "F"]];
  const items = ["A", "B", "E", "M", "C", "D", "F"].map((name) => ({ name, kind: "part" }));
  const made = P.createPictures(doc()).map(items, [["A", "C", "ab"], ["D", "B", "up"], ["E", "F", "ef"]],
                                           () => {}, () => {}, undefined, rows);
  made.wire();
  const paths = (cls) => made.node.find((e) => e.tag === "path" && e.attrs.class === cls).map((p) => p.attrs.d);
  assert.deepEqual(paths("w"), ["M148 40V49H148V180H148V195", "M552.5 45V58H552.5V171H552.5V200",
                                "M957 40V67H957V162H957V195"]);
  assert.deepEqual(paths("tp"), ["M148 200l-4 -7h8z", "M552.5 40l-4 7h8z", "M957 200l-4 -7h8z"]);
  /* the label stands at the free place, as before */
  assert.deepEqual(made.node.find(has("lb")).map((l) => [l.textContent, l.style.left]),
                   [["ab", "148px"], ["up", "552.5px"], ["ef", "957px"]]);
});

const PAST = [["A"], ["M"], ["C"]];
/* A starts its line at x 100; C ends it at `end`; M covers `m` to `m + 100` in the row between */
const past = (end, m) => shaped(PAST, { A: [20, 0], M: [m, 100], C: [end - 82, 200] }, [["A", "C", "past"]]);

test("a line that has to go around a box keeps both steps", () => {
  const got = past(102, 20);
  assert.deepEqual(got.lines, ["M100 40V49H128V180H102V195"]);
  assert.deepEqual(got.tips, ["M102 200l-4 -7h8z"]);
  assert.equal(got.labels[0].style.left, "128px");
});

test("past a row only the end within 12 px of the free place moves onto it", () => {
  assert.deepEqual(past(136, 40).lines, ["M100 40V49H148V180H136V195"]);       /* 12 px: kept */
  assert.deepEqual(past(137, 40).lines, ["M100 40V49H148V180H148V195"]);       /* 11 px: moved */
  assert.deepEqual(past(137, 40).tips, ["M148 200l-4 -7h8z"]);
  const up = (a) => shaped(PAST, { A: [a, 0], M: [40, 100], C: [18, 200] }, [["C", "A", "up"]]);
  assert.deepEqual(up(56).lines, ["M136 45V49H148V180H100V200"]);              /* the start, 12 px: kept */
  assert.deepEqual(up(57).lines, ["M148 45V49H148V180H100V200"]);              /* 11 px: moved */
  assert.deepEqual(up(57).tips, ["M148 40l-4 7h8z"]);                          /* and its head with it */
});

test("past a row, ends under 12 px apart both take a free place under 12 px from their middle", () => {
  assert.deepEqual(past(110, 8).lines, ["M116 40V49H116V180H116V195"]);        /* middle 105, 11 away */
  assert.deepEqual(past(108, 8).lines, ["M100 40V49H116V180H116V195"]);        /* middle 104, 12 away */
});

test("past a row, ends 12 px or more apart do not both move for a free place near their middle", () => {
  assert.deepEqual(past(120, 2).lines, ["M100 40V49H112V180H112V195"]);         /* 20 apart, middle 2 away */
  assert.deepEqual(past(112, 8).lines, ["M100 40V49H116V180H116V195"]);         /* 12 apart, middle 10 away */
});

test("between neighboring rows a step under 12 px is drawn straight, a larger one is kept", () => {
  const next = (x) => xs(shaped([["A"], ["C"]], { A: [20, 0], C: [x, 100] }, [["A", "C", "ab"]]).lines[0]);
  assert.deepEqual(next(31), [81, 81]);
  assert.deepEqual(next(9), [59, 59]);
  assert.deepEqual(next(32), [70, 82]);
  assert.deepEqual(next(8), [70, 58]);
});
