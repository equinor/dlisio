#include <algorithm>
#include <cerrno>
#include <cassert>
#include <ciso646>
#include <string>
#include <system_error>
#include <vector>
#include <map>
#include <unordered_map>

#include <fmt/core.h>
#include <fmt/format.h>
#include <lfp/lfp.h>
#include <lfp/rp66.h>
#include <lfp/tapeimage.h>

#include <dlisio/file.hpp>
#include <dlisio/exception.hpp>

#include <dlisio/dlis/dlisio.h>
#include <dlisio/dlis/types.h>
#include <dlisio/dlis/io.hpp>

namespace dl = dlisio::dlis;

namespace dlisio { namespace dlis {

dlisio::stream open(const std::string& path, std::int64_t offset)
noexcept (false) {
    auto* file = dlisio::fopen(path.c_str());
    if (!file) {
        auto msg = "unable to open file for path {} : {}";
        throw dlisio::io_error(fmt::format(msg, path, strerror(errno)));
    }

    auto* protocol = lfp_cfile_open_at_offset(file, offset);
    if ( protocol == nullptr ) {
        std::fclose(file);
        const auto msg = "lfp: unable to open lfp protocol cfile at tell {}";
        throw dlisio::io_error(fmt::format(msg, offset));
    }

    return dlisio::stream(protocol);
}

dlisio::stream open_rp66(const dlisio::stream& f) noexcept (false) {
    auto* protocol = lfp_rp66_open(f.protocol());
    if ( protocol == nullptr ) {
        if ( lfp_eof(f.protocol()) )
            throw dlisio::eof_error("lfp: cannot open file past eof");
        else
            throw dlisio::io_error("lfp: unable to apply rp66 protocol");
    }

    return dlisio::stream(protocol);
}

dlisio::stream open_tapeimage(const dlisio::stream& f) noexcept (false) {
    auto* protocol = lfp_tapeimage_open(f.protocol());
    if ( protocol == nullptr ) {
        if ( lfp_eof(f.protocol()) )
            throw dlisio::eof_error("lfp: cannot open file past eof");
        else
            throw dlisio::io_error("lfp: unable to apply tapeimage protocol");
    }
    return dlisio::stream(protocol);
}

namespace {

long long findsul( dlisio::stream& file, int toread ) noexcept (false) {
    long long offset;

    const auto lfrom = file.ltell();
    const auto pfrom = file.ptell();

    std::vector<char> buffer;
    buffer.reserve( toread );
    auto bytes_read = file.read(buffer.data(), toread);

    const auto err = dlis_find_sul(buffer.data(), bytes_read, &offset);

    switch (err) {
        case DLIS_OK:
            return lfrom + offset;

        case DLIS_NOTFOUND: {
            auto msg =
                "searched {} bytes from offset {} (dec), but could not find "
                "storage label";
            throw dlisio::not_found(fmt::format(msg, bytes_read, pfrom));
        }

        case DLIS_INCONSISTENT: {
            auto msg = "found something that could be parts of a SUL, "
                       "file may be corrupted";
            throw std::runtime_error(msg);
        }

        default:
            throw std::runtime_error("dlis_find_sul: unknown error");
    }
}

long long findvrl( dlisio::stream& file, int toread ) noexcept (false) {
    long long offset;

    const auto lfrom = file.ltell();
    const auto pfrom = file.ptell();

    std::vector<char> buffer;
    buffer.reserve( toread );
    auto bytes_read = file.read(buffer.data(), toread);

    const auto err = dlis_find_vrl(buffer.data(), bytes_read, &offset);

    // TODO: error messages could maybe be pulled from core library
    switch (err) {
        case DLIS_OK:
            return lfrom + offset;

        case DLIS_NOTFOUND: {
            const auto msg =
                "searched {} bytes from offset {} (dec), but could not find "
                "visible record envelope pattern [0xFF 0x01]";
            throw dlisio::not_found(fmt::format(msg, bytes_read, pfrom));
        }

        case DLIS_INCONSISTENT: {
            const auto msg = "found [0xFF 0x01] but len field not intact, "
                             "file may be corrupted";
            throw std::runtime_error(msg);
        }

        default:
            throw std::runtime_error("dlis_find_vrl: unknown error");
    }
}

} //namespace

void findsul(dlisio::stream& file, const dl::error_handler& errorhandler,
             bool expected) noexcept(false) {
    const auto lfrom = file.ltell();
    const auto pfrom = file.ptell();
    assert (lfrom == 0);

    long long offset;
    try {
        /* In most cases files are well-formed and we already are positioned
         * on the SUL. Hence reading the minimum required to access needle is
         * enough.
         */
        constexpr auto minread = 15;
        offset = findsul(file, minread);
        assert(offset == lfrom);
    } catch (std::exception& e) {
        /* Find late SUL. For performance reasons attempt reading more bytes
         * only if SUL is expected. */
        if (!expected) {
            throw e;
        }
        // default maxread value comes from real files with trash before SUL
        constexpr auto maxread = 1700;
        file.seek(lfrom);
        offset = findsul(file, maxread);

        assert(offset > lfrom);
        const auto debug = "SUL found at ptell {} (dec), but expected at {}";
        errorhandler.log(
            dl::error_severity::MINOR,
            "dlis::findsul: Searching for SUL",
            "Unexpected bytes found before SUL",
            "2.3.2 Storage Unit Label (SUL): The first 80 bytes of the Visible "
                "Envelope ... constitute a Storage Unit Label.",
            "Unexpected bytes are ignored",
            fmt::format(debug, pfrom + (offset - lfrom), pfrom));
    }
    file.seek(offset);
}

void findvrl(dlisio::stream& file,
             const dl::error_handler& errorhandler) noexcept(false) {
    const auto lfrom = file.ltell();
    const auto pfrom = file.ptell();

    long long offset;
    try {
        /* Expected situation: we are positioned right before VR */
        constexpr auto minread = 4;
        offset = findvrl(file, minread);
        assert(offset == lfrom);
    } catch (std::exception& e) {
        /* Compliance with previous dlisio versions: search 200 bytes for VR.
         * No real file that is saved by this check is known, but it might
         * happen exactly because this check is present.
         */
        constexpr auto maxread = 200;
        file.seek(lfrom);
        offset = findvrl(file, maxread);

        assert(offset > lfrom);
        const auto debug = "VR found at ptell {} (dec), but expected at {}";
        errorhandler.log(
            dl::error_severity::MINOR,
            "dlis::findvrl: Searching for VR",
            "Unexpected bytes found before VR",
            "",
            "Unexpected bytes ignored",
            fmt::format(debug, pfrom + (offset - lfrom), pfrom));
    }
    file.seek(offset);
}

bool record::isexplicit() const noexcept (true) {
    return this->attributes & DLIS_SEGATTR_EXFMTLR;
}

bool record::isencrypted() const noexcept (true) {
    return this->attributes & DLIS_SEGATTR_ENCRYPT;
}

namespace {

template < typename T >
bool attr_consistent( const T& ) noexcept (true) {
    // TODO: implement
    // internal attributes should have both successor and predecessor
    // first only successors, last only predecessors
    return true;
}

template < typename T >
bool type_consistent( const T& ) noexcept (true) {
    // TODO: implement
    // should be all-equal
    return true;
}

void trim_segment(std::uint8_t attrs,
                  const char* begin,
                  int segment_size,
                  std::vector< char >& segment,
                  const dl::error_handler& errorhandler)
noexcept (false) {
    int trim = 0;
    const auto* end = begin + segment_size;
    const auto err = dlis_trim_record_segment(attrs, begin, end, &trim);

    switch (err) {
        case DLIS_OK:
            segment.resize(segment.size() - trim);
            return;

        case DLIS_BAD_SIZE: {
            if (trim - segment_size != DLIS_LRSH_SIZE) {
                const auto msg =
                    "bad segment trim: trim size (which is {}) "
                    ">= segment.size() (which is {})";
                throw std::runtime_error(fmt::format(msg, trim, segment_size));
            }

            errorhandler.log(
                dl::error_severity::MINOR,
                "extract (trim_segment)",
                "trim size (padbytes + checksum + trailing length) = logical "
                    "record segment length",
                "[from 2.2.2.1 Logical Record Segment Header (LRSH) and "
                    "2.2.2.4 Logical Record Segment Trailer (LRST) situation "
                    "should be impossible]",
                "Segment is skipped", "");

            segment.resize(segment.size() - segment_size);
            return;
        }

        default:
            throw std::invalid_argument("dlis_trim_record_segment");
    }
}

}

/*
 * store attributes in a string to use the short-string optimisation if
 * available. Just before commit, these are checked for consistency, i.e.
 * that segments don't report inconsistent information on encryption and
 * formatting.
 */
template < typename T >
using shortvec = std::basic_string< T >;


record extract(dlisio::stream& file, long long tell, error_handler& errorhandler)
noexcept (false) {
    record rec;
    rec.data.reserve( 8192 );
    auto nbytes = std::numeric_limits< std::int64_t >::max();
    return extract(file, tell, nbytes, rec, errorhandler);
}

record& extract(dlisio::stream& file, long long tell, long long bytes, record& rec,
                error_handler& errorhandler) noexcept (false) {
    shortvec< std::uint8_t > attributes;
    shortvec< int > types;
    bool consistent = true;

    rec.data.clear();
    file.seek(tell);

    while (true) {
        char buffer[ DLIS_LRSH_SIZE ];
        auto nread = file.read( buffer, DLIS_LRSH_SIZE );
        if ( nread < DLIS_LRSH_SIZE )
            throw std::runtime_error("extract: unable to read LRSH, file truncated");

        int len, type;
        std::uint8_t attrs;
        dlis_lrsh( buffer, &len, &attrs, &type );

        len -= DLIS_LRSH_SIZE;

        attributes.push_back( attrs );
        types.push_back( type );

        const long long prevsize = rec.data.size();
        const auto remaining = bytes - prevsize;

        auto to_read = len;
        /*
         * If the remaining bytes-to-read is less than the full LRS, we
         * can get away with reading a partial LRS as long as there is no
         * padding, checksum or trailing length.
         */
        if ( not (attrs & DLIS_SEGATTR_PADDING) and
             not (attrs & DLIS_SEGATTR_TRAILEN) and
             not (attrs & DLIS_SEGATTR_CHCKSUM) and
             remaining < len ) {

            to_read = remaining;
        }

        rec.data.resize( prevsize + to_read );

        nread = file.read(rec.data.data() + prevsize, to_read);
        if ( nread < to_read )
            throw std::runtime_error("extract: unable to read LRS, file truncated");

        /*
         * chop off trailing length and checksum for now
         * TODO: verify integrity by checking trailing length
         * TODO: calculate checksum
         */

        const auto* fst = rec.data.data() + prevsize;
        trim_segment(attrs, fst, len, rec.data, errorhandler);

        /* if the whole segment is getting trimmed, it's unclear if successor
         * attribute should be erased or not.  For now ignoring.  Suspecting
         * issue will never occur as whole "too many padbytes" problem might be
         * caused by encryption
         */

        const auto has_successor = attrs & DLIS_SEGATTR_SUCCSEG;
        const long long bytes_left = bytes - rec.data.size();
        if (has_successor and bytes_left > 0) continue;

        /*
         * The record type only cares about encryption and formatting, so only
         * extract those for checking consistency. Nothing else is interesting
         * to users, as it only describes how to read this specific segment
         */
        static const auto fmtenc = DLIS_SEGATTR_EXFMTLR | DLIS_SEGATTR_ENCRYPT;
        rec.attributes = attributes.front() & fmtenc;
        rec.type = types.front();

        rec.consistent = consistent;
        if (not attr_consistent( attributes )) rec.consistent = false;
        if (not type_consistent( types ))      rec.consistent = false;
        if (bytes_left < 0) rec.data.resize(bytes);
        return rec;
    }
}

namespace {

/*
 * The largest possible OBNAME is 4 (origin) + 1 (copy) + 1 + 255 (ident)
 * bytes. Reading this many bytes from an implicit record is always enough to
 * determine which object it belongs to.
 */
constexpr std::size_t OBNAME_SIZE_MAX = 262;

/*
 * Cache of fdata keys seen so far in a logical file, keyed on record type +
 * the raw obname bytes. Files typically have very few distinct frames, so
 * this avoids constructing (and allocating) a fingerprint for every record.
 */
struct fdata_keys {
    std::unordered_map< std::string, int > ids;
    std::string scratch;

    int lookup(int type,
               const char* obname,
               std::size_t size,
               std::vector< dl::ident >& fingerprints) noexcept (false) {
        scratch.assign(1, char(type));
        scratch.append(obname, size);

        const auto itr = this->ids.find(scratch);
        if (itr != this->ids.end()) return itr->second;

        int32_t origin;
        uint8_t copy;
        int32_t idlen;
        char id[ 256 ];
        dlis_obname(obname, &origin, &copy, &idlen, id);

        dl::obname name{ dl::origin{ origin },
                         dl::ushort{ copy },
                         dl::ident{ std::string{ id, id + idlen } } };

        const auto settype = type == 0 ? "FRAME" : "NO-FORMAT";
        const int key = int(fingerprints.size());
        fingerprints.push_back(name.fingerprint(settype));
        this->ids.emplace(scratch, key);
        return key;
    }
};

/*
 * Try to determine the fdata index entry of an implicit record from its first
 * segment.
 *
 * findfdata reads the first OBNAME_SIZE_MAX bytes of an implicit record with
 * extract(), which may span several segments, and reports any errors it
 * encounters on the way. To guarantee identical results (including errors),
 * the record is only resolved here if extract() would not need to look
 * beyond this segment, and the segment is intact. Anything else is left as
 * unresolved, and findfdata will process it exactly as before.
 *
 * body is the segment body (everything after the LRSH), of which nread bytes
 * were successfully read.
 */
int resolve_fdata(std::uint8_t attrs,
                  int type,
                  const char* body,
                  int bodylen,
                  std::int64_t nread,
                  fdata_keys& keys,
                  std::vector< dl::ident >& fingerprints) noexcept (false) {
    const auto unresolved = stream_offsets::fdata_unresolved;

    if (nread != bodylen) return unresolved;

    int trim = 0;
    const auto err = dlis_trim_record_segment(attrs,
                                              body,
                                              body + bodylen,
                                              &trim);
    if (err != DLIS_OK) return unresolved;

    const std::size_t size = bodylen - trim;
    const bool has_successor = attrs & DLIS_SEGATTR_SUCCSEG;
    if (has_successor and size < OBNAME_SIZE_MAX) return unresolved;

    if (attrs & DLIS_SEGATTR_ENCRYPT) return stream_offsets::fdata_skip;
    if (type != 0 and type != 1)      return stream_offsets::fdata_skip;
    if (size == 0)                    return stream_offsets::fdata_skip;

    /*
     * Make sure the full obname is inside the segment before decoding it.
     * Corrupted obnames are left to findfdata, which reports them.
     */
    const auto b0 = std::uint8_t(body[0]);
    std::size_t obname_size = (b0 & 0x80) == 0 ? 1
                            : (b0 & 0x40) == 0 ? 2
                            : 4;
    obname_size += 2; // copy number + ident length
    if (obname_size > size) return unresolved;
    obname_size += std::uint8_t(body[obname_size - 1]);
    if (obname_size > size) return unresolved;

    return keys.lookup(type, body, obname_size, fingerprints);
}

}

stream_offsets findoffsets( dlisio::stream& file, dl::error_handler& errorhandler)
noexcept (false) {
    stream_offsets ofs;
    fdata_keys keys;
    std::vector< char > body;
    int pending_fdata = stream_offsets::fdata_unresolved;

    std::int64_t lr_offset = 0;
    std::int64_t lrs_offset = 0;

    bool has_successor = false;
    char buffer[ DLIS_LRSH_SIZE ];

    const auto handle = [&]( const std::string& problem ) {
        const auto context = "dlis::findoffsets (indexing logical file)";

        const auto debug = "Physical tell: {} (dec), "
                           "Logical Record tell: {} (dec), "
                           "Logical Record Segment tell: {} (dec)";

        errorhandler.log(
            dl::error_severity::CRITICAL, context, problem, "",
            "Indexing is suspended at last valid Logical Record",
            fmt::format(debug, file.ptell(), lr_offset, lrs_offset));

        ofs.broken.push_back( lr_offset );
    };

    int len = 0;
    auto read = 0;

    file.seek(lrs_offset);

    while (true) {
        /*
         * The previous segment has been read completely, but nothing of this
         * one, so the physical tell is where this segment (or the visible
         * record that contains it) starts. Should this segment start a new
         * logical file, that's where it must be opened.
         */
        const auto lrsh_ptell = file.ptell();
        try {
            read = file.read(buffer, DLIS_LRSH_SIZE);
        } catch (std::exception& e) {
            handle(e.what());
            break;
        }

        // read operation is enough to set eof correctly
        if (file.eof()) {
            if (read == 0) {
                if (has_successor) {
                    const auto problem =
                        "Reached EOF, but last logical record segment expects "
                        "successor";
                    handle(problem);
                }
                break;
            }
            if (read < 4) {
                /*
                 * Very unlikely situation.
                 * Usually exception will be thrown during read.
                 */
                const auto problem =
                    "File truncated in Logical Record Header";
                handle(problem);
                break;
            }
            /*
             * Do nothing if read == 4
             * This might be the problem for next Logical File.
             * If not, it will be dealt with later
             */
        }

        int type;
        std::uint8_t attrs;
        dlis_lrsh( buffer, &len, &attrs, &type );
        if (len < 4) {
            const auto problem =
                "Too short logical record. Length can't be less than 4, "
                "but was {}";
            handle(fmt::format(problem, len));
            break;
        }

        bool isexplicit      = attrs & DLIS_SEGATTR_EXFMTLR;
        bool has_predecessor = attrs & DLIS_SEGATTR_PREDSEG;

        if (not (has_predecessor)) {
            if (isexplicit and type == 0 and ofs.explicits.size()) {
                /*
                 * Wrap up when we encounter a EFLR of type FILE-HEADER that
                 * is NOT the first Logical Record. More precisely we expect
                 * the _first_ LR we encounter to be a FILE-HEADER. We
                 * gather up this LR and all successive LR's until we
                 * encounter another FILE-HEADER.
                 */

                if (has_successor) {
                    const auto problem =
                        "End of logical file, but last logical "
                        "record segment expects successor";
                    handle(problem);
                    break;
                }

                // seek to assure handle is in the right place to read next LF
                file.seek( lrs_offset );
                ofs.next_logical_file_ptell = lrsh_ptell;
                break;
            }
        }

        const bool first_segment = lrs_offset == lr_offset;
        has_successor = attrs & DLIS_SEGATTR_SUCCSEG;
        lrs_offset += len;

        /*
         * Skip the segment by reading its body. Reading sequentially is much
         * cheaper than seeking past the segment, as every seek goes all the
         * way down to the underlying file and (typically) discards its
         * buffer. Reading also correctly sets EOF, and detects truncated
         * segments.
         *
         * Note that lfp returns UNEXPECTED_EOF for cfile when truncation
         * happens inside of declared data
         * TODO: assure behavior for other io types
         */
        const int bodylen = len - DLIS_LRSH_SIZE;
        body.resize(bodylen);
        std::int64_t nread = -1;
        bool body_ok = true;
        try {
            nread = file.read(body.data(), bodylen);
        } catch (const std::exception&) {
            body_ok = false;
        }

        if (not body_ok) {
            /*
             * The segment is broken. Diagnose it by seeking to, and reading,
             * its last byte, as that distinguishes broken visible records
             * (seek fails) from truncated segments (read fails), and gives
             * consistent diagnostics.
             */
            nread = -1;
            char tmp;
            try {
                file.seek(lrs_offset - 1);
            } catch (std::exception& e) {
                handle(e.what());
                break;
            }
            try {
                file.read(&tmp, 1);
            } catch (const std::runtime_error& e) {
                const auto problem = "File truncated in Logical Record Segment";
                handle(problem);
                break;
            }
        }

        /*
         * Index the frame data on the fly when possible. We are already
         * positioned at the OBNAME, which saves findfdata from having to
         * visit the record again.
         */
        if (first_segment) {
            pending_fdata = stream_offsets::fdata_unresolved;
            if (not isexplicit) {
                pending_fdata = resolve_fdata(attrs, type, body.data(),
                                              bodylen, nread,
                                              keys, ofs.fingerprints);
            }
        }

        if (not (has_successor)) {
            if (isexplicit) {
                ofs.explicits.push_back( lr_offset );
            } else {
                ofs.implicits.push_back( lr_offset );
                ofs.fdata.push_back( pending_fdata );
            }

            lr_offset = lrs_offset;
        }
    }
    return ofs;
}

namespace {

using fdata_map = std::map< dl::ident, std::vector< long long > >;

/*
 * Read the obname of the implicit record at tell, and add the record to the
 * fdata index.
 */
void index_implicit(dlisio::stream& file,
                    long long tell,
                    record& rec,
                    fdata_map& xs,
                    dl::error_handler& errorhandler) noexcept (false) {
    const auto handle = [&]( const std::string& problem ) {
        const auto context = "dlis::findfdata: Indexing implicit records";
        const auto abs_tell = "Physical tell (end of the record): {} (dec)";
        const auto debug = fmt::format(abs_tell, file.ptell());
        errorhandler.log(dl::error_severity::CRITICAL, context, problem, "",
                         "Record is skipped", debug);
    };

    try {
        extract(file, tell, OBNAME_SIZE_MAX, rec, errorhandler);
    } catch (std::exception& e) {
        handle(e.what());
        return;
    }

    if (rec.isencrypted()) return;
    if (rec.type != 0 and rec.type != 1) return;
    if (rec.data.size() == 0) return;

    const auto* begin = rec.data.data();
    const auto* end   = begin + rec.data.size();
    int obname_size;
    if (dlis_value_size(DLIS_FMT_OBNAME, begin, end, &obname_size)
        != DLIS_OK) {
        const auto problem =
            "fdata record corrupted, error on reading obname";
        handle(problem);
        return;
    }

    int32_t origin;
    uint8_t copy;
    int32_t idlen;
    char id[ 256 ];
    dlis_obname(begin, &origin, &copy, &idlen, id);
    dl::obname tmp{ dl::origin{ origin },
                    dl::ushort{ copy },
                    dl::ident{ std::string{ id, id + idlen } } };

    if (rec.type == 0)
        xs[tmp.fingerprint("FRAME")].push_back( tell );
    if (rec.type == 1)
        xs[tmp.fingerprint("NO-FORMAT")].push_back( tell );
}

}

std::map< dl::ident, std::vector< long long > >
findfdata(dlisio::stream& file, const std::vector< long long >& tells,
dl::error_handler& errorhandler) noexcept (false) {
    fdata_map xs;

    record rec;
    rec.data.reserve( OBNAME_SIZE_MAX );

    for (auto tell : tells)
        index_implicit(file, tell, rec, xs, errorhandler);

    return xs;
}

std::map< dl::ident, std::vector< long long > >
findfdata(dlisio::stream& file, const stream_offsets& ofs,
dl::error_handler& errorhandler) noexcept (false) {
    if (ofs.fdata.size() != ofs.implicits.size())
        return findfdata(file, ofs.implicits, errorhandler);

    fdata_map xs;

    record rec;
    rec.data.reserve( OBNAME_SIZE_MAX );

    /*
     * Records are visited in file order, both resolved and unresolved ones,
     * so that the offsets for every key are in file order, and errors are
     * reported in the same order as by findfdata(file, tells, errorhandler).
     *
     * std::map never invalidates pointers to its elements, so the entries
     * for the resolved keys can be cached.
     */
    std::vector< std::vector< long long >* > entries(ofs.fingerprints.size());

    for (std::size_t i = 0; i < ofs.implicits.size(); ++i) {
        const auto tell = ofs.implicits[i];
        const auto key  = ofs.fdata[i];

        if (key == stream_offsets::fdata_skip) continue;

        if (key == stream_offsets::fdata_unresolved) {
            index_implicit(file, tell, rec, xs, errorhandler);
            continue;
        }

        auto*& entry = entries.at(key);
        if (not entry) entry = &xs[ofs.fingerprints[key]];
        entry->push_back(tell);
    }

    return xs;
}

} // namespace dlis

} // namespace dlisio
