#include "../firmware/src/guards.h"
#include <cassert>
#include <stdint.h>
#include <cstdio>
int main() {
 using namespace protocol;
 History seen;
 assert(seen.remember("0102030405060708"));
 assert(!seen.remember("0102030405060708"));
 assert(!seen.remember("00"));
 assert(!seen.remember("010203040506070z"));
 assert(!hex(nullptr,4));
 uint8_t bytes[2]={};
 assert(decodeHex("09af",bytes,2) && bytes[0]==9 && bytes[1]==175);
 assert(!decodeHex("fad9f",bytes,2));
 int64_t t=1800000000000LL;
 assert(fresh(t,t+2000,false) && fresh(t,t+5000,false));
 assert(!fresh(t,t+15000,false) && fresh(t,t+15000,true));
 assert(!fresh(t,t,true) && !fresh(t,t-1,false));
 uint8_t data[8197]={0,0,0,0,0xe9};
 assert(validChunk(data,8196,0,789552));
 assert(!validChunk(data,8197,0,789552));
 assert(!validChunk(data,4,0,789552));
 assert(!validChunk(data,8196,0,8188));
 assert(!validChunk(data,8196,8192,789552));
 data[4]=0;assert(!validChunk(data,8196,0,789552));
 data[2]=32;
 assert(validChunk(data,8196,8192,789552));
 assert(!validChunk(data,8196,8192,16383));
 assert(!validChunk(data,5,8192,8192));
 assert(validChunk(data,5,8192,8193));
 puts("PASS: IDs, expiry, SHA decoding, OTA offsets, magic, size bounds.");
}