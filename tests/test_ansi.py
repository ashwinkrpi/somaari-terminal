"""ANSI parser: SGR subset, stripping, carriage returns, chunk boundaries."""

from __future__ import annotations

import pytest

from somaari_terminal.ansi import AnsiParser, CarriageReturn, Text

CR = CarriageReturn()


def parse(*chunks):
    parser = AnsiParser()
    tokens = []
    for chunk in chunks:
        tokens.extend(parser.feed(chunk))
    return tokens + parser.flush()


def text_of(tokens):
    return "".join(t.text for t in tokens if isinstance(t, Text))


def test_plain_text():
    assert parse("hello\n") == [Text("hello\n")]


def test_colours_bold_and_reset():
    tokens = parse("a\x1b[31mred\x1b[1mbold\x1b[22mthin\x1b[0mplain")
    assert tokens == [
        Text("a"),
        Text("red", fg=1),
        Text("bold", fg=1, bold=True),
        Text("thin", fg=1),
        Text("plain"),
    ]


def test_bright_default_and_combined():
    assert parse("\x1b[01;94mx\x1b[39my\x1b[m") == [Text("x", 12, True), Text("y", None, True)]


@pytest.mark.parametrize(
    ("seq", "fg"),
    [("38;5;3", 3), ("38;5;11", 11), ("38;5;208", None), ("38;2;255;0;0", None)],
)
def test_extended_colours(seq, fg):
    assert parse(f"\x1b[{seq}mx") == [Text("x", fg)]


def test_extended_colour_params_not_misread():
    # 38;2;1;... must not turn the trailing "1" into bold.
    assert parse("\x1b[38;2;1;1;1mx") == [Text("x")]
    assert parse("\x1b[48;5;1;32mx") == [Text("x", 2)]  # background ignored, fg kept


def test_strips_non_sgr_escapes_and_controls():
    raw = "\x1b]0;title\x07\x1b[2J\x1b[H\x1b[?25la\x07b\x1b(Bc\x1b=d\x08e\tf"
    assert text_of(parse(raw)) == "abcde\tf"


def test_crlf_becomes_lf():
    assert parse("a\r\nb\r\n") == [Text("a\nb\n")]


def test_lone_cr_is_a_token():
    assert parse("10%\r50%\r100%\n") == [Text("10%"), CR, Text("50%"), CR, Text("100%\n")]


def test_crlf_split_across_chunks():
    assert text_of(parse("a\r", "\nb")) == "a\nb"
    assert CR not in parse("a\r", "\nb")


def test_cr_at_end_of_stream_is_flushed():
    assert parse("50%\r") == [Text("50%"), CR]


def test_escape_split_across_chunks():
    assert parse("x\x1b[3", "1mred") == [Text("x"), Text("red", fg=1)]
    assert parse("\x1b", "[1mb") == [Text("b", bold=True)]
    assert text_of(parse("\x1b]0;ti", "tle\x07ok")) == "ok"


def test_state_persists_between_chunks():
    assert parse("\x1b[32m", "green") == [Text("green", fg=2)]


def test_feed_plain_matches_feed_across_chunks():
    chunks = ["\x1b[31mred\x1b[0m text\r", "\n50%\r\x1b[0m\n", "x\x1b[3", "1mred\r"]
    p1, p2 = AnsiParser(), AnsiParser()
    tokens = [t for c in chunks for t in p1.feed(c)] + p1.flush()
    plain_tokens: list[str] = [""]
    for c in chunks:
        for i, seg in enumerate(p2.feed_plain(c)):
            if i:
                plain_tokens.append(seg)
            else:
                plain_tokens[-1] += seg
    if p2.flush():
        plain_tokens.append("")
    expected = [""]
    for t in tokens:
        if isinstance(t, Text):
            expected[-1] += t.text
        else:
            expected.append("")
    assert plain_tokens == expected
