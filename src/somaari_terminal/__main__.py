"""Entry point: `somaari-terminal` / `python -m somaari_terminal`."""

from __future__ import annotations

import argparse
import sys

from somaari_terminal import __version__


def _check() -> int:
    from somaari_terminal.config import ConfigError, app_paths, get_config

    paths = app_paths()

    def status(p) -> str:
        return "exists" if p.exists() else "not present"

    print(f"somaari-terminal {__version__}")
    print(f"default config : {paths.default_config} ({status(paths.default_config)})")
    print(f"user config    : {paths.config_file} ({status(paths.config_file)})")
    print(f"data dir       : {paths.data_dir} ({status(paths.data_dir)})")
    print(f"log dir        : {paths.log_dir} ({status(paths.log_dir)})")
    print(f"history dir    : {paths.history_dir} ({status(paths.history_dir)})")
    try:
        cfg = get_config()
    except ConfigError as e:
        print(f"config         : INVALID\n{e}", file=sys.stderr)
        return 2
    log_state = f"on, {cfg.logging.level}" if cfg.logging.enabled else "off"
    print(
        f"config         : OK (logging {log_state}"
        f", cloud {'allowed' if cfg.privacy.allow_cloud else 'off'}"
        f", ollama {'enabled' if cfg.ollama.enabled else 'off'})"
    )
    return 0


def _about(copy: bool) -> int:
    from somaari_terminal import about, openers

    if not copy:
        print("\n".join(about.about_lines()))
        return 0
    text = about.debug_text()
    tool = openers.copy_to_clipboard(text)
    sequence = None if tool else openers.osc52(text)
    if tool:
        print(f"Debug info copied to the clipboard ({tool}).")
    elif sequence and sys.stdout.isatty():
        # No clipboard tool or no display (SSH): ask the user's own terminal to copy it.
        sys.stdout.write(sequence)
        print("Debug info sent to your terminal's clipboard (OSC 52).")
        print("Some terminals ignore it: if nothing was copied, run `somaari-terminal --about`.")
    else:
        print(text, end="")
        print("(No clipboard tool found: wl-copy, xclip, pbcopy or clip.exe. Copy the text above.)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="somaari-terminal", description="Smart terminal for the Pi."
    )
    parser.add_argument("--check", action="store_true", help="print resolved paths and exit")
    parser.add_argument("--version", action="version", version=f"somaari-terminal {__version__}")
    parser.add_argument(
        "--about", action="store_true", help="print version, developer and debug info and exit"
    )
    parser.add_argument(
        "--copy", action="store_true", help="with --about: copy the debug info to the clipboard"
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="command-line mode in this terminal (the default when there is no display, e.g. SSH)",
    )
    parser.add_argument(
        "--profile",
        action="store_true",
        help="log startup phases and per-input timings (ms) and memory to stderr and the app log",
    )
    args = parser.parse_args(argv)
    if args.copy and not args.about:
        parser.error("--copy needs --about")

    if args.about or args.check:  # the GUI path migrates in app.run(), where it can log
        from somaari_terminal.config import migrate_legacy_dirs

        for note in migrate_legacy_dirs():
            print(f"somaari-terminal: {note}", file=sys.stderr)
    if args.about:
        return _about(args.copy)
    if args.check:
        return _check()
    if args.profile:
        from somaari_terminal import profiling

        profiling.enable()
        profiling.phase("main")
    from somaari_terminal import app

    if args.cli or not app.has_display():
        from somaari_terminal.cli import run_cli  # never imports Qt

        return run_cli(announce=not args.cli)
    return app.run()


if __name__ == "__main__":
    sys.exit(main())
