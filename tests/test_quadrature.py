import unittest

from infrared_camera.quadrature import QuadratureDecoder

A_LEADS = [(0, 1), (0, 0), (1, 0), (1, 1)]
B_LEADS = [(1, 0), (0, 0), (0, 1), (1, 1)]


def feed(decoder: QuadratureDecoder, samples: list) -> list:
    return [decoder.update(a, b) for a, b in samples]


class QuadratureDecoderTest(unittest.TestCase):
    def test_counts_one_detent_per_cycle_in_the_leading_phase_direction(self) -> None:
        for samples, direction in ((A_LEADS, 1), (B_LEADS, -1)):
            with self.subTest(direction=direction):
                decoder = QuadratureDecoder()

                counts = feed(decoder, samples * 2)

                self.assertEqual(counts, [0, 0, 0, direction] * 2)

    def test_counts_nothing_when_contacts_bounce_back_to_the_detent(self) -> None:
        decoder = QuadratureDecoder()

        counts = feed(decoder, [(0, 1), (1, 1), (0, 1), (0, 0), (0, 1), (1, 1)])

        self.assertEqual(sum(counts), 0)

    def test_counts_the_detent_when_a_sample_is_missed(self) -> None:
        decoder = QuadratureDecoder()

        counts = feed(decoder, [(0, 1), (1, 0), (1, 1)])

        self.assertEqual(sum(counts), 1)


if __name__ == "__main__":
    unittest.main()
