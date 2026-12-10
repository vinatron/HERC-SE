"""Write the list of the storage console's DSCLI messages into storage.md.

The messages are read from the code (hmcse/storage/*.py): each CMUCnnnnnI or
CMUNnnnnnE code with the text that follows it, the variable parts shown as
"...". The list replaces what stands between the markers
<!-- messages:begin --> and <!-- messages:end --> in docs/guide/storage.md.
build.py runs this before it builds the PDF; run it by hand after changing
a message:  python3 docs/guide/storage_messages.py
"""

import ast
import collections
import glob
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
DOC = os.path.join(HERE, "storage.md")
BEGIN, END = "<!-- messages:begin -->", "<!-- messages:end -->"

CODE_RE = re.compile(r"^(CMU[CN]\d{5}[EIW])\s*(.*)$", re.S)


def render(node) -> str | None:
    """A string literal as text, its {...} parts as "..."."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "..." for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = render(node.left), render(node.right)
        return (a or "...") + (b or "...") if (a or b) else None
    return None


def collect() -> dict:
    out = collections.defaultdict(set)

    def add(code, text):
        text = re.sub(r"\.\.\.(\s*\.\.\.)+", "...", " ".join(text.split())).strip(" ,")
        text = text.replace("....", "...")
        if text:
            out[code].add(text)

    for path in sorted(glob.glob(os.path.join(ROOT, "hmcse", "storage", "*.py"))):
        tree = ast.parse(open(path).read())
        for node in ast.walk(tree):
            # DSError("CMUNnnnnnE", text) / Fail("CMUN...")
            if isinstance(node, ast.Call) and len(node.args) >= 2:
                code = render(node.args[0])
                if code and re.fullmatch(r"CMU[CN]\d{5}[EIW]", code):
                    text = render(node.args[1])
                    if text:
                        add(code, text)
                    continue
            text = render(node) if isinstance(node, (ast.Constant, ast.JoinedStr)) else None
            if text:
                m = CODE_RE.match(text)
                if m and m.group(2).strip():
                    add(m.group(1), m.group(2))
    # a piece of a longer message (one branch of a conditional) is left out
    for code, texts in out.items():
        drop = {t for t in texts if any(len(u) > len(t) and u.startswith(t.rstrip(". ")) for u in texts)}
        texts.difference_update(drop)
    return out


def table() -> str:
    msgs = collect()
    rows = ["| Code | Message |", "|---|---|"]
    for code in sorted(msgs, key=lambda c: (c[3], c)):
        texts = sorted(msgs[code], key=lambda t: (len(t), t))
        shown = texts[:3]
        more = f" (and {len(texts) - 3} more)" if len(texts) > 3 else ""
        rows.append(f"| {code} | " + " <br> ".join(t.replace("|", "\\|") for t in shown) + more + " |")
    return "\n".join(rows)


def main():
    doc = open(DOC).read()
    if BEGIN not in doc or END not in doc:
        raise SystemExit(f"{DOC} has no {BEGIN} ... {END} markers")
    head, rest = doc.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    new = f"{head}{BEGIN}\n\n{table()}\n\n{END}{tail}"
    if new != doc:
        open(DOC, "w").write(new)
    print(f"storage.md: {len(collect())} messages")


if __name__ == "__main__":
    main()
