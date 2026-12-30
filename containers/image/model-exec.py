#!/usr/bin/env python3
"""Receive a model prompt over stdin and run Hermes inside the bot container.

The host model-hermes wrapper passes the prompt content over stdin, not via a
host bind mount, so the container never sees a host file path.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile

HERMES = "/usr/local/bin/hermes"


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    prompt_path = None
    replaced = False
    index = 0
    while index < len(args):
        if args[index] == "--query-file":
            if index + 1 >= len(args):
                print("REFUSED: missing query file value", file=sys.stderr)
                return 2
            prompt_path = args[index + 1]
            replaced = True
            index += 2
            continue
        index += 1
    data = sys.stdin.buffer.read() if replaced else b""
    temporary = None
    try:
        if replaced:
            handle = tempfile.NamedTemporaryFile(
                "wb", prefix="bot-query-", suffix=".txt", delete=False, dir="/tmp"
            )
            try:
                handle.write(data)
                handle.close()
            finally:
                if not handle.closed:
                    handle.close()
            temporary = handle.name
            os.chmod(temporary, 0o600)
            for position, value in enumerate(args):
                if value == "--query-file" and position + 1 < len(args):
                    args[position + 1] = temporary
        done = subprocess.run([HERMES] + args, check=False)
        return done.returncode
    except OSError:
        print("REFUSED: model runtime could not start", file=sys.stderr)
        return 2
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main())
