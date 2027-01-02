import argparse
import getpass
import sys

from pathlib import Path

from .vault import Vault, VaultError


def main():
    parser = argparse.ArgumentParser(
        prog="arx-cli",
        description="ARX - Encrypted virtual vault filesystem",
    )

    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser("create")
    create.add_argument("path")

    add = commands.add_parser("add")
    add.add_argument("vault")
    add.add_argument("file")
    add.add_argument("--name")

    extract = commands.add_parser("extract")
    extract.add_argument("vault")
    extract.add_argument("name")
    extract.add_argument("destination")

    mount = commands.add_parser("mount", help="Unlock and mount a vault")
    mount.add_argument("vault")
    mount.add_argument("mountpoint", help="Drive letter, e.g. V:")
    mount.add_argument("--debug", action="store_true")

    args = parser.parse_args()

    try:
        if args.command == "create":
            password = getpass.getpass("Create vault password: ")
            confirmation = getpass.getpass("Confirm password: ")

            if password != confirmation:
                raise VaultError("Passwords do not match")

            Vault.create(Path(args.path), password)
            print("Vault created.")

        elif args.command == "add":
            vault = Vault(Path(args.vault))
            password = getpass.getpass("Vault password: ")
            data_key = vault.authenticate(password)

            source = Path(args.file)
            name = args.name or source.name
            vault.add_file(source, name, data_key)
            print("File encrypted and added to vault.")

        elif args.command == "extract":
            vault = Vault(Path(args.vault))
            password = getpass.getpass("Vault password: ")
            data_key = vault.authenticate(password)

            vault.extract_file(
                args.name,
                Path(args.destination),
                data_key,
            )
            print("File extracted.")

        elif args.command == "mount":
            if sys.platform != "win32":
                raise VaultError("The WinFsp mount is currently Windows-only.")

            vault = Vault(Path(args.vault))
            password = getpass.getpass("Vault password: ")
            data_key = vault.authenticate(password)

            from .filesystem import mount_vault

            fs = None
            try:
                fs = mount_vault(vault, data_key, args.mountpoint, args.debug)
                print(f"ARX mounted at {args.mountpoint}")
                print("Writable mode. Press Ctrl+C here to flush, lock and unmount.")
                while True:
                    try:
                        input()
                    except EOFError:
                        break
            except KeyboardInterrupt:
                pass
            finally:
                if fs is not None:
                    fs.stop()
                # Best-effort release of the Python reference. Python does
                # not guarantee cryptographic zeroization of immutable bytes.
                del data_key
                print("Vault unmounted.")

    except VaultError as exc:
        parser.exit(1, f"Error: {exc}\n")
    except OSError as exc:
        parser.exit(1, f"Operating system error: {exc}\n")


if __name__ == "__main__":
    main()
