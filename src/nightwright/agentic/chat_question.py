"""SPEC-0828: find a request for a decision in a chat message, and tell whether an open
escalation record already covers it. Fixed text rules, pure functions, standard library only:
`nw-question-guard` runs this at the end of every turn."""
from __future__ import annotations

import hashlib
import re
from typing import NamedTuple


class Request(NamedTuple):
    quote: str          # the sentence as written, for the reason
    plain: str          # without inline code, for the rules and the word overlap
    ids: frozenset      # the ESC ids its block names
    block: int


_FENCE = re.compile(r"^\s*(`{3,}(?=[^`]*$)|~{3,})")    # "```x``` is" opens no fence
_SKIPPED = re.compile(r"^\s*(>|\||#{1,6}(\s|$))")       # quote, table row, heading
_ITEM = re.compile(r"^\s*([-*+]|\d+[.)])\s+")
_CODE = re.compile(r"(`+)(.+?)\1", re.S)
_HELD = re.compile("\x00(\\d+)\x00")
_CLOSERS = "\"'”’)]_"
_END = re.compile(r"([.?!]+)[\"'”’)\]_]*(?=\s|$)")
_ESC = re.compile(r"\bESC-\d{4,}\b", re.I)

_ASK = re.compile(r"\b(should (i|we)|shall (i|we)|do you want|would you like|want me to|"
                  r"do you prefer|would you prefer|can i|may i|ok to|okay to)\b")
_TELL = re.compile(r"\b(let me know (which|whether|if you want)|tell me (which|whether)|"
                   r"your call|up to you|i need your|please (confirm|decide|choose)|"
                   r"waiting (for|on) your)\b")
_COURTESY = re.compile(r"\b(anything else|any questions|any other questions|make sense|"
                       r"let me know if you have|let me know if there is)\b")
_WHY = re.compile(r"^\W*(why|how come)\b")
_ANSWERS = re.compile(r"^\W*(because\b|no,|yes,|it turns out\b|the answer\b)")

_WORD = re.compile(r"[^\W\d_]{4,}")
_STOP = frozenset("""
about after also another been before being call choose confirm could decide does doing each
either from have here into just know like make more most need only other over please prefer
question shall should some still such sure tell than that their them then there these they
this those waiting want well were what when where whether which will with would your okay
""".split())


def _blocks(message: str) -> list[str]:
    """Paragraphs and list items, without fenced code, quoted lines, table rows and headings."""
    blocks, lines, fence = [], [], None

    def end():
        if lines:
            blocks.append(" ".join(lines))
            lines.clear()

    for line in message.splitlines():
        if fence:
            closing = line.strip()
            if closing.startswith(fence) and not closing.strip(fence[0]):
                fence = None
            continue
        opening = _FENCE.match(line)
        if opening:
            fence = opening.group(1)
            end()
        elif not line.strip() or _SKIPPED.match(line):
            end()
        else:
            if _ITEM.match(line):
                end()
                line = _ITEM.sub("", line)
            lines.append(line.strip())
    end()
    return blocks


def _sentences(block: str) -> list[tuple[str, str]]:
    """`(quote, plain)` per sentence. Inline code is held aside, so a `?` in it ends nothing."""
    held = []

    def hold(m):
        held.append(m.group(0))
        return f"\x00{len(held) - 1}\x00"

    text = _CODE.sub(hold, block.replace("\x00", ""))
    text = text.replace("*", "")                                # emphasis
    parts, start = [], 0
    for m in _END.finditer(text):
        rest = text[m.end():].lstrip()
        if set(m.group(1)) == {"."} and rest[:1].islower():      # "e.g. this"
            continue
        parts.append(text[start:m.end()])
        start = m.end()
    parts.append(text[start:])
    out = []
    for part in parts:
        quote = " ".join(_HELD.sub(lambda m: held[int(m.group(1))], part).split())
        plain = " ".join(_HELD.sub(" ", part).split()).replace("’", "'")
        if re.search(r"\w", quote):             # a trailing emoji is no sentence
            out.append((quote, plain))
    return out


def _is_question(plain: str) -> bool:
    return plain.rstrip(_CLOSERS + " ").endswith("?")


def _is_request(sentences: list, i: int, last: bool) -> bool:
    low = sentences[i][1].lower()
    if _COURTESY.search(low):                   # the exclusions win over every request rule
        return False
    question = _is_question(low)
    if question and (_WHY.match(low)
                     or any(_ANSWERS.match(p.lower()) for _, p in sentences[i + 1:])):
        return False
    if _TELL.search(low):
        return True
    if not question:
        return False
    which = re.search(r"\bwhich\b", low) and re.search(r"\b(you|should)\b", low)
    return bool(last or which or _ASK.search(low))


def find_requests(message: str) -> list[Request]:
    """The sentences of `message` that ask the human for a decision, in order."""
    blocks = [(b, s) for b in _blocks(message or "") if (s := _sentences(b))]
    out = []
    for n, (block, sentences) in enumerate(blocks):
        ids = frozenset(x.upper() for x in _ESC.findall(block))
        for i, (quote, plain) in enumerate(sentences):
            last = n == len(blocks) - 1 and i == len(sentences) - 1
            if _is_request(sentences, i, last):
                out.append(Request(quote, plain, ids, n))
    return out


# a sentence made of these alone ("Please confirm.") only asks for the answer to another one
_ASKING = frozenset("""
a am and answer are before call choice choose confirm decide decision do either first for go i if
is it know let like me my need of ok okay on one option or please prefer proceed reply so tell
that the then this to up waiting want way what whether which with would you your
""".split())


def content_words(text: str) -> set[str]:
    return {w for w in _WORD.findall(str(text or "").lower()) if w not in _STOP}


def _assign(edges: dict, taken: dict) -> None:
    """Grow `taken` (record id -> request index) so that as many requests as possible hold a
    record of their own (augmenting paths)."""
    def place(i, seen):
        for rid in edges.get(i, ()):
            if rid in seen:
                continue
            seen.add(rid)
            if rid not in taken or (taken[rid] in edges and place(taken[rid], seen)):
                taken[rid] = i
                return True
        return False

    for i in edges:
        place(i, set())


def _is_closer(request: Request) -> bool:
    return all(w in _ASKING for w in re.findall(r"[^\W_]+", _ESC.sub(" ", request.quote).lower()))


def _fold(requests: list) -> list[Request]:
    """A closer in the same block as the question before it, or in the next one, is part of that
    question (of the first one when it leads), which takes the ids it names. One further away is
    a question of its own."""
    heads = [i for i, q in enumerate(requests) if not _is_closer(q)] or [0][:len(requests)]
    out = {i: requests[i] for i in heads}
    for i, q in enumerate(requests):
        if i not in out:
            head = max((h for h in out if h < i), default=heads[0])
            if abs(q.block - out[head].block) <= 1:
                out[head] = out[head]._replace(ids=out[head].ids | q.ids)
            else:
                out[i] = q
    return [out[h] for h in sorted(out)]


def uncovered(requests: list, records: list, session_id: str) -> list[Request]:
    """The requests no open record covers. A record covers a request whose block names its id,
    or, when this session filed it, one with at least half of its content words in the record's
    question and options. One record covers at most one request, ids first."""
    requests = _fold(requests)
    ids = {str(r.get("id")) for r in records}
    taken: dict = {}
    _assign({i: sorted(q.ids & ids) for i, q in enumerate(requests) if q.ids & ids}, taken)
    mine = []
    for rec in records:
        if session_id in (rec.get("sessions") or []) and str(rec.get("id")) not in taken:
            labels = [str(o.get("label") or "") for o in rec.get("options") or []
                      if isinstance(o, dict)]
            mine.append((str(rec.get("id")),
                         content_words(" ".join([str(rec.get("question") or ""), *labels]))))
    covered = set(taken.values())
    edges = {}
    for i, q in enumerate(requests):
        words = content_words(q.plain)
        if i not in covered and words:
            edges[i] = [rid for rid, theirs in mine if 2 * len(words & theirs) >= len(words)]
    _assign(edges, taken)
    covered = set(taken.values())
    return [q for i, q in enumerate(requests) if i not in covered]


def digest(request: Request) -> str:
    text = " ".join(request.quote.split()).casefold()
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]
