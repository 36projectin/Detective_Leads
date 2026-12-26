"""scripts/rename.py: the program's visible name, and that none of the old one is left."""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "rename.py"
spec = importlib.util.spec_from_file_location("rename_script", SCRIPT)
rename = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rename)

PY = '''"""Sellbird's module."""
# Sellbird checks this.
NAME = "Sellbird isn't running. Run `sellbird setup` or 'sellbird outbox --approve 3'."
LONG = f"Sellbird's log of {NAME}: see sellbird.yaml, data/sellbird.db and python -m sellbird run"
KEEP = {"Sellbird-Event": 1, "sellbird": 2, "SELLBIRD_HOME": 3}
SQL = """CREATE TABLE t ( -- Sellbird writes this
  note TEXT DEFAULT 'by Sellbird')"""


@server.tool()
def activity():
    """What Sellbird did."""


def helper():
    """What Sellbird does inside."""
'''


def project(tmp_path):
    (tmp_path / "sellbird" / "web").mkdir(parents=True)
    (tmp_path / "sellbird" / "cli.py").write_text('sub.add_parser("setup")\nsub.add_parser("outbox")\nsub.add_parser("run")\n')
    (tmp_path / "sellbird" / "mod.py").write_text(PY)
    (tmp_path / "sellbird" / "web" / "app.js").write_text(
        "// Sellbird draws this\nloadSellbirdStatus();\nsay('Sellbird\\'s data'); // Sellbird's\n")
    return tmp_path


def test_nothing_visible_still_carries_the_old_name():
    done = subprocess.run([sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout


def test_only_what_people_see_changes_and_a_second_run_changes_nothing(tmp_path):
    root = project(tmp_path)
    assert rename.run(root, check=True) and (root / "sellbird" / "mod.py").read_text() == PY
    rename.run(root)
    text = (root / "sellbird" / "mod.py").read_text()
    assert text == (
        PY.replace('"Sellbird isn\'t running. Run `sellbird setup` or \'sellbird outbox',
                   '"Detective Leads isn\'t running. Run `detective-leads setup` or \'detective-leads outbox')
        .replace('f"Sellbird\'s log', 'f"Detective Leads\' log')
        .replace("'by Sellbird'", "'by Detective Leads'")
        .replace("What Sellbird did.", "What Detective Leads did."))
    assert (root / "sellbird" / "web" / "app.js").read_text() == (
        "// Sellbird draws this\nloadSellbirdStatus();\nsay('Detective Leads\\' data'); // Sellbird's\n")
    assert rename.run(root, check=True) == []
    rename.run(root)
    assert (root / "sellbird" / "mod.py").read_text() == text


def test_check_fails_on_a_new_screen_and_on_a_link_of_the_author(tmp_path):
    root = project(tmp_path)
    rename.run(root)
    page = root / "sellbird" / "web" / "new.html"
    page.write_text("<!-- Sellbird -->\n<h1>Sellbird can now fly</h1>\n")
    assert [p.split(": ")[0] for p in rename.run(root, check=True)] == ["sellbird/web/new.html:2"]
    page.write_text('<a href="https://trulyinbox.com/?via=sellbird">Warm up</a>\n')
    assert [p.split(": ")[0] for p in rename.run(root, check=True)] == ["sellbird/web/new.html:1"]
    rename.run(root)        # a link is ours to fix by hand
    assert "via=sellbird" in page.read_text()


def test_the_script_fails_with_exit_code_1(tmp_path):
    root = project(tmp_path)
    (root / "scripts").mkdir()
    shutil.copy(SCRIPT, root / "scripts" / "rename.py")
    run = [sys.executable, str(root / "scripts" / "rename.py")]
    done = subprocess.run([*run, "--check"], capture_output=True, text=True)
    assert done.returncode == 1 and "sellbird/mod.py:3:" in done.stdout
    assert subprocess.run(run).returncode == 0
    assert subprocess.run([*run, "--check"]).returncode == 0
