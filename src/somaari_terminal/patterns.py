"""Command patterns for the security policy: `program [word…] [-x] [--long] [-single] [$] [# why]`.

Used by config.py (validation) and security.py (matching). Pure, no I/O, no Qt.

- `program` is a basename (`rm`, `git`).
- bare words are subcommands/arguments (`git reset`, `systemctl stop`).
- `-x` (one letter) matches inside short-option clusters: `rm -r` matches `rm -rf`.
- `--long` matches `--long`, `--long=…`, and GNU-style abbreviations (`--rec` for `--recursive`).
- `-single` (single dash, several letters, as `find -delete`) must match exactly.
- a trailing `$` means "no further positional arguments" (only meaningful for allowlists).
- `# text` after the pattern is the human reason shown in the confirmation dialog.

Matching is deliberately asymmetric so each list fails safe:
- `matches_anywhere` (confirm and deny lists): words appear anywhere in order among the
  positionals, so `git -C repo reset --hard` still needs confirmation.
- `matches_leading` (allowlists): words must be exactly the leading positionals, so
  `git -C repo status` is not treated as the read-only `git status`.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from dataclasses import dataclass

_PROGRAM = re.compile(r"^[A-Za-z0-9_.+\[:-]+$")


@dataclass(frozen=True, slots=True)
class CommandPattern:
    raw: str
    program: str
    words: tuple[str, ...]
    flags: tuple[str, ...]
    exact_positionals: bool = False
    why: str = ""

    @property
    def reason(self) -> str:
        return self.why or f"`{self.raw}` needs confirmation"


@functools.lru_cache(maxsize=1024)
def parse_pattern(text: str) -> CommandPattern:
    """Parse one pattern string; ValueError if it is empty or malformed."""
    body, _, why = text.partition("#")
    tokens = body.split()
    if not tokens:
        raise ValueError(f"empty command pattern: {text!r}")
    program, *rest = tokens
    if program.startswith("-") or not _PROGRAM.match(program):
        raise ValueError(f"pattern must start with a program name: {text!r}")
    exact = False
    if rest and rest[-1] == "$":
        exact = True
        rest = rest[:-1]
    words: list[str] = []
    flags: list[str] = []
    for tok in rest:
        if tok == "$":
            raise ValueError(f"`$` may only end a pattern: {text!r}")
        if tok.startswith("-"):
            if tok in ("-", "--") or tok.startswith("---"):
                raise ValueError(f"bad option {tok!r} in pattern {text!r}")
            flags.append(tok)
        else:
            words.append(tok)
    return CommandPattern(
        raw=" ".join(tokens),
        program=program,
        words=tuple(words),
        flags=tuple(flags),
        exact_positionals=exact,
        why=why.strip(),
    )


def split_args(args: Sequence[str | None]) -> tuple[list[str | None], list[str]]:
    """(positionals, options). Everything after `--` is positional; `-` alone is positional."""
    positionals: list[str | None] = []
    options: list[str] = []
    end_of_options = False
    for arg in args:
        if arg is None:
            positionals.append(None)
        elif end_of_options:
            positionals.append(arg)
        elif arg == "--":
            end_of_options = True
        elif arg.startswith("-") and arg != "-":
            options.append(arg)
        else:
            positionals.append(arg)
    return positionals, options


def has_flag(options: Sequence[str], flag: str) -> bool:
    """Whether `flag` (in pattern syntax) is present among `options`."""
    if flag.startswith("--"):
        for opt in options:
            if not opt.startswith("--"):
                continue
            name = opt.split("=", 1)[0]
            # Exact, or a GNU abbreviation of at least 3 letters (`--rec` for `--recursive`).
            if name == flag or (len(name) >= 5 and flag.startswith(name)):
                return True
        return False
    if len(flag) == 2:
        letter = flag[1]
        return any(
            opt.startswith("-") and not opt.startswith("--") and letter in opt[1:]
            for opt in options
        )
    return flag in options


def _flags_present(pattern: CommandPattern, options: Sequence[str]) -> bool:
    return all(has_flag(options, f) for f in pattern.flags)


def matches_anywhere_parts(
    pattern: CommandPattern, positionals: Sequence[str | None], options: Sequence[str]
) -> bool:
    """Confirm/deny semantics on pre-split (positionals, options) for one program."""
    if pattern.words:
        it = iter(positionals)
        if not all(any(p == w for p in it) for w in pattern.words):
            return False
    return _flags_present(pattern, options)


def matches_leading_parts(
    pattern: CommandPattern, positionals: Sequence[str | None], options: Sequence[str]
) -> bool:
    """Allowlist semantics on pre-split (positionals, options) for one program."""
    n = len(pattern.words)
    if n and tuple(positionals[:n]) != pattern.words:
        return False
    if pattern.exact_positionals and len(positionals) != n:
        return False
    return _flags_present(pattern, options)


def matches_anywhere(pattern: CommandPattern, program: str, args: Sequence[str | None]) -> bool:
    """Confirm/deny semantics: words as an in-order subsequence of the positionals."""
    if program != pattern.program:
        return False
    positionals, options = split_args(args)
    return matches_anywhere_parts(pattern, positionals, options)


def matches_leading(pattern: CommandPattern, program: str, args: Sequence[str | None]) -> bool:
    """Allowlist semantics: words are exactly the leading positionals."""
    if program != pattern.program:
        return False
    positionals, options = split_args(args)
    return matches_leading_parts(pattern, positionals, options)


# --- defaults (mirrored in config/default.yaml; a test keeps them in sync) -----------------

DEFAULT_USER_CONFIRM: tuple[str, ...] = (
    "rm -r  # deletes recursively",
    "rm -R  # deletes recursively",
    "rm --recursive  # deletes recursively",
    "rm -f  # deletes without asking",
    "rm --force  # deletes without asking",
    "find -delete  # deletes every match",
    "dd  # writes raw data",
    "fdisk  # edits partition tables",
    "sfdisk  # edits partition tables",
    "parted  # edits partition tables",
    "wipefs  # erases filesystem signatures",
    "chmod -R  # changes permissions recursively",
    "chmod --recursive  # changes permissions recursively",
    "chown -R  # changes ownership recursively",
    "chown --recursive  # changes ownership recursively",
    "chgrp -R  # changes ownership recursively",
    "systemctl start  # changes a system service",
    "systemctl stop  # changes a system service",
    "systemctl restart  # changes a system service",
    "systemctl enable  # changes a system service",
    "systemctl disable  # changes a system service",
    "systemctl mask  # changes a system service",
    "systemctl reboot  # restarts the Pi",
    "systemctl poweroff  # shuts the Pi down",
    "reboot  # restarts the Pi",
    "shutdown  # shuts the Pi down",
    "poweroff  # shuts the Pi down",
    "halt  # shuts the Pi down",
    "apt install  # changes installed packages",
    "apt remove  # changes installed packages",
    "apt purge  # changes installed packages",
    "apt autoremove  # changes installed packages",
    "apt-get install  # changes installed packages",
    "apt-get remove  # changes installed packages",
    "apt-get purge  # changes installed packages",
    "apt-get autoremove  # changes installed packages",
    "dpkg -i  # changes installed packages",
    "dpkg -r  # changes installed packages",
    "dpkg -P  # changes installed packages",
    "dpkg --install  # changes installed packages",
    "dpkg --remove  # changes installed packages",
    "dpkg --purge  # changes installed packages",
    "docker rm  # deletes containers",
    "docker rmi  # deletes images",
    "docker prune  # deletes Docker data",
    "docker container rm  # deletes containers",
    "docker image rm  # deletes images",
    "docker volume rm  # deletes volumes",
    "git reset --hard  # discards uncommitted work",
    "git clean -f  # deletes untracked files",
    "git clean --force  # deletes untracked files",
    "git push -f  # overwrites remote history",
    "git push --force  # overwrites remote history",
    "git push --force-with-lease  # overwrites remote history",
    "crontab -r  # deletes your crontab",
)

DEFAULT_AI_READONLY: tuple[str, ...] = (
    "ls",
    "pwd",
    "cat",
    "head",
    "tail",
    "wc",
    "grep",
    "find",
    "du",
    "df",
    "free",
    "ps",
    "uptime",
    "uname",
    "whoami",
    "id",
    "date",
    "which",
    "file",
    "stat",
    "lsblk",
    "lscpu",
    "lsusb",
    "nproc",
    "echo",
    "sort",
    "uniq",
    "hostname $",
    "ip addr",
    "ip a",
    "ip route",
    "ip r",
    "ip link",
    "ss",
    "vcgencmd measure_temp",
    "vcgencmd get_throttled",
    "git status",
    "git log",
    "git diff",
    "git branch $",  # listing only; a name argument creates a branch
    "git show",
    "docker ps",
    "docker images",
    "docker logs",
    "docker stats --no-stream",
)

DEFAULT_AI_READONLY_DENY: tuple[str, ...] = (
    "tail -f  # follows forever",
    "tail -F  # follows forever",
    "tail --follow  # follows forever",
    "find -delete  # deletes files",
    "find -exec  # runs other commands",
    "find -execdir  # runs other commands",
    "find -ok  # runs other commands",
    "find -okdir  # runs other commands",
    "find -fprint  # writes files",
    "find -fprint0  # writes files",
    "find -fprintf  # writes files",
    "find -fls  # writes files",
    "sort -o  # writes files",
    "sort --output  # writes files",
    "date -s  # sets the clock",
    "date --set  # sets the clock",
    "ip addr add  # changes the network",
    "ip addr del  # changes the network",
    "ip addr flush  # changes the network",
    "ip addr change  # changes the network",
    "ip addr replace  # changes the network",
    "ip a add  # changes the network",
    "ip a del  # changes the network",
    "ip a flush  # changes the network",
    "ip route add  # changes the network",
    "ip route del  # changes the network",
    "ip route flush  # changes the network",
    "ip route change  # changes the network",
    "ip route replace  # changes the network",
    "ip r add  # changes the network",
    "ip r del  # changes the network",
    "ip link set  # changes the network",
    "ip link add  # changes the network",
    "ip link del  # changes the network",
    "ss -K  # kills sockets",
    "ss --kill  # kills sockets",
    "git branch -d  # deletes a branch",
    "git branch -D  # deletes a branch",
    "git branch --delete  # deletes a branch",
    "git branch -m  # renames a branch",
    "git branch -M  # renames a branch",
    "git branch --move  # renames a branch",
    "git branch -c  # copies a branch",
    "git branch -C  # copies a branch",
    "git branch --copy  # copies a branch",
    "git branch -u  # changes upstream",
    "git branch --set-upstream-to  # changes upstream",
    "git branch --unset-upstream  # changes upstream",
    "git branch -f  # moves a branch",
    "git branch --force  # moves a branch",
    "git branch --edit-description  # opens an editor",
    "git diff --output  # writes files",
    "git log --output  # writes files",
    "git show --output  # writes files",
    "docker logs -f  # follows forever",
    "docker logs --follow  # follows forever",
)
