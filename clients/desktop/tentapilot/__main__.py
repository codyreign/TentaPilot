"""Fixed launcher boundary. Unknown commands cannot start the UI or a device."""

import sys
from . import HOME, windows_paths


def run():
    if len(sys.argv) < 5:
        return 2
    role, marker, edition, profile, *args = sys.argv[1:]
    distribution = marker.partition("/")[2]
    if role in ("speech", "chrome"):
        windows_paths(HOME.parent)
        if role == "speech":
            from .speech import main

            return main(args)
        from .chrome import native

        return native(args, HOME, distribution)
    if role != "desktop" or edition not in ("project", "community"):
        return 2
    windows_paths(HOME / "brain")
    if args:
        from .diagnostics import command

        return command(args, edition)
    from .ui import main

    return main(edition, profile, distribution)


if __name__ == "__main__":
    try:
        sys.exit(run())
    except Exception:
        # Do not leak private paths, voice data or field content to pipes.
        sys.exit(1)
