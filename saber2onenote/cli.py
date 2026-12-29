"""Command line interface."""

import argparse
import getpass
import os
import sys
from pathlib import Path

from . import __version__, config, desktop, graph, jobs, saber
from .pages import Options


def _parser():
    parser = argparse.ArgumentParser(
        prog="saber2onenote",
        description="Convert handwritten notes between Saber and OneNote, keeping ink editable.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "input", type=Path, help="a .sba, .sbn2, .sbn or .zip file, or a folder of notes"
    )
    common.add_argument(
        "--paper", choices=["auto", "always", "never"], default="auto",
        help="add Saber's paper as a background picture: only when it is coloured "
        "(auto, the default), also when it is ruled or squared (always), or never",
    )
    common.add_argument(
        "--no-pressure", action="store_true", help="give every line an even width"
    )

    account = argparse.ArgumentParser(add_help=False)
    account.add_argument(
        "--client-id", default=os.environ.get("SABER2ONENOTE_CLIENT_ID") or config.CLIENT_ID,
        help="use your own Microsoft app registration's client ID",
    )
    account.add_argument(
        "--tenant", default="common",
        help="'common' (default), 'consumers' for personal-only apps, or a tenant ID",
    )
    account.add_argument(
        "--paste-token", action="store_true",
        help="ask for an access token instead, e.g. one copied from Graph Explorer",
    )

    p = commands.add_parser(
        "preview", parents=[common], help="write local HTML previews; uploads nothing"
    )
    p.add_argument("-o", "--output", type=Path, default=Path("preview"))

    u = commands.add_parser("upload", parents=[common, account],
                            help="Saber to OneNote: create pages from notes")
    u.add_argument("--notebook", default="Saber", help="notebook name (default: Saber)")
    u.add_argument(
        "--section", help="put everything in this section instead of one per Saber folder"
    )
    u.add_argument("--verify", action="store_true",
                   help="read each page back and count its ink strokes")
    u.add_argument("--force", action="store_true",
                   help="upload pages again even if they were uploaded before")

    d = commands.add_parser("download", parents=[account],
                            help="OneNote to Saber: save pages as Saber notes")
    d.add_argument("--notebook", help="notebook to read; leave it out to list them")
    d.add_argument("--section", help="only this section")
    d.add_argument("--page", help="only pages with this title")
    d.add_argument("-o", "--output", type=Path, default=Path("from-onenote"))
    d.add_argument("--join-numbered", action="store_true",
                   help="join pages titled 'Name (1)', 'Name (2)' … into one note")
    d.add_argument("--loose", action="store_true",
                   help="write .sbn2 files for Saber's own folder instead of .sba files")
    d.add_argument("--force", action="store_true",
                   help="download pages again even if they haven't changed")

    commands.add_parser("logout", help="forget the saved Microsoft sign-in")
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = _parser().parse_args(argv)
    try:
        if args.command == "logout":
            graph.sign_out()
            print("Signed out.")
            return 0
        if args.command == "download":
            return _download(args)
        sources = jobs.find_all([args.input])
        return {"preview": _preview, "upload": _upload}[args.command](args, sources)
    except (saber.SaberError, graph.GraphError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to carry on.", file=sys.stderr)
        return 130


def _options(args):
    return Options(pressure=not args.no_pressure, paper=args.paper)


def _preview(args, sources):
    result = jobs.make_previews(sources, args.output, _options(args))
    print(f"\n{result.done} preview(s) written to {args.output}; {result.failed} failed.")
    return 1 if result.failed else 0


def _sign_in(args):
    if args.paste_token:
        token = getpass.getpass("Access token (hidden as you paste): ").strip()
        token = token.removeprefix("Bearer ").strip()
        if not token:
            raise graph.GraphError("no token given")
        return lambda: token
    if args.client_id:
        return graph.DeviceLogin(args.client_id, args.tenant)
    raise graph.GraphError(
        "this needs --client-id or --paste-token; the README explains both")


def _expired(error):
    print(f"\nError: {error}.\nSign in again and rerun; finished work is skipped.",
          file=sys.stderr)
    return 1


def _client(args):
    explicit = args.paste_token or args.client_id != config.CLIENT_ID
    if not explicit and desktop.available():
        return desktop.DesktopOneNote()
    return jobs.connect(_sign_in(args), jobs.Reporter())


def _upload(args, sources):
    client = _client(args)
    try:
        result = jobs.upload(client, sources, args.notebook, args.section, _options(args),
                             args.force, args.verify)
    except graph.SignInExpired as e:
        return _expired(e)
    print(f"\n{result.done} page(s) created, {result.skipped} already uploaded, "
          f"{result.failed} failed.")
    return 1 if result.failed else 0


def _download(args):
    client = _client(args)
    notebooks = client.notebooks()
    wanted = (args.notebook or "").casefold()
    notebook = next((n for n in notebooks if n["displayName"].casefold() == wanted), None)
    if notebook is None:
        names = "\n".join(f"  {n['displayName']}" for n in notebooks) or "  (none)"
        if args.notebook:
            raise graph.GraphError(f"no notebook called {args.notebook!r}. You have:\n{names}")
        print(f"Choose one with --notebook NAME:\n{names}")
        return 0
    sections = None
    if args.section:
        sections = [
            (path, i) for path, i in client.sections(notebook["id"])
            if args.section.casefold() in (path[-1].casefold(), "/".join(path).casefold())]
        if not sections:
            raise graph.GraphError(
                f"no section called {args.section!r} in {notebook['displayName']}")
    try:
        result = jobs.download(client, notebook, args.output, sections, args.page,
                               join_numbered=args.join_numbered, loose=args.loose,
                               force=args.force)
    except graph.SignInExpired as e:
        return _expired(e)
    print(f"\n{result.done} note(s) saved to {args.output}, {result.skipped} unchanged, "
          f"{result.failed} failed.")
    return 1 if result.failed else 0
