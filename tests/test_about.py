"""What the program calls itself, and the download of its own source: only our
own code, never a key, a customer or a setting of the person running it."""

import io
import json
import re
import shutil
import subprocess
import tomllib
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sellbird import about
from sellbird.collectors import discover
from sellbird.dashboard_auth import TokenStore
from tests.test_dashboard_signals import client  # noqa: F401  (fixture)
from tests.test_suite_screens import agent  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent
SECRET = "PLANTED-SECRET-7731"
SENTENCE = ("Detective Leads is based on Sellbird (formerly Harvey), changed by 36 Project since 23 December 2026. "
            "Free software under the AGPL-3.0.")


def names(root=None):
    with zipfile.ZipFile(io.BytesIO(about.source_zip(root))) as z:
        assert z.testzip() is None
        assert all(n.startswith(about.SOURCE_NAME + "/") for n in z.namelist())
        return {n.removeprefix(about.SOURCE_NAME + "/"): z.read(n) for n in z.namelist()}


@pytest.fixture
def project(tmp_path):
    """A copy of the program with private files planted everywhere someone might leave one."""
    root = tmp_path / "copy"
    skip = shutil.ignore_patterns("__pycache__", "*.local.*", "data")
    for folder in ("sellbird", "harvey", "prompts", "skills"):
        shutil.copytree(ROOT / folder, root / folder, ignore=skip)
    for name in ("LICENSE", "NOTICE", "README.md", "pyproject.toml", "sellbird.yaml", ".env.example"):
        shutil.copy(ROOT / name, root / name)
    outside = tmp_path / "outside.py"
    outside.write_text(SECRET)
    for name in (".env", "sellbird/.env", "sellbird/.env.py", "data/sellbird.db", "data/dashboard-token", "data/notes.py",
                 "sellbird/data/leads.py", "customers.xlsx", "sellbird/customers.xlsx", "sellbird/web/customers.csv",
                 "sellbird.local.yaml", "sellbird/keys.local.yaml", "sellbird/keys.local.py", "skills/shop.local.md",
                 "sellbird/web/page.local.html", "sellbird/copy.db", "sellbird/notes.txt", "sellbird/__pycache__/x.py",
                 "other_program/app.py", "tests_other/test_x.py", "spec-notes.md", "access_token.json", "Shop_Client/list.py",
                 "skills/product_knowledge.md", "skills/competitive_intel.md", "skills/email_rules.md"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(SECRET)
    (root / "sellbird" / "linked.py").symlink_to(outside)
    (root / "sellbird" / "linked").symlink_to(root / "data")
    return root


def assert_clean(files):
    assert not [n for n, body in files.items() if SECRET.encode() in body]
    assert {n.split("/")[0] for n in files} <= {"sellbird", "harvey", "prompts", "skills", "scripts", *about.NAMED,
                                                "sellbird.yaml", ".env.example", "SOURCE.txt"}
    assert not [n for n in files if re.search(r"\.(xlsx|csv|db|json|txt)$|\.local\.|(^|/)\.env$|(^|/)data/", n)
                and n not in ("requirements.txt", "SOURCE.txt")]


def git(root, *words):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.com", *words],
                   check=True, capture_output=True)


def test_the_name_sent_to_other_websites_is_one_constant_with_the_version():
    assert about.VERSION == tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert re.fullmatch(r"DetectiveLeads/\d+\.\d+\.\d+", about.USER_AGENT)
    assert discover.USER_AGENT is about.USER_AGENT
    for path in (ROOT / "sellbird").rglob("*.py"):      # nobody writes their own
        assert not re.search(r"""user-agent["']?\s*[:=]\s*f?["'][^"']*(sellbird|detective)""",
                             path.read_text(encoding="utf-8"), re.I), path.name


def test_the_zip_is_the_running_code_and_nothing_private(project, monkeypatch):
    monkeypatch.setattr(about, "bundled_defaults", lambda: None)
    files = names(project)
    assert_clean(files)
    for name in ("sellbird/cli.py", "sellbird/web/app.js", "sellbird/call_web/index.html", "harvey/__init__.py",
                 "LICENSE", "NOTICE", "pyproject.toml"):
        assert files[name] == (project / name).read_bytes(), name
    # No commit to take the shipped versions from: a file you may have filled in stays out, and it says so.
    assert not {"sellbird.yaml", ".env.example", "prompts/system.md"} & set(files)
    assert b"are not here" in files["SOURCE.txt"]


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_files_you_edit_come_as_they_were_committed(project):
    git(project, "init", "-q")
    git(project, "add", "-f", "sellbird.yaml", ".env.example", "prompts", "skills")     # the planted ones too
    git(project, "commit", "-qm", "all")
    shipped = (project / "sellbird.yaml").read_bytes()
    for name in ("sellbird.yaml", ".env.example", "prompts/system.md", "skills/README.md"):
        (project / name).write_text(SECRET)
    files = names(project)
    assert_clean(files)
    assert files["sellbird.yaml"] == shipped and "prompts/system.md" in files and "skills/README.md" in files
    assert not about.YOURS & {Path(n).name for n in files}
    assert b"are not here" not in files["SOURCE.txt"]


def test_an_installed_copy_gives_no_other_programs_files(tmp_path, project, monkeypatch):
    site = tmp_path / "lib" / "site-packages"
    shutil.copytree(project / "sellbird", site / "sellbird", symlinks=True)
    shutil.copytree(project / "harvey", site / "harvey")
    (site / "otherprogram").mkdir()
    (site / "otherprogram" / "main.py").write_text(SECRET)
    (site / "README.md").write_text(SECRET)
    share = tmp_path / "share"
    shutil.copytree(ROOT / "prompts", share / "prompts")
    shutil.copy(ROOT / "sellbird.yaml", share / "sellbird.yaml")
    (share / "sellbird.local.yaml").write_text(SECRET)
    monkeypatch.setattr(about, "bundled_defaults", lambda: share)
    files = names(site)
    assert_clean(files)
    assert "sellbird/cli.py" in files and "sellbird.yaml" in files and "prompts/system.md" in files


def check_download(response):
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == f'attachment; filename="{about.SOURCE_NAME}-source.zip"'
    assert "sellbird/about.py" in {n.split("/", 1)[1] for n in zipfile.ZipFile(io.BytesIO(response.content)).namelist()}


def test_the_dashboard_gives_the_source_to_its_user_only(client, agent):  # noqa: F811
    check_download(client.get("/api/source"))
    assert agent.get("/api/source").status_code == 403
    client.headers.pop("Authorization")
    assert client.get("/api/source").status_code == 401


def test_the_call_app_gives_the_source_to_its_user_only(tmp_path):
    from sellbird import call_app
    tokens = TokenStore(tmp_path / "token")
    app = call_app.create_app(state=None, load_config=lambda: None, drafts_file=tmp_path / "none.csv", tokens=tokens)
    with TestClient(app, base_url="http://127.0.0.1:3636") as phone:
        assert phone.get("/api/source").status_code == 401
        check_download(phone.get("/api/source", headers={"Authorization": f"Bearer {tokens.get()}"}))


@pytest.mark.parametrize("page", ["web", "call_web"])
def test_both_apps_say_what_they_are_based_on(page):
    html = (ROOT / "sellbird" / page / "index.html").read_text(encoding="utf-8")
    assert SENTENCE in re.sub(r"<[^>]+>", "", html)
    assert 'href="https://www.gnu.org/licenses/agpl-3.0.html"' in html and ">Source code</button>" in html
    assert json.dumps("/api/source")[1:-1] in html + (ROOT / "sellbird" / page / "app.js").read_text(encoding="utf-8")
