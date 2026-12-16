#!/usr/bin/env python3
"""Cachivache keys in the desktop keyring (Secret Service, e.g. GNOME Keyring).

    secret.py store NAME   < key     save (replaces), the key read from stdin
    secret.py lookup NAME            print the key to stdout (for with-keys.sh)
    secret.py has NAME               exit 0 if saved, 1 if not (prints nothing;
                                     reads only metadata, never the key)
    Exit 3 means the keyring itself could not be used (reason on stderr).
    secret.py clear NAME             remove it

NAME is the environment variable the brain reads (OPENAI_API_KEY, ...).
Items are tagged service=io.github.sergiopesch.Cachivache, account=NAME,
so only Cachivache's own items are ever touched. Keys never go on the
command line (other users can read it) and are never logged.
Uses libsecret through PyGObject (/usr/bin/python3 on Ubuntu has it).
"""

import re
import sys

SERVICE = "io.github.sergiopesch.Cachivache"
NAMES = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in {"store", "lookup", "has", "clear"} or not NAMES.match(argv[2]):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        import gi

        gi.require_version("Secret", "1")
        from gi.repository import Secret
    except (ImportError, ValueError) as e:
        print(f"the keyring library is not available: {e}", file=sys.stderr)
        return 3
    schema = Secret.Schema.new(
        SERVICE,
        Secret.SchemaFlags.NONE,
        {"service": Secret.SchemaAttributeType.STRING, "account": Secret.SchemaAttributeType.STRING},
    )
    op, name = argv[1], argv[2]
    attrs = {"service": SERVICE, "account": name}
    try:
        if op == "store":
            key = sys.stdin.read().strip()
            if not key or any(c.isspace() for c in key) or len(key) > 4096:
                print("that does not look like an API key (empty, has spaces or is too long)", file=sys.stderr)
                return 1
            ok = Secret.password_store_sync(schema, attrs, Secret.COLLECTION_DEFAULT, f"Cachivache: {name}", key, None)
            return 0 if ok else 1
        if op == "clear":
            Secret.password_clear_sync(schema, attrs, None)
            return 0
        if op == "has":
            # Metadata only: the secret itself is not loaded.
            found = Secret.password_search_sync(schema, attrs, Secret.SearchFlags.NONE, None)
            return 0 if found else 1
        key = Secret.password_lookup_sync(schema, attrs, None)
        if not key:
            return 1
        sys.stdout.write(key)
        return 0
    except Exception as e:  # GLib.Error: locked keyring, no service, dismissed prompt
        print(f"keyring: {getattr(e, 'message', None) or type(e).__name__}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
