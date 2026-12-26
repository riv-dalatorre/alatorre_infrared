"""Text typed with the knob, a character at a time, from a wheel of characters in groups."""
from __future__ import annotations

import string
from typing import Tuple

_GROUPS: Tuple[Tuple[str, str], ...] = (  # (name, characters)
    ("abc", string.ascii_lowercase),
    ("ABC", string.ascii_uppercase),
    ("123", string.digits),
    ("#+=", " " + string.punctuation),
)


class TextEntry:
    """Text typed a character at a time: turning chooses a character in the chosen group, and switching groups
    chooses the group. After the last group comes finishing, as a group of its own. Both wrap round.
    """

    GROUP_NAMES = tuple(name for name, _ in _GROUPS) + ("OK",)

    def __init__(self, max_length: int) -> None:
        self._max_length = max_length
        self._text = ""
        self._group = 0
        self._positions = [0] * len(_GROUPS)  # each group's chosen character, kept while another group is chosen

    @property
    def text(self) -> str:
        return self._text

    @property
    def group(self) -> int:
        """Index of the chosen group in GROUP_NAMES."""
        return self._group

    @property
    def at_done(self) -> bool:
        """Whether finishing, rather than a character, is chosen."""
        return self._group == len(_GROUPS)

    @property
    def characters(self) -> str:
        """The chosen group's characters; "" while finishing is chosen."""
        return "" if self.at_done else _GROUPS[self._group][1]

    @property
    def position(self) -> int:
        """Index in characters of the chosen character; 0 while finishing is chosen."""
        return 0 if self.at_done else self._positions[self._group]

    def turn(self, detents: int) -> None:
        """Moves the choice along the chosen group's characters; does nothing while finishing is chosen."""
        if not self.at_done:
            self._positions[self._group] = (self.position + detents) % len(self.characters)

    def switch_group(self, detents: int) -> None:
        self._group = (self._group + detents) % len(self.GROUP_NAMES)

    def type(self) -> None:
        """Adds the chosen character to the text, unless the text is at its maximum length or finishing is chosen."""
        if not self.at_done and len(self._text) < self._max_length:
            self._text += self.characters[self.position]

    def delete(self) -> None:
        """Removes the text's last character, if it has one."""
        self._text = self._text[:-1]
