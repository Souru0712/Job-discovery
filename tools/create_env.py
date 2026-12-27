"""Write .env from .env.example with random passwords. Never overwrites an existing file."""
from __future__ import annotations

import re
import secrets
import sys

from automation_engine.core.settings import PROJECT_ROOT


def main() -> int:
    """Create the file, or explain why not."""
    target = PROJECT_ROOT / ".env"
    template = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    text = re.sub(r"^(ENGINE_\w+_PASSWORD)=$", lambda m: f"{m[1]}={secrets.token_urlsafe(24)}", template, flags=re.M)
    try:
        with target.open("x", encoding="utf-8", newline="\n") as file:
            file.write(text)
    except FileExistsError:
        print(".env already exists and was left unchanged", file=sys.stderr)
        return 1
    print("wrote .env with new random passwords")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
