import unittest

from infrared_camera.animation import Tween

DURATION = 0.2


class TweenTest(unittest.TestCase):
    def test_reaches_the_target_when_the_duration_has_passed(self) -> None:
        tween = Tween(0, DURATION)

        tween.set(4, now=10.0)

        self.assertEqual(tween.value(10.0 + DURATION), 4)

    def test_moves_between_its_value_and_the_target_while_easing(self) -> None:
        tween = Tween(0, DURATION)

        tween.set(4, now=10.0)

        self.assertTrue(0 < tween.value(10.0 + DURATION / 2) < 4)

    def test_eases_on_from_where_it_was_when_the_target_changes_midway(self) -> None:
        tween = Tween(0, DURATION)
        tween.set(4, now=10.0)
        midway = 10.0 + DURATION / 2
        position = tween.value(midway)

        tween.set(8, now=midway)

        self.assertEqual(tween.value(midway), position)

    def test_keeps_easing_when_set_to_the_target_it_already_has(self) -> None:
        tween = Tween(0, DURATION)
        tween.set(4, now=10.0)
        midway = 10.0 + DURATION / 2

        tween.set(4, now=midway)

        self.assertTrue(tween.moving(midway + DURATION / 4))

    def test_stops_moving_when_jumped(self) -> None:
        tween = Tween(0, DURATION)
        tween.set(4, now=10.0)

        tween.jump(2)

        self.assertEqual((tween.value(10.0), tween.moving(10.0)), (2, False))


if __name__ == "__main__":
    unittest.main()
