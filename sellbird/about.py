"""What this program is called, and its own source as a download.

The AGPL asks a program used over a network to offer its users the source of
the version that is running. ``source_zip`` makes that from the files on disk.
It is an allowlist: the code folders below, by file type, and a few named
files. Your settings, keys, data and customer files are never looked at.
"""

from __future__ import annotations

import io
import stat
import subprocess
import tarfile
import zipfile
from importlib import metadata
from pathlib import Path

from sellbird import paths
from sellbird.home import bundled_defaults

VERSION = "0.5.0"       # the same as in pyproject.toml; a test compares them
# How every request to another website names us. No contact address yet.
USER_AGENT = f"DetectiveLeads/{VERSION}"
SOURCE_NAME = f"detective-leads-{VERSION}"

CODE = {"sellbird": {".py", ".js", ".css", ".html", ".svg", ".woff2"}, "harvey": {".py"}}
NAMED = ("LICENSE", "NOTICE", "README.md", "CHANGELOG.md", "CHANGES-FROM-SELLBIRD.md", "pyproject.toml",
         "requirements.txt", "Dockerfile", "scripts/rename.py")
# Files you may have edited with details of your own, so they are never taken
# as they are on disk: only as they were shipped (_shipped).
EDITABLE = ("prompts", "skills", "sellbird.yaml", ".env.example")
# Written by training, or by hand, about your company: not ours to give out,
# even if someone committed them.
YOURS = {"product_knowledge.md", "competitive_intel.md", "email_rules.md"}

READ_ME = """This is the source of Detective Leads {version}, as it was running when you downloaded it.
Free software under the AGPL-3.0. Start with README.md.
{note}"""
NOT_INCLUDED = """
prompts/, skills/, sellbird.yaml and .env.example are not here: this copy of the program can't tell
the versions it was shipped with from ones its owner has filled in. Ask whoever gave you access.
"""


def _plain(path: Path) -> bool:
    """A real file, not a link to somewhere else."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _code(root: Path) -> dict[str, bytes]:
    found = {}
    for folder, types in CODE.items():
        base = root / folder
        if base.is_symlink():
            continue
        for path in sorted(base.rglob("*")):
            parts = path.relative_to(root).parts
            if (path.suffix in types and ".local." not in path.name and "data" not in parts
                    and not any(p.startswith((".", "__pycache__")) for p in parts) and _plain(path)
                    and path.resolve().is_relative_to(base.resolve())):
                found["/".join(parts)] = path.read_bytes()
    return found


def _is_shipped(name: str) -> bool:
    path = Path(name)
    if ".local." in name:
        return False
    if name in EDITABLE:
        return "." in name
    return len(path.parts) == 2 and path.parts[0] in EDITABLE and path.suffix == ".md" and path.name not in YOURS


def _shipped(root: Path) -> dict[str, bytes]:
    """The editable files as shipped: from the last commit of a checkout, or
    from the copies an installed app seeds its home folder from. {} if neither."""
    if (root / ".git").exists():
        try:
            tar = subprocess.run(["git", "-C", str(root), "archive", "--format=tar", "HEAD", "--", *EDITABLE],
                                 capture_output=True, timeout=30, check=True).stdout
            with tarfile.TarFile(fileobj=io.BytesIO(tar)) as files:
                return {m.name: files.extractfile(m).read() for m in files if m.isfile() and _is_shipped(m.name)}
        except (OSError, subprocess.SubprocessError, tarfile.TarError):
            return {}
    defaults = bundled_defaults()
    if defaults is None or paths.is_checkout(defaults):
        return {}
    return {name: path.read_bytes() for path in sorted(defaults.rglob("*"))
            if _is_shipped(name := path.relative_to(defaults).as_posix()) and _plain(path)}


def _licences_of_install() -> dict[str, bytes]:
    """An installed app keeps LICENSE and NOTICE beside its package's metadata."""
    try:
        files = metadata.files("sellbird") or []
    except metadata.PackageNotFoundError:
        return {}
    return {f.name: f.read_binary() for f in files if f.name in ("LICENSE", "NOTICE") and _plain(Path(f.locate()))}


def source_files(root: Path | None = None) -> dict[str, bytes]:
    """{path: contents} of this program's own source."""
    root = Path(root or paths.PACKAGE_ROOT)
    files = _code(root)
    if "site-packages" in root.parts:       # its neighbours there are other programs
        files.update(_licences_of_install())
    else:
        files.update({name: (root / name).read_bytes() for name in NAMED if _plain(root / name)})
    shipped = _shipped(root)
    files.update(shipped)
    files["SOURCE.txt"] = READ_ME.format(version=VERSION, note="" if shipped else NOT_INCLUDED).encode()
    return files


def source_zip(root: Path | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, contents in sorted(source_files(root).items()):
            z.writestr(f"{SOURCE_NAME}/{name}", contents)
    return out.getvalue()


def source_response():
    """The zip as a download, for the dashboard and the call app."""
    from fastapi.responses import Response
    return Response(source_zip(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{SOURCE_NAME}-source.zip"'})
