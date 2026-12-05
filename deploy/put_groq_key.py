"""Copy COFFEE from the local .env into AWS SSM Parameter Store (encrypted), without printing it.

    uv run python deploy/put_groq_key.py

The value goes to the AWS CLI through a temporary file, never a command-line argument.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

NAME = "/querycast/COFFEE"


def read_key(env_file: Path) -> str:
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == "COFFEE":
            value = value.strip().strip("\"'")
            # one plain token: it is written back into a .env file on the server
            if value and value.isascii() and all(c.isalnum() or c in "_-" for c in value):
                return value
            raise SystemExit("COFFEE in .env is empty or has unexpected characters")
    raise SystemExit("COFFEE is not in .env")


def main() -> int:
    key = read_key(Path(__file__).resolve().parents[1] / ".env")
    fd, path = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"Name": NAME, "Value": key, "Type": "SecureString", "Overwrite": True}, f)
        done = subprocess.run(  # noqa: S603, S607 - fixed command, aws from PATH
            [  # noqa: S607
                "aws",
                "ssm",
                "put-parameter",
                "--profile",
                "querycast",
                "--region",
                "ap-southeast-2",
                "--cli-input-json",
                f"file://{path}",
            ],
            capture_output=True,
            text=True,
        )
    finally:
        os.unlink(path)
    if done.returncode:
        print(done.stderr.replace(key, "<hidden>"), file=sys.stderr)
        return done.returncode
    print(f"stored {NAME} (SecureString)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
