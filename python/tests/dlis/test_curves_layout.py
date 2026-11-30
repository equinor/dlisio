"""
Tests for reading frame data (Frame.curves) from frames with many channels of
mixed representation codes, array channels, many frames per record and
corrupted records.

Files are generated on the fly, and the expected curves are taken from the
values the generator encoded, which makes them independent of dlisio's
parsing code.
"""
import logging
import struct
from datetime import datetime

import numpy as np
import pytest
from hypothesis import given, settings, HealthCheck, strategies as st

from dlisio import dlis, common

from .test_indexing import LR, fileheader, ident, uvari, obname, write


# --- value encoders --------------------------------------------------------
#
# Every representation code maps to (strategy for the python value, encoder
# from python value to bytes). Values are chosen so that they round-trip
# exactly.

def fixed_patterns(patterns):
    """ Codes that are tedious to encode (non-IEEE floats) use known byte
    patterns, taken from the dlisio C++ tests.
    """
    return (st.sampled_from(sorted(patterns)), lambda v: patterns[v])


exact_floats = st.sampled_from([0.0, -0.0, 1.0, -1.5, 5.5, 117.0, -13.25,
                                0.125, 32444.0, 2.0 ** 20, -2.0 ** -10])

def fsingle(v): return struct.pack('>f', v)
def fdouble(v): return struct.pack('>d', v)

def dtime(v):
    return struct.pack('>BBBBBBH', v.year - 1900, v.month, v.day, v.hour,
                       v.minute, v.second, v.microsecond // 1000)

def objref(v):
    ty, (origin, copy, name) = v
    return ident(ty) + obname(origin, copy, name)

def attref(v):
    ty, (origin, copy, name), label = v
    return ident(ty) + obname(origin, copy, name) + ident(label)

def ascii(v):
    b = v.encode('ascii')
    return uvari(len(b)) + b

idents = st.text(alphabet='ABCXYZ019_-. ', max_size=12)
obnames = st.tuples(st.integers(0, 2 ** 30 - 1), st.integers(0, 255), idents)
datetimes = st.builds(datetime,
                      st.integers(1900, 2155), st.integers(1, 12),
                      st.integers(1, 28), st.integers(0, 23),
                      st.integers(0, 59), st.integers(0, 59),
                      st.integers(0, 999).map(lambda ms: ms * 1000))

REPRCODES = {
    1:  fixed_patterns({153.0: b'\x4C\x88', -1.0: b'\x80\x00'}),  # FSHORT
    2:  (exact_floats, fsingle),                                   # FSINGL
    3:  (st.tuples(exact_floats, exact_floats),                    # FSING1
         lambda v: fsingle(v[0]) + fsingle(v[1])),
    4:  (st.tuples(exact_floats, exact_floats, exact_floats),      # FSING2
         lambda v: b''.join(fsingle(x) for x in v)),
    5:  fixed_patterns({-12.0: b'\xC1\xC0\x00\x00',                # ISINGL
                        65536.5: b'\x45\x10\x00\x08'}),
    6:  fixed_patterns({-21.25: b'\xAA\xC2\x00\x00',               # VSINGL
                        0.125: b'\x00\x3F\x00\x00'}),
    7:  (exact_floats, fdouble),                                   # FDOUBL
    8:  (st.tuples(exact_floats, exact_floats),                    # FDOUB1
         lambda v: fdouble(v[0]) + fdouble(v[1])),
    9:  (st.tuples(exact_floats, exact_floats, exact_floats),      # FDOUB2
         lambda v: b''.join(fdouble(x) for x in v)),
    10: (st.builds(complex, exact_floats, exact_floats),           # CSINGL
         lambda v: fsingle(v.real) + fsingle(v.imag)),
    11: (st.builds(complex, exact_floats, exact_floats),           # CDOUBL
         lambda v: fdouble(v.real) + fdouble(v.imag)),
    12: (st.integers(-128, 127), lambda v: struct.pack('>b', v)),  # SSHORT
    13: (st.integers(-2 ** 15, 2 ** 15 - 1),                       # SNORM
         lambda v: struct.pack('>h', v)),
    14: (st.integers(-2 ** 31, 2 ** 31 - 1),                       # SLONG
         lambda v: struct.pack('>i', v)),
    15: (st.integers(0, 255), lambda v: struct.pack('>B', v)),     # USHORT
    16: (st.integers(0, 2 ** 16 - 1),                              # UNORM
         lambda v: struct.pack('>H', v)),
    17: (st.integers(0, 2 ** 32 - 1),                              # ULONG
         lambda v: struct.pack('>I', v)),
    18: (st.integers(0, 2 ** 30 - 1), uvari),                      # UVARI
    19: (idents, ident),                                           # IDENT
    20: (idents, ascii),                                           # ASCII
    21: (datetimes, dtime),                                        # DTIME
    22: (st.integers(0, 2 ** 30 - 1), uvari),                      # ORIGIN
    23: (obnames, lambda v: obname(*v)),                           # OBNAME
    24: (st.tuples(idents, obnames), objref),                      # OBJREF
    25: (st.tuples(idents, obnames, idents), attref),              # ATTREF
    26: (st.booleans(), lambda v: struct.pack('>B', v)),           # STATUS
    27: (idents, ident),                                           # UNITS
}

NUMERIC = [1, 2, 5, 6, 7, 10, 11, 12, 13, 14, 15, 16, 17, 26]


# --- metadata --------------------------------------------------------------

def channels_eflr(channels):
    """ channels: list of (name, reprc, dimension) """
    b = b'\xF0' + ident('CHANNEL')
    b += b'\x30' + ident('REPRESENTATION-CODE')
    b += b'\x30' + ident('DIMENSION')
    for name, reprc, dims in channels:
        b += b'\x70' + obname(10, 0, name)
        # attribute with count, reprc (USHORT) and value
        b += b'\x2D' + uvari(1) + bytes([15]) + bytes([reprc])
        # attribute with count, reprc (UVARI) and values
        b += b'\x2D' + uvari(len(dims)) + bytes([18])
        b += b''.join(uvari(d) for d in dims)
    return LR(True, 3, b)


def frame_eflr(frames):
    """ frames: list of (name, [channel names]) """
    b = b'\xF0' + ident('FRAME')
    b += b'\x30' + ident('CHANNELS')
    for name, channels in frames:
        b += b'\x70' + obname(10, 0, name)
        b += b'\x2D' + uvari(len(channels)) + bytes([23])
        b += b''.join(obname(10, 0, ch) for ch in channels)
    return LR(True, 4, b)


def size(dims):
    return int(np.prod(dims))


def encode_row(channels, frameno, row):
    b = uvari(frameno)
    for (_, reprc, _), values in zip(channels, row):
        encode = REPRCODES[reprc][1]
        b += b''.join(encode(v) for v in values)
    return b


def make_file(path, channels, rows, grouping, cut=None, splits=None,
              vrsize=8188, framename='FRAME'):
    """ Write a file with a single frame.

    rows:     list of rows; a row is a list of value-lists (one per channel)
    grouping: number of rows in every fdata record (cycled)
    cut:      {record index: number of bytes to remove from end of record}
    """
    records = [fileheader(0),
               channels_eflr(channels),
               frame_eflr([(framename, [c[0] for c in channels])])]

    recordrows = []
    i, g = 0, 0
    while i < len(rows):
        n = grouping[g % len(grouping)]
        g += 1
        recordrows.append(list(range(i, min(i + n, len(rows)))))
        i += n

    for r in recordrows:
        body = obname(10, 0, framename)
        body += b''.join(encode_row(channels, k + 1, rows[k]) for k in r)
        records.append(LR(False, 0, body))

    # Rows that are completely inside a record after cutting it short.
    expected = []
    for nrec, r in enumerate(recordrows):
        if cut and nrec in cut:
            body = records[3 + nrec].body
            keep = len(body) - cut[nrec]
            records[3 + nrec].body = body[:keep]
            end = len(obname(10, 0, framename))
            complete = []
            for k in r:
                end += len(encode_row(channels, k + 1, rows[k]))
                if end <= keep: complete.append(k)
            expected += complete
        else:
            expected += r

    write(path, [(records, splits, None, [vrsize])])
    return expected


class Messages(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []
    def emit(self, record):
        self.messages.append(record.getMessage())


def read_curves(path, framename='FRAME'):
    a = common.Actions
    eh = common.ErrorHandler(critical=a.LOG_ERROR, major=a.LOG_ERROR,
                             minor=a.LOG_ERROR)
    log = Messages()
    logger = logging.getLogger('dlisio')
    logger.addHandler(log)
    try:
        with dlis.load(path, error_handler=eh) as (f, *_):
            frame = f.object('FRAME', framename, 10, 0)
            curves = frame.curves()
    finally:
        logger.removeHandler(log)
    return curves, log.messages


def assert_curves(curves, channels, rows, expected_rows):
    assert len(curves) == len(expected_rows)
    assert list(curves['FRAMENO']) == [k + 1 for k in expected_rows]
    for i, k in enumerate(expected_rows):
        for (name, reprc, dims), values in zip(channels, rows[k]):
            got = curves[name][i]
            if dims == [1]:
                got = [got]
            else:
                got = list(np.asarray(got).flatten())
            assert len(got) == len(values), name
            for g, v in zip(got, values):
                assert g == v, (name, reprc, i)
                if isinstance(v, float) and v == 0:
                    # -0.0 == 0.0, so check the sign too
                    assert np.signbit(g) == np.signbit(v), (name, reprc)


# --- tests -----------------------------------------------------------------

@st.composite
def layout(draw, reprcodes=sorted(REPRCODES), max_channels=12, max_rows=8):
    nchannels = draw(st.integers(1, max_channels))
    channels = []
    for i in range(nchannels):
        reprc = draw(st.sampled_from(reprcodes))
        dims = draw(st.sampled_from([[1], [1], [2], [3], [2, 3], [7]]))
        channels.append(('CH{}'.format(i), reprc, dims))

    nrows = draw(st.integers(1, max_rows))
    rows = []
    for _ in range(nrows):
        row = []
        for _, reprc, dims in channels:
            values = st.lists(REPRCODES[reprc][0], min_size=size(dims),
                              max_size=size(dims))
            row.append(draw(values))
        rows.append(row)

    grouping = draw(st.lists(st.integers(1, 4), min_size=1, max_size=3))
    return channels, rows, grouping


SETTINGS = dict(deadline=None,
                suppress_health_check=[HealthCheck.function_scoped_fixture,
                                       HealthCheck.too_slow])


@settings(max_examples=150, **SETTINGS)
@given(data=layout())
def test_curves_mixed_reprcodes(tmpdir, data):
    channels, rows, grouping = data
    path = str(tmpdir.join('mixed.dlis'))
    expected = make_file(path, channels, rows, grouping)
    curves, messages = read_curves(path)
    assert messages == []
    assert_curves(curves, channels, rows, expected)


@settings(max_examples=100, **SETTINGS)
@given(data=layout(reprcodes=NUMERIC))
def test_curves_numeric_reprcodes(tmpdir, data):
    channels, rows, grouping = data
    path = str(tmpdir.join('numeric.dlis'))
    expected = make_file(path, channels, rows, grouping)
    curves, messages = read_curves(path)
    assert messages == []
    assert_curves(curves, channels, rows, expected)


@settings(max_examples=150, **SETTINGS)
@given(data=layout(max_rows=6), cut=st.integers(1, 200))
def test_curves_record_truncated_mid_frame(tmpdir, data, cut):
    # The last record is shorter than its frames. Frames that are complete
    # must be read, the incomplete frame must be dropped and reported.
    channels, rows, grouping = data
    path = str(tmpdir.join('truncated.dlis'))

    # Find the rows of the last record, and cut it
    groups, i, g = [], 0, 0
    while i < len(rows):
        n = grouping[g % len(grouping)]
        groups.append(n)
        i += n
        g += 1
    last = len(groups) - 1

    # The body of the last record, without the obname
    lastrows = range(sum(groups[:-1]), len(rows))
    bodysize = sum(len(encode_row(channels, k + 1, rows[k]))
                   for k in lastrows)
    cut = min(cut, bodysize)

    expected = make_file(path, channels, rows, grouping, cut={last: cut})
    curves, messages = read_curves(path)
    assert_curves(curves, channels, rows, expected)

    # Only a partial frame at the end of the record is an error. If the cut is
    # exactly at a frame boundary, the record is just shorter.
    complete = sum(len(encode_row(channels, k + 1, rows[k]))
                   for k in lastrows if k in expected)
    if bodysize - cut > complete:
        assert len(messages) == 1
        assert 'fmtstr would read past end' in messages[0]
    else:
        assert messages == []


def test_curves_many_wide_array_channels(tmpdir):
    # Similar to image logs: a depth index, many scalar channels and many
    # wide array channels, many frames per record.
    channels = [('DEPTH', 7, [1])]
    channels += [('S{}'.format(i), 2, [1]) for i in range(15)]
    channels += [('A{}'.format(i), 2, [180]) for i in range(11)]

    values = [0.0, -1.5, 5.5, 117.0, -13.25, 0.125, 32444.0]
    rows = []
    for k in range(50):
        row = []
        for j, (_, _, dims) in enumerate(channels):
            row.append([values[(k + j + n) % len(values)]
                        for n in range(size(dims))])
        rows.append(row)

    path = str(tmpdir.join('wide.dlis'))
    expected = make_file(path, channels, rows, grouping=[1, 3, 2])
    curves, messages = read_curves(path)
    assert messages == []
    assert_curves(curves, channels, rows, expected)
    assert curves['A3'].shape == (50, 180)


def test_curves_numeric_runs_between_object_channels(tmpdir):
    # Object channels (which become python objects) at the start, in the
    # middle and at the end of the frame, with numeric runs between them.
    channels = [
        ('ASC0', 20, [1]),
        ('F1',   2,  [3]),
        ('D2',   7,  [1]),
        ('OBN3', 23, [2]),
        ('L4',   14, [1]),
        ('U5',   15, [2]),
        ('DT6',  21, [1]),
        ('I7',   19, [1]),
        ('C8',   11, [1]),
        ('FS9',  3,  [1]),
    ]
    rows = []
    for k in range(10):
        rows.append([
            ['row-{}'.format(k)],
            [1.0 * k, -1.5, 0.125],
            [2.0 ** 20 + k],
            [(k, 1, 'A'), (2 ** 30 - 1, 255, 'NAME-{}'.format(k))],
            [-2 ** 31 + k],
            [k, 255 - k],
            [datetime(2000 + k, 1 + k, 1 + k, k, k, k, 1000 * k)],
            ['ID{}'.format(k)],
            [complex(k, -k)],
            [(1.0 * k, -1.0)],
        ])
    path = str(tmpdir.join('objects.dlis'))
    expected = make_file(path, channels, rows, grouping=[4, 1])
    curves, messages = read_curves(path)
    assert messages == []
    assert_curves(curves, channels, rows, expected)


@pytest.mark.parametrize('cut', range(1, 31))
def test_curves_cut_inside_numeric_run(tmpdir, cut):
    # A frame of 4 scalar + 1 array channel, 31 bytes per frame (including
    # the frame number). The second record is cut at every position within
    # its last frame.
    channels = [('A', 2, [1]), ('B', 7, [1]), ('C', 2, [3]),
                ('D', 13, [1]), ('E', 2, [1])]
    rows = [[[1.0 * k], [-1.5], [0.125, 5.5, 117.0], [k], [-13.25]]
            for k in range(6)]
    path = str(tmpdir.join('cut.dlis'))
    expected = make_file(path, channels, rows, grouping=[3], cut={1: cut})
    curves, messages = read_curves(path)
    assert_curves(curves, channels, rows, expected)
    assert len(expected) == 5
    assert len(messages) == 1
    assert 'fmtstr would read past end' in messages[0]


# One (large) value per representation code, so that truncating a record
# inside it hits every part of the encoding: length fields, obname
# components and payload.
LARGE_VALUES = {
    1:  -1.0,
    2:  -13.25,
    3:  (5.5, -1.5),
    4:  (117.0, -13.25, 0.125),
    5:  65536.5,
    6:  -21.25,
    7:  2.0 ** 20,
    8:  (5.5, -1.5),
    9:  (117.0, -13.25, 0.125),
    10: complex(-1.5, 5.5),
    11: complex(117.0, -13.25),
    12: -100,
    13: -30000,
    14: -2 ** 31,
    15: 200,
    16: 60000,
    17: 2 ** 32 - 1,
    18: 2 ** 30 - 1,
    19: 'I' * 200,
    20: 'A' * 300,
    21: datetime(2020, 12, 31, 23, 59, 58, 999000),
    22: 2 ** 30 - 1,
    23: (2 ** 30 - 1, 7, 'N' * 100),
    24: ('T' * 50, (2 ** 30 - 1, 7, 'N' * 100)),
    25: ('T' * 50, (2 ** 30 - 1, 7, 'N' * 100), 'L' * 50),
    26: True,
    27: 'U' * 200,
}


def every_cut(reprc):
    """ Every position the last value of a record can be cut at """
    value = LARGE_VALUES[reprc]
    return [(reprc, cut)
            for cut in range(1, len(REPRCODES[reprc][1](value)) + 1)]


@pytest.mark.parametrize('reprc, cut',
                         [x for rc in sorted(REPRCODES) for x in every_cut(rc)])
def test_curves_record_truncated_inside_value(tmpdir, reprc, cut):
    # The record ends in the middle of the last value of the last frame. The
    # frame must be dropped and reported, and nothing must be read past the
    # end of the record.
    value = LARGE_VALUES[reprc]
    channels = [('A', reprc, [1])]
    rows = [[[value]] for _ in range(3)]
    path = str(tmpdir.join('cut.dlis'))
    expected = make_file(path, channels, rows, grouping=[3], cut={0: cut})
    curves, messages = read_curves(path)
    assert expected == [0, 1]
    assert_curves(curves, channels, rows, expected)
    assert len(messages) == 1
    assert 'fmtstr would read past end' in messages[0]


@pytest.mark.parametrize('reprc', [19, 20, 23, 24, 25, 27])
def test_curves_length_field_points_past_record(tmpdir, reprc):
    # A corrupted length field claims far more bytes than the record has.
    # Reading must stop at the end of the record, and report the frame.
    channels = [('A', 7, [1]), ('B', reprc, [1])]
    value = LARGE_VALUES[reprc]
    rows = [[[1.5], [value]] for _ in range(2)]
    path = str(tmpdir.join('length.dlis'))
    make_file(path, channels, rows, grouping=[2])

    # Make the length field of the first character string in the last
    # frame claim a huge size: replace the last occurrence of a length-prefixed
    # string with a maximal length.
    data = bytearray(open(path, 'rb').read())
    if reprc == 20:
        # ASCII: 2-byte uvari length 300 -> 4-byte uvari length 2^30 - 1 can't
        # be done in place, so instead claim the maximal 2-byte length
        marker = uvari(300) + b'A'
        pos = data.rindex(marker)
        data[pos:pos + 2] = uvari(0x3FFF)
    else:
        letter = {19: b'I', 23: b'N', 24: b'T', 25: b'T', 27: b'U'}[reprc]
        pos = data.rindex(letter * 50) - 1
        while data[pos] == letter[0]:
            pos -= 1
        data[pos] = 255
    open(path, 'wb').write(bytes(data))

    curves, messages = read_curves(path)
    assert len(curves) == 1
    assert_curves(curves, channels, rows, [0])
    assert len(messages) == 1
    assert 'fmtstr would read past end' in messages[0]


def test_curves_segmented_records(tmpdir):
    channels = [('A', 2, [5]), ('B', 20, [1]), ('C', 7, [2])]
    rows = [[[1.0 * k] * 5, ['x' * k], [-1.5, 1.0 * k]] for k in range(30)]
    path = str(tmpdir.join('segmented.dlis'))
    splits = {i: [7, 13, 1] for i in range(3, 20)}
    expected = make_file(path, channels, rows, grouping=[2, 5],
                         splits=splits, vrsize=100)
    curves, messages = read_curves(path)
    assert messages == []
    assert_curves(curves, channels, rows, expected)
