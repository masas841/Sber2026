#pragma once
#include <cstdint>
#include <cstring>

namespace protocol {
inline bool hex(const char* s, size_t n) {
    if (!s || strlen(s)!=n) return false;
    for (size_t i=0;i<n;++i) if (!(('0'<=s[i] && s[i]<='9') || ('a'<=s[i] && s[i]<='f'))) return false;
    return true;
}
inline bool decodeHex(const char* in, uint8_t* out, size_t n) {
    if (!hex(in,n*2)) return false;
    auto digit=[](char c){ return c>='a' ? c-'a'+10 : c-'0'; };
    for (size_t i=0;i<n;i++) out[i]=uint8_t((digit(in[2*i])<<4)|digit(in[2*i+1]));
    return true;
}
inline bool fresh(int64_t now, int64_t expiry, bool update) {
    return expiry>now && expiry-now <= (update ? 16000 : 6000);
}
// One server, no queue. Holds the IDs longer than the longest valid command at normal QR rates.
class History {
    char seen[64][17]{};
    unsigned cursor=0;
public:
    bool remember(const char* id) {
        if (!hex(id,16)) return false;
        for (const auto& other : seen) if (!strcmp(other,id)) return false;
        memcpy(seen[cursor++ % 64], id, 17);
        return true;
    }
};
inline bool validChunk(const uint8_t* data, size_t count, uint32_t offset, uint32_t size) {
    if (!data || count<5 || count>8196 || offset>=size || count-4>size-offset) return false;
    uint32_t pos=(uint32_t(data[0])<<24)|(uint32_t(data[1])<<16)|(uint32_t(data[2])<<8)|data[3];
    return pos==offset && (offset!=0 || data[4]==0xe9);
}
}
