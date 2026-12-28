#!/bin/bash
# Make a folder that runs Detective Leads on 64-bit Windows with nothing to
# install, beside a CRM on the same computer:  scripts/build-portable.sh FOLDER
# It finds businesses and reads their websites. Left out: the browser (Playwright),
# the menu-bar app, the dashboard and the agent tools. Everything compiled in it is
# signed: Windows' Smart App Control stops a file that isn't.
set -euo pipefail
out="$(realpath -m "${1:?Give the folder to make}")"
[ ! -e "$out" ] || { echo "$out is already there." >&2; exit 1; }
cd "$(dirname "$0")/.."
version=3.13.13
sum=8766a8775746235e23cf5aee5027ab1060bb981d93110577adcf3508aa0cbd55
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
mkdir -p "$out/python" "$out/app" "$out/lib"

# Tracked files only, so nobody's settings or data go in.
git ls-files -z sellbird prompts skills LICENSE NOTICE README.md CHANGES-FROM-SELLBIRD.md pyproject.toml \
  | tar -c --null -T - | tar -x -C "$out/app"
cp scripts/portable_start.py "$out/start.py"
cp scripts/pydantic_v2_on_v1.py "$out/app/"

curl -sSf -m 120 -o "$work/python.zip" "https://www.python.org/ftp/python/$version/python-$version-embed-amd64.zip"
echo "$sum  $work/python.zip" | sha256sum --check --quiet
python3 -I -m zipfile -e "$work/python.zip" "$out/python"
# The only places this Python looks for code.
printf '%s\r\n' python313.zip . '..\app' '..\lib' > "$out/python/python313._pth"
python3 -I - pyproject.toml > "$out/requirements.txt" <<'PY'
import sys, tomllib
for need in tomllib.load(open(sys.argv[1], "rb"))["project"]["dependencies"]:
    if not need.lower().startswith(("playwright", "pystray", "pillow", "fastapi", "uvicorn", "mcp", "pydantic")):
        print(need)
print("pydantic==1.10.27")
PY
uv pip install --quiet --target "$out/lib" --python-platform x86_64-pc-windows-msvc --python-version 3.13 \
  --only-binary :all: --no-binary pydantic --link-mode copy -r "$out/requirements.txt"
rm -rf "$out/lib/bin"
find "$out/lib/yaml" -name '_yaml*.pyd' -delete      # only a faster way to do the same
bad="$(find "$out" \( -path "$out/lib/*" \( -name '*.pyd' -o -name '*.dll' -o -name '*.exe' \) -o -name '*.db*' -o -name '.env*' -o -name '*.so' \) -print)"
[ -z "$bad" ] || { printf 'These must not be in it:\n%s\n' "$bad" >&2; exit 1; }

# Nothing in lib/ is compiled, so it runs here too: with no CRM there, syncing must
# get as far as saying so. A part that was left out by mistake stops the build.
mkdir "$work/home"; echo "CRM_LINK_KEY=dl1_not-a-key" > "$work/home/.env"
said="$(env PYTHONPATH="$out/app:$out/lib" PYTHONDONTWRITEBYTECODE=1 uv run --quiet --no-project --python 3.13 \
  python -s -S "$out/start.py" "$work/home" http://127.0.0.1:9 crm sync 2>&1 || true)"
grep -q "still waiting" <<< "$said" || { printf 'It does not start:\n%s\n' "$said" >&2; exit 1; }
echo "Made $out ($(du -sh "$out" | cut -f1))"
