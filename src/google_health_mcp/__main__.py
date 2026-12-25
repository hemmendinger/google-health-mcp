"""The command line: `serve`, which MCP clients start, and `auth`, which the owner runs in a terminal."""

from __future__ import annotations

import argparse
import io
import sys
from collections.abc import Sequence

from .auth import DEFAULT_PORT
from .config import state_folder
from .scopes import BY_NAME


def main(arguments: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(arguments)
    if options.command == "auth":
        return _auth(options)
    return _serve()


def _port(text: str) -> int:
    if not (text.isdecimal() and 1 <= int(text) <= 65_535):
        raise argparse.ArgumentTypeError("a port is a number from 1 to 65535")
    return int(text)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="google-health-mcp", description="Read-only MCP server for one person's Google Health data."
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.add_parser("serve", help="talk MCP on standard input and output (the default)")
    auth = commands.add_parser("auth", help="sign in to Google, in a terminal")
    auth.add_argument(
        "--skip-scope",
        action="append",
        default=[],
        choices=list(BY_NAME),
        metavar="NAME",
        help="leave out one permission; can be repeated. One of: " + ", ".join(BY_NAME),
    )
    auth.add_argument(
        "--switch-account", action="store_true", help="accept another Google Account than the one so far"
    )
    auth.add_argument(
        "--port",
        type=_port,
        default=DEFAULT_PORT,
        help="local port for Google's answer (default: %(default)s)",
    )
    auth.add_argument("--no-browser", action="store_true", help="only print the address, open no browser")
    auth.add_argument(
        "--paste", action="store_true", help="paste Google's answer instead of listening for it"
    )
    auth.add_argument(
        "--plaintext-token",
        action="store_true",
        help="store the sign-in unencrypted, where systemd-creds does not work (Linux only)",
    )
    return parser


def _auth(options: argparse.Namespace) -> int:
    from . import signin

    if isinstance(sys.stdout, io.TextIOWrapper):
        # A message from Google can hold characters that the terminal cannot show.
        sys.stdout.reconfigure(errors="replace")
    return signin.run(
        signin.Options(
            switch_account=options.switch_account,
            skip_scopes=tuple(options.skip_scope),
            port=options.port,
            open_browser=not options.no_browser,
            paste=options.paste,
            plaintext_token=options.plaintext_token,
        ),
        state_folder(),
    )


def _serve() -> int:
    from .server import build_server

    if sys.stdin.isatty():
        print(  # to standard error, because standard output is the protocol stream
            "This is an MCP server. It waits for an MCP client on its standard input. To sign in to Google, "
            "run this command again with `auth`.",
            file=sys.stderr,
        )
    build_server().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
