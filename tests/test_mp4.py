import os
import struct
import tempfile
import unittest
from typing import List, Sequence

from infrared_camera.mp4 import Mp4Error, Mp4Video

START = b"\x00\x00\x00\x01"
SPS = b"\x67\x64\x00\x28"  # NAL unit type 7
PPS = b"\x68\xee\x3c\x80"  # NAL unit type 8
TIMESCALE = 15360
FRAME_DURATION = 512  # in TIMESCALE units: 30 fps
FRAMES = [[b"\x65key0"], [b"\x41p1"], [b"\x41p2a", b"\x41p2b"], [b"\x65key3"], [b"\x41p4"]]
KEYFRAMES = [0, 3]
CHUNKS = [3, 2]  # frames per chunk, so the chunk table has two runs


def box(kind: bytes, *children: bytes) -> bytes:
    payload = b"".join(children)
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def full_box(kind: bytes, *children: bytes) -> bytes:
    return box(kind, b"\x00\x00\x00\x00", *children)  # version 0, no flags


def mp4(frames: Sequence[List[bytes]], keyframes: Sequence[int]) -> bytes:
    """Lays out an MP4 as ffmpeg muxes the camera's recordings: ftyp, mdat, then moov."""
    samples = [b"".join(struct.pack(">I", len(unit)) + unit for unit in units) for units in frames]
    ftyp = box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2avc1mp41")
    mdat_start = len(ftyp) + 8
    chunk_offsets, offset, first = [], mdat_start, 0
    for count in CHUNKS:
        chunk_offsets.append(offset)
        offset += sum(len(sample) for sample in samples[first:first + count])
        first += count
    avcc = box(b"avcC", bytes([1, 0x64, 0, 0x28, 0xFF, 0xE1]), struct.pack(">H", len(SPS)), SPS,
               bytes([1]), struct.pack(">H", len(PPS)), PPS)
    avc1 = box(b"avc1", bytes(6), struct.pack(">H", 1), bytes(16), struct.pack(">HH", 1920, 1080),
               bytes(50), avcc)
    stbl = box(
        b"stbl",
        full_box(b"stsd", struct.pack(">I", 1), avc1),
        full_box(b"stts", struct.pack(">III", 1, len(frames), FRAME_DURATION)),
        full_box(b"stss", struct.pack(">I", len(keyframes)), *(struct.pack(">I", k + 1) for k in keyframes)),
        full_box(b"stsc", struct.pack(">I", 2), struct.pack(">III", 1, CHUNKS[0], 1), struct.pack(">III", 2, CHUNKS[1], 1)),
        full_box(b"stsz", struct.pack(">II", 0, len(samples)), *(struct.pack(">I", len(s)) for s in samples)),
        full_box(b"stco", struct.pack(">I", len(chunk_offsets)), *(struct.pack(">I", o) for o in chunk_offsets)),
    )
    mdia = box(
        b"mdia",
        full_box(b"mdhd", struct.pack(">IIII", 0, 0, TIMESCALE, FRAME_DURATION * len(frames)), bytes(4)),
        full_box(b"hdlr", bytes(4), b"vide", bytes(12), b"\x00"),
        box(b"minf", stbl),
    )
    return ftyp + box(b"mdat", *samples) + box(b"moov", box(b"trak", mdia))


class Mp4VideoTest(unittest.TestCase):
    def setUp(self) -> None:
        self._sandbox = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self._sandbox.cleanup()

    def open(self, data: bytes) -> Mp4Video:
        path = os.path.join(self._sandbox.name, "AIR0001.mp4")
        with open(path, "wb") as file:
            file.write(data)
        video = Mp4Video(path)
        self.addCleanup(video.close)
        return video

    def test_reports_frame_count_rate_and_size_when_opened(self) -> None:
        video = self.open(mp4(FRAMES, KEYFRAMES))

        self.assertEqual((video.frame_count, video.frame_rate, video.size), (len(FRAMES), 30.0, (1920, 1080)))

    def test_returns_each_unit_after_a_start_code_when_reading_a_frame(self) -> None:
        video = self.open(mp4(FRAMES, KEYFRAMES))

        frames = [video.read_frame(index) for index in (1, 2, 4)]

        self.assertEqual(frames, [START + b"\x41p1", START + b"\x41p2a" + START + b"\x41p2b", START + b"\x41p4"])

    def test_leads_with_the_parameter_sets_when_reading_a_keyframe_without_them(self) -> None:
        video = self.open(mp4(FRAMES, KEYFRAMES))

        frame = video.read_frame(3)

        self.assertEqual(frame, START + SPS + START + PPS + START + b"\x65key3")

    def test_adds_no_parameter_sets_when_reading_a_keyframe_that_has_them(self) -> None:
        frames = [[SPS, PPS, b"\x65key0"]] + FRAMES[1:]
        video = self.open(mp4(frames, KEYFRAMES))

        frame = video.read_frame(0)

        self.assertEqual(frame, START + SPS + START + PPS + START + b"\x65key0")

    def test_finds_the_keyframe_decoding_starts_from_for_each_frame(self) -> None:
        video = self.open(mp4(FRAMES, KEYFRAMES))

        starts = [video.keyframe_before(index) for index in range(len(FRAMES))]

        self.assertEqual(starts, [0, 0, 0, 3, 3])

    def test_raises_mp4_error_when_the_file_is_not_an_mp4(self) -> None:
        with self.assertRaises(Mp4Error):
            self.open(b"not an mp4 file")

    def test_raises_mp4_error_when_the_header_has_no_frame_rate_or_size(self) -> None:
        # Where each field lies from the start of its box's type: mdhd's after version, flags and two times.
        for field, box_type, offset in (("time scale", b"mdhd", 16), ("width and height", b"avc1", 28)):
            with self.subTest(field=field):
                data = bytearray(mp4(FRAMES, KEYFRAMES))
                at = data.rfind(box_type) + offset  # the last match: the ftyp box names avc1 too
                data[at:at + 4] = bytes(4)

                with self.assertRaises(Mp4Error):
                    self.open(bytes(data))


if __name__ == "__main__":
    unittest.main()
