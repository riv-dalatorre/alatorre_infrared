"""Reads the H.264 frames out of the MP4 files the camera records, for playback."""
from __future__ import annotations

import bisect
import struct
from typing import BinaryIO, Dict, Iterator, List, Tuple

_START_CODE = b"\x00\x00\x00\x01"
_SPS_TYPE = 7  # NAL unit type of a sequence parameter set
_VISUAL_SAMPLE_ENTRY_SIZE = 78  # bytes of an avc1 entry's fields before its child boxes


class Mp4Error(ValueError):
    """The file is not an MP4 with an H.264 video track this reader understands."""


class Mp4Video:
    """The video track of an MP4 file, read frame by frame as an H.264 byte stream (Annex B).

    Frames are numbered from 0 in decoding order, which is display order for the camera's
    recordings: its encoder makes no B-frames.
    """

    def __init__(self, path: str) -> None:
        self._file: BinaryIO = open(path, "rb")
        try:
            track = _video_track(_read_moov(self._file))
            self.size, self._length_size, parameter_sets = _parse_avcc(_child(track["stbl"], b"stsd"))
            self._parameter_sets = b"".join(_START_CODE + parameter_set for parameter_set in parameter_sets)
            self._offsets, self._sizes = _sample_locations(track["stbl"])
            self._keyframes = _keyframes(track["stbl"], len(self._sizes))
            self.frame_rate = _frame_rate(track["mdhd"], _child(track["stbl"], b"stts"))
        except (struct.error, KeyError, IndexError, ZeroDivisionError) as error:
            self._file.close()
            raise Mp4Error("%s: %r" % (path, error)) from error
        except BaseException:
            self._file.close()
            raise

    @property
    def frame_count(self) -> int:
        return len(self._sizes)

    @property
    def largest_frame(self) -> int:
        """Bytes in the longest frame that read_frame returns."""
        return max(self._sizes, default=0) + len(self._parameter_sets)

    def keyframe_before(self, index: int) -> int:
        """Returns the last keyframe at or before frame index: where decoding must start to show it."""
        return self._keyframes[max(0, bisect.bisect_right(self._keyframes, index) - 1)]

    def read_frame(self, index: int) -> bytes:
        """Returns frame index as an H.264 byte stream, led by the parameter sets if it is a keyframe."""
        self._file.seek(self._offsets[index])
        sample = self._file.read(self._sizes[index])
        units = []
        position = 0
        while position + self._length_size <= len(sample):
            length = int.from_bytes(sample[position:position + self._length_size], "big")
            position += self._length_size
            units.append(_START_CODE + sample[position:position + length])
            position += length
        # The camera repeats the parameter sets in each keyframe; files that keep them only in the header need them added.
        has_sps = any(unit[len(_START_CODE)] & 0x1F == _SPS_TYPE for unit in units if len(unit) > len(_START_CODE))
        prefix = self._parameter_sets if self.keyframe_before(index) == index and not has_sps else b""
        return prefix + b"".join(units)

    def close(self) -> None:
        self._file.close()


def _read_moov(file: BinaryIO) -> bytes:
    """Returns the payload of the top-level moov box, skipping over the others (mdat holds the frames)."""
    position = 0
    while True:
        file.seek(position)
        header = file.read(16)
        if len(header) < 8:
            raise Mp4Error("no moov box")
        size, kind = struct.unpack(">I4s", header[:8])
        header_size = 8
        if size == 1:
            size = struct.unpack(">Q", header[8:16])[0]
            header_size = 16
        elif size == 0:
            file.seek(0, 2)
            size = file.tell() - position
        if size < header_size:
            raise Mp4Error("bad box size at %d" % position)
        if kind == b"moov":
            file.seek(position + header_size)
            return file.read(size - header_size)
        position += size


def _boxes(data: bytes) -> Iterator[Tuple[bytes, bytes]]:
    """Yields the (type, payload) of each box laid end to end in data."""
    position = 0
    while position + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[position:position + 8])
        header_size = 8
        if size == 1:
            size = struct.unpack(">Q", data[position + 8:position + 16])[0]
            header_size = 16
        elif size == 0:
            size = len(data) - position
        if size < header_size:
            raise Mp4Error("bad box size")
        yield kind, data[position + header_size:position + size]
        position += size


def _child(data: bytes, kind: bytes) -> bytes:
    for child_kind, payload in _boxes(data):
        if child_kind == kind:
            return payload
    raise KeyError(kind.decode())


def _video_track(moov: bytes) -> Dict[str, bytes]:
    """Returns the mdhd and stbl payloads of the first video track."""
    for kind, trak in _boxes(moov):
        if kind != b"trak":
            continue
        mdia = _child(trak, b"mdia")
        if _child(mdia, b"hdlr")[8:12] == b"vide":
            return {"mdhd": _child(mdia, b"mdhd"), "stbl": _child(_child(mdia, b"minf"), b"stbl")}
    raise Mp4Error("no video track")


def _parse_avcc(stsd: bytes) -> Tuple[Tuple[int, int], int, List[bytes]]:
    """Returns the frame size, the byte length of each NAL unit's length prefix and the SPS and PPS."""
    entries = list(_boxes(stsd[8:]))  # after version, flags and entry count
    kind, entry = entries[0]
    if kind != b"avc1":
        raise Mp4Error("video is %r, not H.264" % kind)
    width, height = struct.unpack(">HH", entry[24:28])
    if not width or not height:
        raise Mp4Error("frame size %dx%d" % (width, height))
    avcc = _child(entry[_VISUAL_SAMPLE_ENTRY_SIZE:], b"avcC")
    length_size = (avcc[4] & 0x03) + 1
    parameter_sets = []
    position = 5
    for count_mask in (0x1F, 0xFF):  # the SPS count, then the PPS count
        count = avcc[position] & count_mask
        position += 1
        for _ in range(count):
            length = struct.unpack(">H", avcc[position:position + 2])[0]
            parameter_sets.append(avcc[position + 2:position + 2 + length])
            position += 2 + length
    return (width, height), length_size, parameter_sets


def _sample_locations(stbl: bytes) -> Tuple[List[int], List[int]]:
    """Returns each frame's file offset and size."""
    stsz = _child(stbl, b"stsz")
    fixed_size, count = struct.unpack(">II", stsz[4:12])
    sizes = [fixed_size] * count if fixed_size else list(struct.unpack(">%dI" % count, stsz[12:12 + 4 * count]))
    try:
        stco = _child(stbl, b"stco")
        chunk_count = struct.unpack(">I", stco[4:8])[0]
        chunk_offsets = struct.unpack(">%dI" % chunk_count, stco[8:8 + 4 * chunk_count])
    except KeyError:
        co64 = _child(stbl, b"co64")
        chunk_count = struct.unpack(">I", co64[4:8])[0]
        chunk_offsets = struct.unpack(">%dQ" % chunk_count, co64[8:8 + 8 * chunk_count])
    stsc = _child(stbl, b"stsc")
    run_count = struct.unpack(">I", stsc[4:8])[0]
    runs = [struct.unpack(">III", stsc[8 + 12 * k:20 + 12 * k])[:2] for k in range(run_count)]
    offsets = []
    for run, (first_chunk, samples_per_chunk) in enumerate(runs):
        last_chunk = runs[run + 1][0] - 1 if run + 1 < len(runs) else chunk_count
        for chunk in range(first_chunk, last_chunk + 1):
            offset = chunk_offsets[chunk - 1]
            for _ in range(samples_per_chunk):
                if len(offsets) == count:
                    break
                offsets.append(offset)
                offset += sizes[len(offsets) - 1]
    if len(offsets) != count:
        raise Mp4Error("chunk table covers %d of %d frames" % (len(offsets), count))
    return offsets, sizes


def _keyframes(stbl: bytes, frame_count: int) -> List[int]:
    """Returns the indices of the frames decoding can start from, in order."""
    try:
        stss = _child(stbl, b"stss")
    except KeyError:
        return list(range(frame_count))  # no sync sample table: every frame is one
    count = struct.unpack(">I", stss[4:8])[0]
    keyframes = [number - 1 for number in struct.unpack(">%dI" % count, stss[8:8 + 4 * count])]
    if not keyframes:
        raise Mp4Error("no keyframes")
    return keyframes


def _frame_rate(mdhd: bytes, stts: bytes) -> float:
    timescale_at = 20 if mdhd[0] == 1 else 12  # version 1 has 64-bit creation and modification times
    timescale = struct.unpack(">I", mdhd[timescale_at:timescale_at + 4])[0]
    delta = struct.unpack(">I", stts[12:16])[0]  # the first run's duration per frame
    if not timescale:
        raise Mp4Error("time scale 0")
    return timescale / delta
