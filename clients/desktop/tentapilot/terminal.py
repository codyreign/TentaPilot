"""Local read-only console for a bounded system CLI. No command interpreter."""
import sys
import time


def main():
    import ctypes

    # Standard streams may point at the GUI. Only use this process's own
    # console. Never read keys, run input, or persist the displayed output.
    ctypes.windll.kernel32.SetConsoleTitleW("TentaPilot")
    with open("CONOUT$", "w", encoding="utf-8") as screen:
        for raw in iter(sys.stdin.buffer.readline, b""):
            line = raw[:1024].decode("oem", errors="replace").rstrip()
            print("".join(c for c in line if c.isprintable()), file=screen, flush=True)
        print("\nThis window will close in one minute.", file=screen, flush=True)
        time.sleep(60)


if __name__ == "__main__":
    main()
