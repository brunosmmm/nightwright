import pathlib
S=pathlib.Path('static')
def sub(f,*prs):
    p=S/f;t=p.read_text()
    for a,b in prs:
        assert t.count(a)==1,(f,t.count(a),a); t=t.replace(a,b)
    p.write_text(t)
H='''
/* MOCKUP: one name and one project marker everywhere */
function nwPair(r) {
  var i = r.idea_id || null, s = r.spec_id || null;
  if (!i && !s) return null;
  return i && s ? i + " / " + s : i ? i + ", no spec yet" : s;
}
function nwPj(p) { return p ? " pj pj-" + String(p).toLowerCase().replace(/[^a-z]/g, "") : ""; }
'''
sub('home.js',
 ('function shortId(r) {',H+'function shortId(r) {'),
 ('  return r.spec_id || label || r.campaign || "-";','  return nwPair(r) || label || r.campaign || "-";'),
 ('el("span", "r", [el("b", "nw1", c.id), el("span", "mu sm nw1", c.project),','el("span", "r", [el("b", "nw1" + nwPj(c.project), c.id),'),
 ('el("span", "r sm", [el("b", "nw1", c.id), el("span", "mu el", c.project),','el("span", "r sm", [el("b", "nw1" + nwPj(c.project), c.id),'),
 ('''    return trig("q", q.key, [el("span", "n", q.pos), two ?
      el("span", "tx", [el("span", "el", q.title), el("span", "el sm " + tone, long)]) :''','''    var qid = q.id.replace(", no spec yet", "");
    long = long.replace(", no spec yet", ""); short = String(short).replace(", no spec yet", "");
    return trig("q", q.key, [el("span", "n", q.pos), two ? null : el("span", "sm nw1 qid" + nwPj(q.project), qid), two ?
      el("span", "tx", [el("span", "el", q.title), el("span", "el sm", [el("span", "qid" + nwPj(q.project), qid + "\\u00a0 "), el("span", tone, long)])]) :'''),
 ('''el("span", "n", outcome(d)), two ?
      el("span", "tx", [el("span", "el", titleOf(d)), aged("el sm mu", age, "", " ago" + cost)]) :''','''el("span", "n", outcome(d)), two ? null : el("span", "sm nw1 qid" + nwPj(d.project), shortId(d)), two ?
      el("span", "tx", [el("span", "el", titleOf(d)), el("span", "el sm", [el("span", "qid" + nwPj(d.project), shortId(d) + "\\u00a0 "), aged("mu", age, "", " ago" + cost)])]) :'''),
 ('''el("b", "", "! Needs you"), " \\u00a0" + (item.campaign ?''','''el("b", "", "! Needs you"), " \\u00a0", el("span", nwPj((row && row.project) || item.project).trim(), ""), "" + (item.campaign ?'''))
sub('runpage.js',('label: s ? s.label || doc.campaign : doc.campaign,','label: s ? s.pair || s.label || doc.campaign : doc.campaign, project: s ? s.project || "" : "",'))
sub('app.js',
 ('[el("strong", "ident-label", i.label),','[el("strong", "ident-label pj pj-" + String(i.project).toLowerCase().replace(/[^a-z]/g, ""), i.label),'),
 ('  function specNo(id) { return String(id).replace(/^SPEC-/, ""); }','''  var pairOf = new Map();
  function specNo(id) { return pairOf.get(id) || String(id); }
  function pjc(r) { return " pj pj-" + String(r.project).toLowerCase().replace(/[^a-z]/g, ""); }'''),
 ('["road-id", specNo(r.id)]','["road-id" + pjc(r), (specNo(r.id) + (/^IDEA/.test(r.id) ? ", no spec yet" : "")).replace(/ /g, "\u00a0").replace(/-/g, "\u2011")]'),
 ('setParts(e.button, [["road-title", shortName(r)]]);','setParts(e.button, [["road-id road-epic" + pjc(r), "Epic " + r.id], ["road-title", shortName(r)]]);'),
 ('r.needs.length && (r.state === "QUEUED" || r.state === "WAITING") ? "queued" : null,','null,'),
 ('return [r.project !== INTERNAL_PROJECT ? r.project : null,','return ['),
 ('var parts = [["road-title", shortName(r)], ["road-words-card", c.words]];','var parts = [["road-id" + pjc(r), "Epic " + r.id], ["road-title", shortName(r)], ["road-words-card", c.words]];'),
 ('"Not in a project", plural(','"No epic", plural('),
 ('"project is", "projects are") + " ready to close. "','"epic is", "epics are") + " ready to close. "'),
 ('"Ready to close", [plural(m.closable, "project", "projects"),','"Epics ready to close", [plural(m.closable, "epic", "epics"),'),
 ('r.blocked_by.length ? "blocked: "','r.blocked_by.length && !r.needs.length ? "blocked: "'),
 ('top.appendChild(el("strong", "", r.id));','top.appendChild(el("strong", pjc(r).trim(), (r.kind === "epic" ? "Epic " : "") + specNo(r.id) + ", " + r.project));'),
 ('"Part of: " + r.parent.id','"Part of epic: " + r.parent.id'),
 ('''  function roadModel(d) {
    var rows = [];''','''  function roadModel(d) {
    var rows = [];
    pairOf = new Map();
    d.sections.forEach(function (s) { (function w(l) { l.forEach(function (r) { if (r.pair) pairOf.set(r.id, r.pair); w(r.children); }); })(s.rows); });'''))
t=(S/'app.js').read_text()
i=t.index('setCls(e.button, "road-card "'); j=t.rindex('var parts = [',0,i); k=t.index('\n',j); print(t[j:k+120])
css='''
/* MOCKUP: a color name tag for each project */
:root { --pj-mt: light-dark(#0c6e78, #56c5d0); --pj-bw: light-dark(#4a4fb8, #a5a9ff);
        --pj-ca: light-dark(#7a4a2b, #d9a27c); --pj-rb: light-dark(#4d5b2a, #b9cc7f); }
.pj::before { content: "?"; display: inline-block; padding: 0 6px; margin-right: 7px; border-radius: 4px;
  font-size: 11.5px; line-height: 17px; font-weight: 600; color: var(--card); background: var(--grey); }
.pj-metatools::before { content: "Meta-Tools"; background: var(--pj-mt); }
.pj-boardwright::before { content: "boardwright"; background: var(--pj-bw); }
.pj-comfortassistant::before { content: "comfort-assistant"; background: var(--pj-ca); }
.pj-ratosbar::before { content: "RatosBar"; background: var(--pj-rb); }
body.home .qid { color: var(--muted); }
body.is-run .ident-label.pj { margin-right: 0; }
.road-epic { display: block; font-weight: 400; }
'''
(S/'app.css').write_text((S/'app.css').read_text()+css)
