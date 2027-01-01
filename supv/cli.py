"""Command line parsing and wiring for supervisor.py."""

from __future__ import annotations

import argparse
import sys
import traceback

from . import __version__
from .device import MacBackend
from .flow import App
from .report import Reporter, make_log_path
from .settings import Paths, Settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="supervisor.py",
        description=(
            "Supervise your own iPhone on iOS 27 over USB without erasing it, then enroll it in your MDM server. "
            "For personal use on your own devices only. Version " + __version__ + "."
        ),
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    sub.add_parser(
        "check",
        help="Show the connected iPhone, iOS version, trust state, and current supervision state. Changes nothing.",
    )
    sub.add_parser(
        "pair",
        help="Pair this Mac with the iPhone. Tap Trust and type your passcode on the iPhone.",
    )
    prepare = sub.add_parser(
        "prepare",
        help="Make the small backup and restore it without system files. The iPhone restarts into the setup screens.",
    )
    prepare.add_argument(
        "--yes",
        action="store_true",
        help="Skip the safety question. Use it only when Find My is off and a full backup is made.",
    )

    supervise = sub.add_parser(
        "supervise",
        help="Pair again if needed, send SetCloudConfiguration with retries, and read it back with GetCloudConfiguration.",
    )
    supervise.add_argument(
        "--yes",
        action="store_true",
        help="Skip the safety question. Use it only when Find My is off and a full backup is made.",
    )
    supervise.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="How many seconds to keep retrying. Default: 180.",
    )
    supervise.add_argument(
        "--organization",
        default=None,
        help="Owner name shown for the iPhone. Default: the saved value, or Andrew.",
    )

    sub.add_parser(
        "status",
        help="Show supervision state, installed profiles, and the saved MDM server URL. Changes nothing.",
    )

    enroll = sub.add_parser(
        "enroll",
        help="Save your MDM server URL, get the enrollment profile, and install it on the supervised iPhone.",
    )
    enroll.add_argument(
        "--server",
        default=None,
        help="Your MDM server enrollment URL. It is saved in settings for later runs.",
    )
    enroll.add_argument(
        "--file",
        dest="profile_file",
        default=None,
        help="Use a local .mobileconfig enrollment profile file instead of downloading it.",
    )
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2

    paths = Paths.for_home()
    try:
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        paths.data_dir.mkdir(parents=True, exist_ok=True)
        reporter = Reporter(make_log_path(paths.logs_dir))
    except OSError as error:
        print(f"ERROR: Could not create the log folder or the log file: {error}")
        print("RESULT: FAILED. Nothing was changed on the iPhone.")
        return 1

    try:
        settings = Settings.load(paths.settings_path)
        organization = getattr(args, "organization", None)
        if organization:
            settings.organization = organization.strip() or settings.organization
            try:
                settings.save()
            except OSError as error:
                reporter.warn(f"Could not save the organization name: {error}")

        backend = MacBackend(paths, notify=reporter.info)
        app = App(
            backend,
            reporter,
            settings,
            paths,
            yes=bool(getattr(args, "yes", False)),
            timeout_seconds=float(getattr(args, "timeout", 180.0)),
        )
        if args.command == "check":
            code = app.check()
        elif args.command == "pair":
            code = app.pair()
        elif args.command == "prepare":
            code = app.prepare()
        elif args.command == "supervise":
            code = app.supervise()
        elif args.command == "status":
            code = app.status()
        elif args.command == "enroll":
            code = app.enroll(server=args.server, profile_file=args.profile_file)
        else:
            parser.print_help()
            code = 2
        reporter.info(f"Log file: {reporter.log_path}")
        return code
    except KeyboardInterrupt:
        reporter.line("")
        reporter.result_failed(
            "Stopped by you (Control C). The iPhone may be in the middle of a step. Run check to see its state."
        )
        return 130
    except Exception as error:  # noqa: BLE001 - last resort: plain error line, details in the log
        reporter.error(f"Unexpected error: {type(error).__name__}: {error}")
        reporter.note(traceback.format_exc())
        reporter.result_failed("The command stopped with an unexpected error. The exact error is in the log file.")
        return 1
    finally:
        reporter.close()


if __name__ == "__main__":
    sys.exit(main())
