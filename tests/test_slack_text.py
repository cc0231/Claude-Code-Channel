import pytest

from slack_text import plain_text, split_message


@pytest.mark.parametrize(
    ("slack", "expected"),
    [
        ("if a &lt; b &amp;&amp; c &gt; 0", "if a < b && c > 0"),
        ("&amp;lt; stays escaped once", "&lt; stays escaped once"),
        ("<@U123> hello", "hello"),
        ("open <http://README.md|README.md>", "open README.md"),
        ("see <https://x.org/a?b=1&amp;c=2>", "see https://x.org/a?b=1&c=2"),
        ("see <https://x.org/a|the docs>", "see the docs (https://x.org/a)"),
        ("mail <mailto:a@b.org|a@b.org> in <#C1|general>", "mail a@b.org in #general"),
        ("<!here> List&lt;int&gt;", "@here List<int>"),
    ],
)
def test_slack_markup_becomes_plain_text(slack, expected):
    assert plain_text(slack) == expected


def test_short_messages_stay_whole():
    assert split_message(" hello ") == ["hello"]
    assert split_message("") == [""]


def test_long_messages_lose_nothing_and_respect_the_limit():
    lines = [f"line {number} " + "x" * (number % 90) for number in range(400)] + ["y" * 5000]
    chunks = split_message("\n".join(lines), 1000)
    assert max(map(len, chunks)) <= 1000
    assert "".join(chunks).replace("\n", "") == "".join(lines)


def test_code_blocks_are_closed_and_reopened():
    text = "intro\n```\n" + "\n".join(f"code {number}" for number in range(300)) + "\n```\nend"
    chunks = split_message(text, 500)
    assert len(chunks) > 3
    assert all(chunk.count("```") % 2 == 0 for chunk in chunks)
    assert max(map(len, chunks)) <= 500
