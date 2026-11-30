#include <string>
#include <vector>

#include <catch2/catch.hpp>

#include <dlisio/dlis/dlisio.h>

namespace {

/*
 * The value in bytes must have exactly that size, and every shorter buffer
 * (i.e. a record that ends inside the value) must be reported as truncated.
 */
void check_value_size(char fmt, const std::vector< unsigned char >& bytes) {
    const auto* src = reinterpret_cast< const char* >(bytes.data());
    const int len = static_cast< int >(bytes.size());

    int size = -1;
    CHECK(dlis_value_size(fmt, src, src + len, &size) == DLIS_OK);
    CHECK(size == len);

    for (int end = 0; end < len; ++end) {
        size = -1;
        INFO("fmt " << fmt << ", record ends after " << end << " bytes");
        CHECK(dlis_value_size(fmt, src, src + end, &size) == DLIS_TRUNCATED);
        CHECK(size == -1);
    }
}

std::vector< unsigned char > ident(const std::string& s) {
    std::vector< unsigned char > v{ static_cast< unsigned char >(s.size()) };
    v.insert(v.end(), s.begin(), s.end());
    return v;
}

std::vector< unsigned char > concat(
        std::initializer_list< std::vector< unsigned char > > parts) {
    std::vector< unsigned char > v;
    for (const auto& p : parts) v.insert(v.end(), p.begin(), p.end());
    return v;
}

}

TEST_CASE("Size of fixed-size values", "[value-size]") {
    check_value_size(DLIS_FMT_FSHORT, std::vector< unsigned char >(2, 0xAA));
    check_value_size(DLIS_FMT_FSINGL, std::vector< unsigned char >(4, 0xAA));
    check_value_size(DLIS_FMT_FSING1, std::vector< unsigned char >(8, 0xAA));
    check_value_size(DLIS_FMT_FSING2, std::vector< unsigned char >(12, 0xAA));
    check_value_size(DLIS_FMT_ISINGL, std::vector< unsigned char >(4, 0xAA));
    check_value_size(DLIS_FMT_VSINGL, std::vector< unsigned char >(4, 0xAA));
    check_value_size(DLIS_FMT_FDOUBL, std::vector< unsigned char >(8, 0xAA));
    check_value_size(DLIS_FMT_FDOUB1, std::vector< unsigned char >(16, 0xAA));
    check_value_size(DLIS_FMT_FDOUB2, std::vector< unsigned char >(24, 0xAA));
    check_value_size(DLIS_FMT_CSINGL, std::vector< unsigned char >(8, 0xAA));
    check_value_size(DLIS_FMT_CDOUBL, std::vector< unsigned char >(16, 0xAA));
    check_value_size(DLIS_FMT_SSHORT, std::vector< unsigned char >(1, 0xAA));
    check_value_size(DLIS_FMT_SNORM,  std::vector< unsigned char >(2, 0xAA));
    check_value_size(DLIS_FMT_SLONG,  std::vector< unsigned char >(4, 0xAA));
    check_value_size(DLIS_FMT_USHORT, std::vector< unsigned char >(1, 0xAA));
    check_value_size(DLIS_FMT_UNORM,  std::vector< unsigned char >(2, 0xAA));
    check_value_size(DLIS_FMT_ULONG,  std::vector< unsigned char >(4, 0xAA));
    check_value_size(DLIS_FMT_DTIME,  std::vector< unsigned char >(8, 0xAA));
    check_value_size(DLIS_FMT_STATUS, std::vector< unsigned char >(1, 0x01));
}

TEST_CASE("Size of UVARI and ORIGIN values", "[value-size]") {
    for (const char fmt : { DLIS_FMT_UVARI, DLIS_FMT_ORIGIN }) {
        check_value_size(fmt, { 0x7F });
        check_value_size(fmt, { 0x80, 0xFF });
        check_value_size(fmt, { 0xBF, 0xFF });
        check_value_size(fmt, { 0xC0, 0x00, 0x00, 0x01 });
        check_value_size(fmt, { 0xFF, 0xFF, 0xFF, 0xFF });
    }
}

TEST_CASE("Size of IDENT, UNITS and ASCII values", "[value-size]") {
    check_value_size(DLIS_FMT_IDENT, ident(""));
    check_value_size(DLIS_FMT_IDENT, ident("ABC"));
    check_value_size(DLIS_FMT_IDENT, ident(std::string(255, 'X')));
    check_value_size(DLIS_FMT_UNITS, ident("m/s"));

    // ASCII has a UVARI length, of 1, 2 or 4 bytes
    check_value_size(DLIS_FMT_ASCII, { 0x00 });
    check_value_size(DLIS_FMT_ASCII, concat({ { 0x03 }, { 'a', 'b', 'c' } }));
    std::vector< unsigned char > ascii300{ 0x81, 0x2C };   // length 300
    ascii300.insert(ascii300.end(), 300, 'a');
    check_value_size(DLIS_FMT_ASCII, ascii300);
    std::vector< unsigned char > ascii4{ 0xC0, 0x00, 0x00, 0x05 };
    ascii4.insert(ascii4.end(), 5, 'a');
    check_value_size(DLIS_FMT_ASCII, ascii4);
}

TEST_CASE("Size of OBNAME, OBJREF and ATTREF values", "[value-size]") {
    const auto obname = concat({ { 0x80, 0x01 }, { 0x07 }, ident("NAME") });
    check_value_size(DLIS_FMT_OBNAME, obname);
    check_value_size(DLIS_FMT_OBNAME, concat({ { 0x01, 0x00 }, ident("") }));
    check_value_size(DLIS_FMT_OBJREF, concat({ ident("TYPE"), obname }));
    check_value_size(DLIS_FMT_ATTREF,
                     concat({ ident("TYPE"), obname, ident("LABEL") }));
}

TEST_CASE("Length fields that point past the end", "[value-size]") {
    int size = -1;

    // An IDENT that claims 255 bytes, but has 3
    const std::vector< unsigned char > id{ 0xFF, 'a', 'b', 'c' };
    const auto* src = reinterpret_cast< const char* >(id.data());
    CHECK(dlis_value_size(DLIS_FMT_IDENT, src, src + id.size(), &size)
          == DLIS_TRUNCATED);

    // An ASCII that claims 2^30 - 1 bytes, but has 2
    const std::vector< unsigned char > ascii{ 0xFF, 0xFF, 0xFF, 0xFF, 'a', 'b' };
    src = reinterpret_cast< const char* >(ascii.data());
    CHECK(dlis_value_size(DLIS_FMT_ASCII, src, src + ascii.size(), &size)
          == DLIS_TRUNCATED);
    CHECK(size == -1);
}

TEST_CASE("Invalid arguments to dlis_value_size", "[value-size]") {
    const char buffer[8] = {};
    int size = -1;
    CHECK(dlis_value_size('?', buffer, buffer + 8, &size) == DLIS_INVALID_ARGS);
    CHECK(dlis_value_size(DLIS_FMT_FSINGL, nullptr, buffer, &size)
          == DLIS_INVALID_ARGS);

    // end before src is a record with no bytes left
    CHECK(dlis_value_size(DLIS_FMT_USHORT, buffer + 4, buffer, &size)
          == DLIS_TRUNCATED);
}
