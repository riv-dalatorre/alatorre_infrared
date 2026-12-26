import unittest

from infrared_camera.text_entry import TextEntry

MAX_LENGTH = 4
FINISHING = len(TextEntry.GROUP_NAMES) - 1  # its group's index


class TextEntryTest(unittest.TestCase):
    def test_adds_the_chosen_character_when_typing(self) -> None:
        entry = TextEntry(MAX_LENGTH)
        entry.turn(3)

        entry.type()

        self.assertEqual(entry.text, "d")

    def test_wraps_round_to_the_groups_last_character_when_turned_back_from_its_first(self) -> None:
        entry = TextEntry(MAX_LENGTH)
        entry.turn(-1)

        entry.type()

        self.assertEqual(entry.text, "z")

    def test_keeps_each_groups_chosen_character_when_switching_back_to_it(self) -> None:
        entry = TextEntry(MAX_LENGTH)
        entry.turn(2)
        entry.switch_group(2)
        entry.turn(5)
        entry.type()
        entry.switch_group(-2)

        entry.type()

        self.assertEqual(entry.text, "5c")

    def test_chooses_finishing_when_switching_back_from_the_first_group(self) -> None:
        entry = TextEntry(MAX_LENGTH)

        entry.switch_group(-1)

        self.assertEqual((entry.group, entry.at_done), (FINISHING, True))

    def test_adds_nothing_when_typing_while_finishing_is_chosen(self) -> None:
        entry = TextEntry(MAX_LENGTH)
        entry.type()
        entry.switch_group(-1)

        entry.type()

        self.assertEqual(entry.text, "a")

    def test_adds_nothing_when_typing_at_the_maximum_length(self) -> None:
        entry = TextEntry(MAX_LENGTH)
        for _ in range(MAX_LENGTH + 1):
            entry.type()
            entry.turn(1)

        self.assertEqual(entry.text, "abcd")

    def test_removes_the_last_character_when_deleting(self) -> None:
        entry = TextEntry(MAX_LENGTH)
        entry.type()
        entry.turn(1)
        entry.type()

        entry.delete()

        self.assertEqual(entry.text, "a")


if __name__ == "__main__":
    unittest.main()
