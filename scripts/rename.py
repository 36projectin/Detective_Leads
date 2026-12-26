"""Put our name on the program: every text a person, the AI or another website sees.

    python scripts/rename.py            # rewrite the files
    python scripts/rename.py --check    # change nothing; exit 1 if an old name is left

Run it after taking in an update of Sellbird, which arrives under the old
name. It is safe to run twice. Module names, file names, settings, headers,
variables, comments and docstrings keep the name "sellbird", so later updates
still merge (the docstring of an MCP tool is its description, so that changes).

Three rules, in order: the exact PHRASES, the product name, then the command
in front of one of its subcommands. KEEP lists the texts that must stay.
"""

from __future__ import annotations

import ast
import io
import re
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME, COMMAND = "Detective Leads", "detective-leads"

FILES = ("sellbird/**/*.py", "sellbird/**/*.js", "sellbird/**/*.html", "harvey/*.py", "prompts/*.md",
         "sellbird.yaml", ".env.example", "SUPPORT.md", "tests/*.py")

# Exact texts the two general rules would get wrong: (file, old, new).
PHRASES = (
    ("sellbird/cli.py", 'prog="sellbird"', 'prog="detective-leads"'),
    ("sellbird/setup.py", "║   Sellbird Setup Wizard                                  ║",
     "║   Detective Leads Setup Wizard                           ║"),
    ("harvey/__init__.py", "then use `sellbird` ", "then use `detective-leads` "),
    ("sellbird/legacy.py", "files moved to Sellbird's names.", "files moved to their new names."),
    ("sellbird/dashboard.py", "sellbird-never-email.csv", "detective-leads-never-email.csv"),
    ("sellbird/web/index.html", "sellbird-never-email.csv", "detective-leads-never-email.csv"),
    ("sellbird/web/index.html", "command not found: sellbird", "command not found: detective-leads"),
    ("sellbird/web/app.js", "use <code>sellbird</code> from here on", "use <code>detective-leads</code> from here on"),
    ("sellbird/codex.py", 'CLIENT_NAME = "sellbird"', 'CLIENT_NAME = "detective-leads"'),
    ("sellbird/codex.py", 'SERVICE_NAME = "sellbird"', 'SERVICE_NAME = "detective-leads"'),
)

# Texts that stay as they are, wherever they stand.
KEEP = (
    "based on Sellbird (formerly Harvey)",          # what the licence asks us to say
    "Sellbird-Signature", "Sellbird-Event", "Sellbird-Delivery",    # webhook headers receivers check
    # Written into other programs' files and looked for again later, word for word.
    "Created by Sellbird", "Remove with: sellbird autostart uninstall", "Sellbird tray.lnk",
    "# Added by Sellbird (sellbird mcp install). ", "Remove with: sellbird mcp uninstall codex",
)

# Never in the program, comments included: links that lead to, or pay, Sellbird's author.
FORBIDDEN = re.compile(r"ethanplusai|sellbirdagent|sellbird\.ai|[?&]via=sellbird|affiliate", re.I)

_NAME = re.compile(r"(?<![\w-])Sellbird\b(\\?['’]s\b)?")


def commands(root: Path) -> set[str]:
    """Every subcommand, read from the code, so a new one is covered too."""
    found = {"commands", "doctor"}      # words that follow the command but aren't one
    for path in (root / "sellbird").glob("*cli.py"):
        found.update(re.findall(r'add_parser\(\s*"([\w-]+)"', path.read_text(encoding="utf-8")))
    return found


def command_rule(words: set[str]) -> re.Pattern:
    names = "|".join(sorted(map(re.escape, words), key=len, reverse=True))
    return re.compile(rf"(?<![\w./@:#-])(?<!-m )(?<!from )sellbird(?= (?:(?:{names})(?![\w-])|\{{))")


def _python_spans(text: str) -> list[tuple[int, int]]:
    """Where the string literals are, without docstrings."""
    starts = [0]
    for line in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    docstrings = set()
    for node in ast.walk(ast.parse(text)):
        body = getattr(node, "body", None)
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) or not body:
            continue
        tool = any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "tool"
                   for d in getattr(node, "decorator_list", ()))
        first = body[0]
        if not tool and isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
            docstrings.add(first.lineno)
    spans, depth, begin = [], 0, 0
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        name = tokenize.tok_name[tok.type]
        at, end = (starts[r - 1] + c for r, c in (tok.start, tok.end))
        if name == "FSTRING_START":         # Python 3.12 and later cut f-strings into pieces
            begin = begin if depth else at
            depth += 1
        elif name == "FSTRING_END":
            depth -= 1
            if not depth:
                spans.append((begin, end))
        elif name == "STRING" and not depth and tok.start[0] not in docstrings:
            spans.append((at, end))
    return spans


def _hidden(path: Path, text: str) -> list[tuple[int, int]]:
    """Comments inside the visible part: in a page, a script, or SQL in a string."""
    rules = {".py": r"(?m)(?:^|\s)-- .*$", ".js": r"/\*[\s\S]*?\*/|(?m:(?:^|\s)//.*$)",
             ".html": r"<!--[\s\S]*?-->|/\*[\s\S]*?\*/|(?m:(?:^|\s)//.*$)"}
    rule = rules.get(path.suffix)
    return [m.span() for m in re.finditer(rule, text)] if rule else []


def rename(path: Path, text: str, command: re.Pattern, relative: str) -> str:
    for file, old, new in PHRASES:
        if file == relative:
            text = text.replace(old, new)
    # Offsets are taken once, so both rules are applied in one pass, from the end.
    visible = _python_spans(text) if path.suffix == ".py" else [(0, len(text))]
    skip = _hidden(path, text) + [m.span() for k in KEEP for m in re.finditer(re.escape(k), text)]

    def shown(m: re.Match) -> bool:
        return (any(a <= m.start() < b for a, b in visible)
                and not any(a <= m.start() < b for a, b in skip))

    hits = [(m, NAME + (m.group(1) or "").removesuffix("s")) for m in _NAME.finditer(text)]
    hits += [(m, COMMAND) for m in command.finditer(text)]
    for m, new in sorted(hits, key=lambda h: h[0].start(), reverse=True):
        if shown(m):
            text = text[:m.start()] + new + text[m.end():]
    return text


def run(root: Path = ROOT, check: bool = False) -> list[str]:
    """Rewrite the files, or with ``check`` only list what is left, as "file:line: text"."""
    command = command_rule(commands(root))
    left = []
    for path in sorted({p for pattern in FILES for p in root.glob(pattern)}):
        relative = path.relative_to(root).as_posix()
        if path.name == "test_rename.py":       # it is about the old name
            continue
        old = path.read_bytes().decode("utf-8")
        new = rename(path, old, command, relative)
        if check:
            left += [f"{relative}:{n}: {a.strip()[:120]}" for n, (a, b)
                     in enumerate(zip(old.split("\n"), new.split("\n")), 1)
                     if a != b or (not relative.startswith("tests/") and FORBIDDEN.search(a))]
        elif new != old:
            path.write_bytes(new.encode("utf-8"))
    return left


if __name__ == "__main__":
    problems = run(check="--check" in sys.argv[1:])
    if problems:
        print("The old name, or a link of its author, is still visible here. "
              "Run scripts/rename.py, or fix the link:\n" + "\n".join(problems))
        sys.exit(1)
