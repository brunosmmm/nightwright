"""Build the ideas page mockup: template + mock.js + the dashboard's app.css + a data dump.

    python3 docs/design/ideas-page/build.py DATA.json OUT.html

The data holds real idea text of every project, so neither it nor the built page is committed."""
import pathlib
import sys

here = pathlib.Path(__file__).parent
css = here.parents[2] / "src/nightwright/agentic/dashboard/static/app.css"
page = (here / "template.html").read_text()
for mark, text in (("/*APPCSS*/", css.read_text()), ("/*APPJS*/", (here / "mock.js").read_text()),
                   ("/*DATA*/", pathlib.Path(sys.argv[1]).read_text().replace("</", "<\\/"))):
    page = page.replace(mark, text, 1)
pathlib.Path(sys.argv[2]).write_text(page.replace("<script src-inline>", "<script>"))
