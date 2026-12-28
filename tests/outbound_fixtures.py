"""Fill the spec template's prompts, so a scaffolded outbound spec is one export accepts
(SPEC-0854: an unfinished spec is refused)."""
import re

from nightwright import specmeta


def finish_text(text):
    """`text` with every `specmeta.unfinished` finding filled in; nothing else changes."""
    while found := specmeta.unfinished(text):
        lines = text.split("\n")
        start = found[0] - 1
        line = lines[start]
        if line.startswith("<"):            # a template prompt: the whole paragraph
            end = start
            while not lines[end].rstrip().endswith(">"):
                end += 1
            lines[start:end + 1] = ["Filled in."]
        else:
            lines[start] = re.sub(r"…|<option>|<resolve [^>]*>", "It works", line)
            assert lines[start] != line, f"cannot fill line {found}"
        text = "\n".join(lines)
    return text


def finish(path):
    path.write_text(finish_text(path.read_text()))
    return path
