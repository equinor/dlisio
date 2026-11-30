#ifndef DLISIO_IO_HPP
#define DLISIO_IO_HPP

#include <array>
#include <string>
#include <tuple>
#include <vector>
#include <map>

#include <lfp/lfp.h>

#include <dlisio/file.hpp>
#include <dlisio/dlis/types.hpp>
#include <dlisio/dlis/records.hpp>

namespace dlisio { namespace dlis {

namespace dl = dlisio::dlis;

struct stream_offsets {
    std::vector< long long > explicits;
    std::vector< long long > implicits;
    std::vector< long long > broken;

    /*
     * fdata index of the implicit records, as far as it could be resolved by
     * findoffsets while it was passing over the records anyway.
     *
     * fdata[i] describes implicits[i]: either an index into fingerprints, or
     * one of the fdata_* constants below. Records that are unresolved must
     * be read again by findfdata. fdata is either empty, or has the same size
     * as implicits.
     */
    enum : int {
        fdata_skip       = -1,
        fdata_unresolved = -2,
    };
    std::vector< int > fdata;
    std::vector< dl::ident > fingerprints;

    /*
     * Physical tell of the start of the next logical file, i.e. where the
     * visible record (or, for TIF files, the tape mark) that contains its
     * first segment begins. -1 if findoffsets did not stop at the start of a
     * new logical file.
     */
    std::int64_t next_logical_file_ptell = -1;
};

dlisio::stream open(const std::string&, std::int64_t) noexcept (false);
dlisio::stream open_rp66(const dlisio::stream&) noexcept (false);
dlisio::stream open_tapeimage(const dlisio::stream&) noexcept (false);

/* Find SUL and position on it.
 *
 * Stream is expected to be positioned at the supposed SUL start.
 * Check will be performed in two steps. First, mininum amount of bytes that
 * should be enough to find SUL will be read and processed. If SUL is not found
 * in the first step, but is expected, then SUL is assumed to be late and in
 * second step maximum amount of bytes is read.
 *
 * If SUL is not found, RuntimeException is thrown.
 */
void findsul(dlisio::stream&, const dl::error_handler&, bool) noexcept(false);

/* Find VR and position on it.
 *
 * Stream is expected to be positioned at the supposed VR start.
 * Check will be performed in two steps. First, mininum amount of bytes that
 * should be enough to find VR will be read and processed. If VR is not found
 * in the first step, then in second step maximum amount of bytes is read. It's
 * unclear if second step allows to unlock any real files. It is present for
 * compliance with older dlisio versions.
 *
 * If VR is nout found, RuntimeException is thrown.
 */
void findvrl(dlisio::stream&, const dl::error_handler&) noexcept(false);

dl::record extract(dlisio::stream&, long long, dl::error_handler&) noexcept (false);
dl::record& extract(dlisio::stream&, long long, long long, dl::record&,
    dl::error_handler&) noexcept (false);

stream_offsets findoffsets(dlisio::stream&, dl::error_handler&) noexcept (false);

std::map< dl::ident, std::vector< long long > >
findfdata(dlisio::stream&, const std::vector< long long >&, dl::error_handler&)
noexcept (false);

/*
 * Same as findfdata(stream, offsets.implicits, errorhandler), but only reads
 * the records that findoffsets was not able to resolve by itself.
 */
std::map< dl::ident, std::vector< long long > >
findfdata(dlisio::stream&, const stream_offsets&, dl::error_handler&)
noexcept (false);

} // namespace dlis

} // namespace dlisio

#endif // DLISIO_IO_HPP
