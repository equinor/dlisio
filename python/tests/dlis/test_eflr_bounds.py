"""
Tests that parsing of explicitly formatted logical records (object sets)
never reads past the end of the record, no matter where the record is
truncated or which length/count field is corrupted.

Sets are generated on the fly, and the expected objects are taken from the
values the generator encoded.
"""
import logging
import os
import shutil

import pytest

from dlisio import dlis, common

from .test_indexing import LR, fileheader, ident, uvari, obname, write
from .test_curves_layout import REPRCODES, LARGE_VALUES

# A template attribute with a default value: label, count, reprc and value
DEFAULT_LABEL = 'DEFAULTED'
DEFAULT_VALUE = ['template-default', 'value']


def encode_set(objects, settype='PARAMETER'):
    """ Encode an object set.

    objects: list of (name, [(label, reprc, [values])])
             All objects must have the same labels, in the same order.

    Returns the set bytes, the offsets where every component starts, and the
    offset where every object ends.
    """
    labels = [label for label, _, _ in objects[0][1]]
    b = bytearray(b'\xF8' + ident(settype) + ident('SETNAME'))
    boundaries = []

    for label in labels:
        boundaries.append(len(b))
        b += b'\x30' + ident(label)

    # Template attribute with a default value, which no object overrides
    boundaries.append(len(b))
    b += b'\x3D' + ident(DEFAULT_LABEL) + uvari(len(DEFAULT_VALUE))
    b += bytes([19]) + b''.join(ident(v) for v in DEFAULT_VALUE)

    ends = []
    for name, attrs in objects:
        boundaries.append(len(b))
        b += b'\x70' + obname(1, 0, name)
        for _, reprc, values in attrs:
            boundaries.append(len(b))
            encode = REPRCODES[reprc][1]
            b += b'\x2D' + uvari(len(values)) + bytes([reprc])
            b += b''.join(encode(v) for v in values)
        ends.append(len(b))
    boundaries.append(len(b))
    return bytes(b), boundaries, ends


def objects_all_reprcodes():
    objects = []
    for n in range(3):
        attrs = []
        for rc in sorted(REPRCODES):
            count = 1 + (n + rc) % 3
            attrs.append(('A%02d' % rc, rc, [LARGE_VALUES[rc]] * count))
        objects.append(('OBJECT-%d' % n, attrs))
    return objects


def objects_small():
    """ Like objects_all_reprcodes, but with short values, which keeps the
    number of cut positions manageable.
    """
    values = {19: 'IDENT', 20: 'ASCII', 23: (1, 2, 'OBN'),
              24: ('T', (1, 2, 'OBN')), 25: ('T', (1, 2, 'OBN'), 'L'),
              27: 'UNIT'}
    objects = []
    for n in range(3):
        attrs = []
        for rc in sorted(REPRCODES):
            value = values.get(rc, LARGE_VALUES[rc])
            attrs.append(('A%02d' % rc, rc, [value] * (1 + (n + rc) % 2)))
        objects.append(('OBJECT-%d' % n, attrs))
    return objects


class Messages(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []
    def emit(self, record):
        self.messages.append(record.getMessage())


def parse(path, settype='PARAMETER'):
    """ Load the file and parse all sets of settype. Returns the objects (by
    name) and all logged messages.
    """
    a = common.Actions
    eh = common.ErrorHandler(critical=a.LOG_ERROR, major=a.LOG_WARNING,
                             minor=a.LOG_INFO)
    log = Messages()
    logger = logging.getLogger('dlisio')
    logger.addHandler(log)
    try:
        with dlis.load(path, error_handler=eh) as (f, *_):
            objs = {o.name: o for o in f.find(settype)}
            values = {}
            for name, o in objs.items():
                values[name] = {}
                for label in o.attic.keys():
                    value = o.attic[label].value
                    values[name][label] = (list(value)
                                           if value is not None else None)
    finally:
        logger.removeHandler(log)
    return values, log.messages


def expected_values(attrs):
    values = {label: list(vals) for label, _, vals in attrs}
    values[DEFAULT_LABEL] = list(DEFAULT_VALUE)
    return values


def write_set(path, body):
    write(path, [([fileheader(0), LR(True, 5, body)], None, None, [8188])])


def test_eflr_all_reprcodes(tmpdir):
    objects = objects_all_reprcodes()
    body, _, _ = encode_set(objects)
    path = str(tmpdir.join('set.dlis'))
    write_set(path, body)
    values, messages = parse(path)
    assert messages == []
    assert values == {name: expected_values(attrs) for name, attrs in objects}


def test_eflr_truncated_at_every_byte(tmpdir):
    # The set is cut at every possible position. Objects before the cut must
    # be parsed correctly, nothing after the cut may be read, and a cut inside
    # a component must be reported.
    objects = objects_small()
    body, boundaries, ends = encode_set(objects)
    path = str(tmpdir.join('cut.dlis'))

    for cut in range(1, len(body)):
        write_set(path, body[:cut])
        values, messages = parse(path)

        for (name, attrs), end in zip(objects, ends):
            if end <= cut:
                assert values.get(name) == expected_values(attrs), cut

        known = {name for name, _ in objects}
        assert set(values) <= known, cut

        if cut not in boundaries:
            assert any('end-of-record' in m for m in messages), cut


@pytest.mark.parametrize('reprc', sorted(REPRCODES))
def test_eflr_value_truncated_at_every_byte(tmpdir, reprc):
    # A single object with one large value, cut inside the value
    value = LARGE_VALUES[reprc]
    objects = [('OBJECT', [('A', reprc, [value])])]
    body, boundaries, _ = encode_set(objects)
    size = len(REPRCODES[reprc][1](value))
    path = str(tmpdir.join('value.dlis'))

    for cut in range(len(body) - size + 1, len(body)):
        write_set(path, body[:cut])
        values, messages = parse(path)
        assert any('end-of-record' in m for m in messages), cut
        # The value must not be made up from bytes past the end of the record
        assert values.get('OBJECT', {}).get('A') in (None, []), cut


def corrupt(body, offset, new):
    return body[:offset] + new + body[offset + len(new):]


def test_eflr_huge_count(tmpdir):
    # An attribute claims 2^30 - 1 values, but the record ends after two.
    # The parser must stop at the end of the record, not keep reading.
    objects = objects_small()[:1]
    body, _, _ = encode_set(objects)
    body += b'\x70' + obname(1, 0, 'HUGE-COUNT')
    body += b'\x2D' + uvari(2 ** 30 - 1) + bytes([2])
    body += REPRCODES[2][1](1.5) * 2
    path = str(tmpdir.join('count.dlis'))
    write_set(path, body)
    values, messages = parse(path)
    assert values['OBJECT-0'] == expected_values(objects[0][1])
    assert 'HUGE-COUNT' not in values
    assert any('end-of-record' in m for m in messages)


@pytest.mark.parametrize('reprc', [19, 20, 23, 24, 25, 27])
def test_eflr_length_field_past_record(tmpdir, reprc):
    # The length field of a string (or the ident of an obname) claims more
    # bytes than there are left in the record.
    value = LARGE_VALUES[reprc]
    objects = [('FIRST', [('A', 2, [1.0])]), ('SECOND', [('A', reprc, [value])])]
    body, _, ends = encode_set(objects)
    encoded = REPRCODES[reprc][1](value)
    start = ends[1] - len(encoded)

    if reprc == 20:
        # ASCII: 2-byte uvari length -> maximal 4-byte length. The value is
        # last in the record, so overwriting its first bytes is fine.
        body = corrupt(body, start, uvari(2 ** 30 - 1))
    else:
        # Every string field claims 255 bytes
        b = bytearray(body)
        for i in range(start, ends[1]):
            if b[i] in (50, 100, 200):  # lengths used in LARGE_VALUES
                b[i] = 255
        body = bytes(b)

    path = str(tmpdir.join('length.dlis'))
    write_set(path, body)
    values, messages = parse(path)
    assert values['FIRST'] == expected_values(objects[0][1])
    assert any('end-of-record' in m for m in messages)
    assert values.get('SECOND', {}).get('A') in (None, [])


def test_eflr_corrupted_label_length(tmpdir):
    # A template label claims 255 characters, but the record ends after 3
    body = b'\xF8' + ident('PARAMETER') + ident('SETNAME')
    body += b'\x30' + bytes([255]) + b'A01'
    path = str(tmpdir.join('label.dlis'))
    write_set(path, body)
    values, messages = parse(path)
    assert values == {}
    assert any('end-of-record' in m for m in messages)


@pytest.mark.parametrize('cut', range(1, 21))
def test_eflr_set_component_truncated(tmpdir, cut):
    # The set component (type and name) is cut short
    body = (b'\xF8' + ident('PARAMETER') + ident('SETNAME'))[:cut]
    path = str(tmpdir.join('setcomponent.dlis'))
    write_set(path, body)
    values, messages = parse(path)
    assert values == {}


def test_find_does_not_hang_on_overlong_ascii(tmpdir):
    # Regression: an ASCII attribute in the FILE-HEADER claims more bytes than
    # the record has. find() used to read (and allocate) past the record, which
    # made it hang or crash.
    src = 'data/chap4-7/iflr/broken-fmt-multiframe.dlis'
    path = str(tmpdir.join('overlong-ascii.dlis'))
    shutil.copyfile(src, path)
    with open(path, 'r+b') as f:
        f.seek(142)
        assert f.read(1) == b'\x41'
        f.seek(142)
        f.write(b'\xFF')

    a = common.Actions
    eh = common.ErrorHandler(critical=a.LOG_ERROR, major=a.LOG_WARNING,
                             minor=a.LOG_INFO)
    log = Messages()
    logger = logging.getLogger('dlisio')
    logger.addHandler(log)
    try:
        with dlis.load(path, error_handler=eh) as (f, *_):
            objects = f.find('.*')
            assert len(objects) > 0
    finally:
        logger.removeHandler(log)
    assert any('end-of-record' in m for m in log.messages)
