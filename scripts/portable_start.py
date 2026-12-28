"""Start Detective Leads from a folder that brings its own Python, joined to a
CRM on the same computer:  python portable_start.py DATA_FOLDER CRM_ADDRESS [command ...]

The CRM puts the link key in DATA_FOLDER/.env. The settings written here allow no
email approval and no paid search: it only looks for businesses.
"""

import os
import sys
import threading
from pathlib import Path

SETTINGS = """\
persona: {{name: "Shop", company: "Shop", role: "Owner", email: "shop@example.com", linkedin: "", tone: "plain"}}
product: {{name: "Shop", description: "A shop.", pricing: "", key_benefits: [], objection_responses: {{}}}}
icp: {{industries: ["hotel"], company_size: "1-50", titles: ["Owner"], geography: ["India"]}}
channels: {{email: {{enabled: false}}}}
usage: {{quiet_hours: {{timezone: "Asia/Kolkata"}}}}
texting: {{default_country_code: "91"}}
crm: {{url: "{url}", approvals: false, max_daily_spend: 0}}
"""


def main(argv: list[str]) -> None:
    home, url, command = Path(argv[0]).resolve(), argv[1], argv[2:]
    home.mkdir(parents=True, exist_ok=True)
    (home / "sellbird.yaml").write_text(SETTINGS.format(url=url), encoding="utf-8")
    os.environ["SELLBIRD_HOME"] = str(home)     # read when sellbird is first imported
    sys.argv = ["detective-leads", *command]
    if "--watch" in command:
        # The CRM holds the other end. However it closes, this ends too: left
        # running, it would keep the lock and the next start could not sync.
        threading.Thread(target=lambda: (sys.stdin.buffer.read(), os._exit(0)), daemon=True).start()
    import pydantic
    if pydantic.VERSION.startswith("1."):
        import pydantic_v2_on_v1
        pydantic_v2_on_v1.install()
    from sellbird.cli import main as run
    run()


if __name__ == "__main__":
    main(sys.argv[1:])
