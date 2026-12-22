import re

from langchain_core.output_parsers import BaseOutputParser


LIST_ITEM_RE = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+(.+)$")

WRAPPING_EMPHASIS_RE = re.compile(r"^(\*\*?)(\S(?:.*\S)?)\1$")

CODE_SPAN_RE = re.compile(r"`[^`]*`")


def _strip_wrapping_emphasis(item: str) -> str:
    """Return the item without bold or italic markup wrapped around all of it.

    Emphasis that covers only part of the item, such as ``**a** and **b**``, is
    kept. Asterisks inside code spans never count as emphasis, so a wholly bold
    item that quotes ``*args`` is still unwrapped.

    Args:
        item: A list item stripped of its marker.

    Returns:
        str: The item without its wrapping emphasis.
    """
    while (match := WRAPPING_EMPHASIS_RE.match(item)) and match.group(1) not in CODE_SPAN_RE.sub("", match.group(2)):
        item = match.group(2)
    return item


class NumberedListOutputParser(BaseOutputParser[list[str]]):
    """Parse a numbered or bulleted list (1. item / 1) item / - item) into a Python list."""

    def parse(self, text: str) -> list[str]:
        """Parse a numbered or bulleted list into a plain list of items.

        Keeps only lines that start with ``1.`` or ``1)`` numbering or a ``-``,
        ``*`` or ``•`` bullet, stripped of it, so preambles, headers and bare
        affirmations such as ``None`` are never mistaken for items. Bold or
        italic markup wrapped around a whole item is removed.

        Args:
            text: The list text to parse.

        Returns:
            list[str]: The parsed items.
        """
        results: list[str] = []
        for line in text.strip().splitlines():
            if (match := LIST_ITEM_RE.match(line)) and (item := _strip_wrapping_emphasis(item=match.group(1).strip())):
                results.append(item)
        return results

    @property
    def _type(self) -> str:
        """Return the parser type identifier used by LangChain.

        Returns:
            str: The type name ``"numbered_list"``.
        """
        return "numbered_list"
