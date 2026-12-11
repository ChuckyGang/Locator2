"""Command line helpers: python -m locator2.cli set-password"""
import getpass
import sys

from . import store


def main():
    if sys.argv[1:] == ["set-password"]:
        a = getpass.getpass("New admin password: ")
        if len(a) < 8:
            sys.exit("Use at least 8 characters.")
        if a != getpass.getpass("Repeat: "):
            sys.exit("The two entries differ.")
        store.set_password(a)
        print("Admin password set.")
    else:
        sys.exit("usage: python -m locator2.cli set-password")


if __name__ == "__main__":
    main()
