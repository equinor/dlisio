"""
Tests for the indexing done by dlis.load: partitioning into logical files,
locating logical records, and building the fdata index.

Files are generated on the fly by a small, independent DLIS writer, and the
expected index is computed from the generator's own bookkeeping. That makes
the expected values independent of dlisio's parsing code.
"""
import os
import struct

import pytest
from hypothesis import given, settings, HealthCheck, strategies as st

import dlisio
from dlisio import dlis, common

SUL = open('data/chap3/sul.dlis.part', 'rb').read()

# Logical Record Segment attributes
EXFMTLR = 0x80
PREDSEG = 0x40
SUCCSEG = 0x20
ENCRYPT = 0x10
CHCKSUM = 0x04
TRAILEN = 0x02
PADDING = 0x01


def ident(s):
    s = s.encode('ascii')
    return bytes([len(s)]) + s


def uvari(v):
    if v < 0x80:        return struct.pack('>B', v)
    if v < 0x4000:      return struct.pack('>H', v | 0x8000)
    return struct.pack('>I', v | 0xC0000000)


def obname(origin, copy, name):
    return uvari(origin) + bytes([copy]) + ident(name)


def eflr_body(settype, objname):
    """ A minimal, valid set: one attribute in the template, one object with
    the attribute absent.
    """
    return (b'\xF0' + ident(settype)
          + b'\x30' + ident('ATTR')
          + b'\x70' + obname(1, 0, objname)
          + b'\x00')


class LR:
    def __init__(self, explicit, type, body, encrypted=False):
        self.explicit = explicit
        self.type = type
        self.body = body
        self.encrypted = encrypted


def fileheader(n):
    return LR(True, 0, eflr_body('FILE-HEADER', 'FH{}'.format(n)))


def fdata(origin, copy, name, payload=b'', type=0, encrypted=False):
    return LR(False, type, obname(origin, copy, name) + payload, encrypted)


def segment(lr, chunk, first, last, trailers):
    """ Encode one logical record segment. trailers is a (padbytes, checksum,
    trailing length) triple of bools. Padbytes are always added when needed
    to make the segment even and at least 16 bytes long.
    """
    attrs = 0
    if lr.explicit:  attrs |= EXFMTLR
    if lr.encrypted: attrs |= ENCRYPT
    if not first:    attrs |= PREDSEG
    if not last:     attrs |= SUCCSEG

    padding, checksum, trailing = trailers
    tail = 2 * checksum + 2 * trailing
    npad = 0
    if lr.encrypted:
        # Encrypted segments can't have (unencrypted) padbytes, but RP66
        # still requires an even length of at least 16. The content is
        # opaque anyway, so pad the content itself.
        chunk += bytes(max(0, 16 - (4 + len(chunk) + tail)))
        if len(chunk) % 2: chunk += b'\x00'
    else:
        npad = max(0, 16 - (4 + len(chunk) + tail))
        if (len(chunk) + npad) % 2: npad += 1
        if padding and npad == 0: npad = 2

    if npad:     attrs |= PADDING
    if checksum: attrs |= CHCKSUM
    if trailing: attrs |= TRAILEN

    length = 4 + len(chunk) + npad + tail
    seg = struct.pack('>HBB', length, attrs, lr.type) + chunk
    if npad:     seg += bytes([1] * (npad - 1) + [npad])
    if checksum: seg += b'\xAB\xCD'
    if trailing: seg += struct.pack('>H', length)
    return seg


def encode_lf(records, splits=None, trailers=None):
    """ Encode a logical file as a stream of logical record segments.

    splits[i] is a list of chunk sizes for the i'th record; the body is cut
    into segments of these sizes (the remainder goes in the last segment).

    Returns the bytes and the logical offset of every record.
    """
    out = bytearray()
    tells = []
    for i, lr in enumerate(records):
        tells.append(len(out))
        cuts = (splits or {}).get(i, [])
        body = lr.body
        chunks = []
        for n in cuts:
            if len(body) <= n: break
            chunks.append(body[:n])
            body = body[n:]
        chunks.append(body)

        tr = (trailers or {}).get(i, (False, False, False))
        for j, chunk in enumerate(chunks):
            first = j == 0
            last = j == len(chunks) - 1
            out += segment(lr, chunk, first, last, tr)
    return bytes(out), tells


def envelope(lfdata, vrsizes):
    """ Wrap a logical file in visible records. vrsizes are the VR payload
    sizes to use, cycled. VR boundaries can land anywhere, also inside
    segment headers and obnames.
    """
    out = bytearray()
    pos, i = 0, 0
    while pos < len(lfdata):
        n = vrsizes[i % len(vrsizes)]
        i += 1
        payload = lfdata[pos:pos + n]
        pos += n
        out += struct.pack('>HBB', len(payload) + 4, 0xFF, 0x01) + payload
    return bytes(out)


def expected_index(records, tells):
    index = {}
    for lr, tell in zip(records, tells):
        if lr.explicit or lr.encrypted or lr.type not in (0, 1):
            continue
        b = lr.body
        if b[0] < 0x80:   origin, k = b[0], 1
        elif b[0] < 0xC0: origin, k = struct.unpack('>H', b[:2])[0] & 0x3FFF, 2
        else:             origin, k = struct.unpack('>I', b[:4])[0] & 0x3FFFFFFF, 4
        copy = b[k]
        n = b[k + 1]
        name = b[k + 2:k + 2 + n].decode('ascii')
        settype = 'FRAME' if lr.type == 0 else 'NO-FORMAT'
        key = 'T.{}-I.{}-O.{}-C.{}'.format(settype, name, origin, copy)
        index.setdefault(key, []).append(tell)
    return index


def merge_lfs(lfs):
    """ A FILE-HEADER only starts a new logical file when the current one
    already contains an explicit record. Merge logical files without explicit
    records into the following one, so that the layout matches what a reader
    sees.
    """
    merged = []
    pending = None
    for records, splits, trailers, vrsizes in lfs:
        splits, trailers = dict(splits or {}), dict(trailers or {})
        if pending:
            precs, psplits, ptrailers, pvrsizes = pending
            n = len(precs)
            splits = {**psplits, **{i + n: v for i, v in splits.items()}}
            trailers = {**ptrailers, **{i + n: v for i, v in trailers.items()}}
            records = precs + records
            vrsizes = pvrsizes
        pending = None
        lf = (records, splits, trailers, vrsizes)
        if any(lr.explicit for lr in records):
            merged.append(lf)
        else:
            pending = lf
    if pending and pending[0]:
        merged.append(pending)
    return merged


def write(path, lfs):
    """ lfs: list of (records, splits, trailers, vrsizes)

    Returns the expected fdata index of every logical file.
    """
    expected = []
    b = bytearray(SUL)
    for records, splits, trailers, vrsizes in merge_lfs(lfs):
        lfdata, tells = encode_lf(records, splits, trailers)
        b += envelope(lfdata, vrsizes)
        expected.append(expected_index(records, tells))
    with open(path, 'wb') as f:
        f.write(b)
    return expected


def strict():
    a = common.Actions.RAISE
    return common.ErrorHandler(critical=a, major=a, minor=a)


def lenient():
    a = common.Actions.SWALLOW
    return common.ErrorHandler(critical=a, major=a, minor=a)


def indices(path, errorhandler):
    with dlis.load(path, error_handler=errorhandler) as files:
        return [{k: list(v) for k, v in f.fdata_index.items()} for f in files]


def test_index_single_segment_records(tmpdir):
    path = str(tmpdir.join('single.dlis'))
    records = [
        fileheader(0),
        fdata(1, 0, 'A', b'\x01\x02\x03'),
        fdata(1, 0, 'B', b'\x01'),
        fdata(1, 0, 'A', b'\x01\x02'),
        fdata(1, 0, 'NOFMT', b'abc', type=1),
        fdata(1, 0, 'A', b''),
    ]
    expected = write(path, [(records, None, None, [8188])])
    assert indices(path, strict()) == expected
    # file header is 32 bytes, every fdata segment is padded to 16 bytes
    assert expected[0]['T.FRAME-I.A-O.1-C.0'] == [32, 64, 96]
    assert len(expected[0]['T.NO-FORMAT-I.NOFMT-O.1-C.0']) == 1


def test_index_preserves_order_when_obname_spans_segments(tmpdir):
    # Records of the same frame alternate between having the obname in the
    # first segment, and having it split over several segments. The offsets
    # must be in file order regardless of how the obname was found.
    path = str(tmpdir.join('mixed.dlis'))
    records = [fileheader(0)]
    splits = {}
    for i in range(20):
        records.append(fdata(2, 1, 'FRAME', bytes(range(i % 7 + 1))))
        if i % 2:
            splits[len(records) - 1] = [1, 2, 1]
    expected = write(path, [(records, splits, None, [8188])])
    assert indices(path, strict()) == expected
    assert len(expected[0]['T.FRAME-I.FRAME-O.2-C.1']) == 20


def test_index_obname_split_by_visible_record(tmpdir):
    path = str(tmpdir.join('vr-split.dlis'))
    records = [fdata(300, 7, 'A-LONG-FRAME-NAME', b'\x00' * 40)
               for _ in range(10)]
    # VRs small enough that boundaries hit headers, obnames and payload
    expected = write(path, [(records, None, None, [6, 10, 26])])
    assert indices(path, strict()) == expected


def test_index_skips_encrypted_and_other_types(tmpdir):
    path = str(tmpdir.join('skip.dlis'))
    records = [
        fdata(1, 0, 'A', b'\x00\x00'),
        fdata(1, 0, 'A', b'\x00\x00', encrypted=True),
        fdata(1, 0, 'A', b'\x00\x00', type=2),
        fdata(1, 0, 'A', b'\x00\x00', type=127),
        fdata(1, 0, 'A', b'\x00\x00'),
    ]
    expected = write(path, [(records, None, None, [8188])])
    assert indices(path, strict()) == expected
    assert len(expected[0]['T.FRAME-I.A-O.1-C.0']) == 2


def test_index_with_trailers(tmpdir):
    path = str(tmpdir.join('trailers.dlis'))
    records = [fdata(1, 0, 'A', b'\x00' * n) for n in range(8)]
    trailers = {i: (i % 2 == 0, i % 3 == 0, i % 4 < 2) for i in range(8)}
    splits = {i: [3] for i in range(0, 8, 3)}
    expected = write(path, [(records, splits, trailers, [8188])])
    assert indices(path, strict()) == expected


def test_index_many_logical_files(tmpdir):
    path = str(tmpdir.join('many-lfs.dlis'))
    lfs = []
    for n in range(4):
        records = [fileheader(n)]
        records += [fdata(n, 0, 'F{}'.format(i % 2), b'\x00' * i)
                    for i in range(n * 3)]
        lfs.append((records, {2: [3]}, None, [50 + n * 10]))
    expected = write(path, lfs)
    got = indices(path, strict())
    assert len(got) == 4
    assert got == expected
    assert got[0] == {}


@pytest.mark.parametrize('vrsizes', [[2], [4], [2, 4, 6], [6, 2], [10]])
def test_index_logical_files_in_tiny_visible_records(tmpdir, vrsizes):
    # Visible records so small that the header of the first segment of a
    # logical file is split over several visible records. The next logical
    # file must still be found exactly where it starts.
    path = str(tmpdir.join('tiny-vr.dlis'))
    lfs = []
    for n in range(3):
        records = [fileheader(n), fdata(1, 0, 'F{}'.format(n), b'\x00' * n)]
        lfs.append((records, None, None, vrsizes))
    expected = write(path, lfs)
    assert indices(path, strict()) == expected


def test_index_large_number_of_records(tmpdir):
    path = str(tmpdir.join('large.dlis'))
    records = [fileheader(0)]
    records += [fdata(1, 0, 'F{}'.format(i % 3), b'\x00' * (i % 50))
                for i in range(20000)]
    splits = {i: [2] for i in range(1, len(records), 97)}
    expected = write(path, [(records, splits, None, [8188])])
    assert indices(path, strict()) == expected


@st.composite
def logical_file(draw, first):
    nrecords = draw(st.integers(min_value=0, max_value=12))
    records = []
    if not first or draw(st.booleans()):
        records.append(fileheader(draw(st.integers(0, 1000))))

    for _ in range(nrecords):
        if draw(st.integers(0, 9)) == 0:
            name = 'OBJ{}'.format(draw(st.integers(0, 1000)))
            records.append(LR(True, 3, eflr_body('CHANNEL', name)))
            continue

        origin = draw(st.sampled_from([0, 1, 127, 128, 16383, 16384,
                                       0x3FFFFFFF]))
        copy = draw(st.integers(0, 255))
        name = draw(st.text(alphabet='ABC123-_', max_size=40))
        payload = draw(st.binary(max_size=60))
        type = draw(st.sampled_from([0, 0, 0, 1, 2, 200]))
        encrypted = draw(st.integers(0, 9)) == 0
        records.append(fdata(origin, copy, name, payload, type, encrypted))

    splits, trailers = {}, {}
    for i, lr in enumerate(records):
        if draw(st.booleans()):
            splits[i] = draw(st.lists(st.integers(1, 20), max_size=4))
        if not lr.encrypted:
            trailers[i] = draw(st.tuples(st.booleans(), st.booleans(),
                                         st.booleans()))

    vrsizes = draw(st.lists(st.integers(1, 200).map(lambda x: 2 * x),
                            min_size=1, max_size=4))
    return records, splits, trailers, vrsizes


@st.composite
def physical_file(draw):
    n = draw(st.integers(min_value=1, max_value=3))
    return [draw(logical_file(first=(i == 0))) for i in range(n)]


@settings(max_examples=150, deadline=None,
          suppress_health_check=[HealthCheck.function_scoped_fixture,
                                 HealthCheck.too_slow])
@given(lfs=physical_file())
def test_index_matches_generated_layout(tmpdir, lfs):
    path = str(tmpdir.join('generated.dlis'))
    expected = write(path, lfs)
    assert indices(path, strict()) == expected


def is_prefix(short, full):
    return all(full.get(k, [])[:len(v)] == v for k, v in short.items())


@settings(max_examples=60, deadline=None,
          suppress_health_check=[HealthCheck.function_scoped_fixture,
                                 HealthCheck.too_slow])
@given(lfs=physical_file(), cut=st.floats(min_value=0, max_value=1))
def test_index_of_truncated_file_is_prefix(tmpdir, lfs, cut):
    path = str(tmpdir.join('truncated.dlis'))
    full = write(path, lfs)
    size = os.path.getsize(path)
    at = len(SUL) + int(cut * (size - len(SUL)))
    with open(path, 'r+b') as f:
        f.truncate(at)

    try:
        got = indices(path, lenient())
    except RuntimeError:
        # Some truncations (e.g. in a VR header) are fatal regardless of
        # error handler. That is fine, as long as it is a clean error.
        return

    assert len(got) <= len(full)
    for short, complete in zip(got, full):
        assert is_prefix(short, complete)
