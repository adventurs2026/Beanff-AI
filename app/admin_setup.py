"""Local admin password setup/recovery: python -m app.admin_setup [--check | --reset]."""

import argparse
from getpass import getpass
import sys
from app.services.admin_auth import is_configured, setup_account
from app.settings import get_base_settings
from app.state_files import StateFileError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Set up the BeanFF administrator password.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Exit 0 when configured, otherwise 3; do not prompt.")
    mode.add_argument("--reset", action="store_true", help="Replace administrator credentials and revoke all sessions.")
    args = parser.parse_args(argv)
    settings = get_base_settings()
    if args.check:
        return 0 if is_configured(settings) else 3

    if (settings.state_dir / "admin-auth.json").exists() and not args.reset:
        print("Administrator credentials already exist. Use --reset for account recovery.", file=sys.stderr)
        return 1
    try:
        password = getpass("New administrator password (at least 12 characters): ")
        repeated = getpass("Repeat administrator password: ")
        if password != repeated:
            raise ValueError("Passwords do not match. No credentials were changed.")
        if not 12 <= len(password) <= 1024:
            raise ValueError("Choose a password between 12 and 1024 characters. No credentials were changed.")
        setup_account(settings, password, reset=args.reset)
    except (EOFError, KeyboardInterrupt):
        print("\nSetup cancelled. No credentials were changed.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (StateFileError, OSError):
        print("Unable to save administrator credentials. Check the state directory permissions and disk.", file=sys.stderr)
        return 1
    print("Administrator account saved. Sign in with your password.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
