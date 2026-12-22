import re
from collections.abc import Iterator

FENCE = "```"
SPECIAL = re.compile(r"<([^<>|]+)(?:\|([^<>]*))?>")


def _readable(match: re.Match) -> str:
    target, label = match[1], match[2]
    if target.startswith("@"):
        return ""
    if target.startswith("#"):
        return f"#{label or target[1:]}"
    if target.startswith("!"):
        return label or f"@{target[1:]}"
    bare = re.sub(r"^(https?://|mailto:|tel:)", "", target)
    if not label or label == target:
        return target
    return label if label.rstrip("/") == bare.rstrip("/") else f"{label} ({target})"


def plain_text(slack_text: str) -> str:
    text = SPECIAL.sub(_readable, slack_text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").strip()


def _short_lines(text: str, limit: int) -> Iterator[str]:
    for line in text.split("\n"):
        while len(line) > limit:
            yield line[:limit]
            line = line[limit:]
        yield line


def split_message(text: str, limit: int = 3500) -> list[str]:
    room = limit - 2 * (len(FENCE) + 1)
    chunks: list[str] = []
    current: list[str] = []
    in_code = False
    for line in _short_lines(text.strip(), room):
        if current and sum(map(len, current)) + len(current) + len(line) > room:
            chunks.append("\n".join([*current, FENCE] if in_code else current))
            current = [FENCE] if in_code else []
        current.append(line)
        if line.count(FENCE) % 2:
            in_code = not in_code
    return [*chunks, "\n".join(current)]
