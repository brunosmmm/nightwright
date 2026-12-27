"""Build the mockup: the Ideas page mockup with pictures in it.

    python3 docs/design/spec-pictures/build.py DATA.json SCREEN.jpg OUT.html [AGENTS.js]

The data holds real idea text of every project, so neither it nor the built page is committed."""
import base64
import pathlib
import sys

here = pathlib.Path(__file__).parent
ideas = here.parent / "ideas-page"
css = here.parents[2] / "src/nightwright/agentic/dashboard/static/app.css"
js, page = (ideas / "mock.js").read_text(), (ideas / "template.html").read_text()
# every patch must match exactly once: the Ideas page itself stays as it was approved
JS = [
    ("n:80, plan:null, g:null}", "n:80, plan:null, g:null, map:null}"),
    ('function paintReader() { const', 'function paintReader() { if (S.map) { document.body.classList.add("reading"); return paintMap(); } const'),
    ("i ? paintIdea(i) : paintOver(); }", "i ? paintIdea(i) : paintOver(); wires(); }"),
    ("function route() {", "function route() { S.map = null;"),
    ("<h1>${esc(i.title)}</h1>${path(i)}", "<h1>${esc(i.title)}</h1>${where(i)}${path(i)}"),
    ('<div class="cols"><div class="text">', '<div class="cols"><div class="text">${picturesOf(i)}'),
    ('<div class="over"><h1>${S.p===null?"What changed lately":"What changed lately in "+esc(pname(S.p))}</h1>',
     '<div class="over"><div class="oh"><h1>${S.p===null?"What changed lately":"What changed lately in "+esc(pname(S.p))}</h1>'
     '${S.p===null||S.p==="Meta-Tools"?`<button class="plain" data-map="system">System map</button>`:""}</div>'),
    ('if ("p" in d) project(', 'if (d.map) { S.map = [d.map, d.hi || null]; paintReader(); $("reader").scrollTop = 0; }\n'
     '  else if (d.part) { S.map = ["system", d.part]; const y = $("reader").scrollTop; paintMap(); $("reader").scrollTop = y; document.querySelector(".mapv [aria-current]")?.focus({preventScroll:true}); }\n'
     '  else if (d.act === "unmap") { S.map = null; paintReader(); }\n  else if (S.map && d.ref && BY.has(d.ref) && d.ref === S.id) { S.map = null; paintReader(); }\n  else if ("p" in d) project('),
    ('if (e.key === "Escape") { if (inp)', 'if (e.key === "Escape") { if (S.map) { S.map = null; paintReader(); return; } if (inp)'),
]
for old, new in JS:
    assert js.count(old) == 1, (js.count(old), old)
    js = js.replace(old, new)
screen = "data:image/jpeg;base64," + base64.b64encode(pathlib.Path(sys.argv[2]).read_bytes()).decode()
lib = (here / "pictures.js").read_text() + (here / "pictures-draw.js").read_text().replace('"use strict";', "")
if len(sys.argv) > 4:
    lib += pathlib.Path(sys.argv[4]).read_text()
cut = js.index("addEventListener(\"hashchange\", route); route();")
js = js[:cut] + f'const SCREEN_IMG = "{screen}";\n' + lib.replace('"use strict";', "") + js[cut:]
for mark, text in (("/*APPCSS*/", css.read_text()), ("/*APPJS*/", js),
                   ("/*DATA*/", pathlib.Path(sys.argv[1]).read_text().replace("</", "<\\/"))):
    page = page.replace(mark, text, 1)
note = '<span class="mocknote muted">mockup, real ideas from Dec 27</span>'
assert page.count(note) == 1
page = page.replace(note, """<span class="mocknote muted">mockup, try: <button class="ref" data-map="system">system map</button>, <button class="ref" data-map="agents">pictures by agents</button>,
<a class="ref" data-ref="IDEA-1732" href="#/ideas/IDEA-1732">design change</a>, <a class="ref" data-ref="IDEA-1860" href="#/ideas/IDEA-1860">behavior</a>,
<a class="ref" data-ref="IDEA-1736" href="#/ideas/IDEA-1736">sketch</a>, <a class="ref" data-ref="IDEA-1840" href="#/ideas/IDEA-1840">no picture</a></span>""")
page = page.replace("</style></head>", (here / "pictures.css").read_text() + "</style></head>", 1)
pathlib.Path(sys.argv[3]).write_text(page.replace("<script src-inline>", "<script>"))
