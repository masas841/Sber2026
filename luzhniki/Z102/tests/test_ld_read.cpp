#include "../firmware/src/ld_read.h"
#include <cassert>
#include <cstdio>
using namespace ldread;
static Ack decode(Request wanted,const char* hex) {
    Ack ack;
    unsigned u=0, complete=0;
    while(*hex) {
        assert(sscanf(hex,"%2x",&u)==1);
        complete+=ack.feed(uint8_t(u),wanted);
        hex+=2;
    }
    assert(complete==1);
    return ack;
}
int main(){
    uint8_t bytes[14];
    for(int i=0;i<256;++i) {
        size_t n=encode(Request(i),bytes);
        bool allowed=i==0xff||i==0xfe||i==0xa0||i==0x91||i==0xc1;
        assert(allowed==(n>0));
        if(n){
            assert(n==(i==0xff?14:12)&&bytes[6]==i&&!bytes[7]&&bytes[n-1]==1);
            if(i==0xff)assert(bytes[8]==1&&!bytes[9]);
        }
    }
    Settings s;
    assert(s.parse(Request::Begin,decode(Request::Begin,"fdfcfbfa0800ff0100000100400004030201")));
    assert(s.parse(Request::Version,decode(Request::Version,"aaff0300fd00fdfcfbfa0400fe01000004030201fdfcfbfa0c00a0010000000002011624062204030201")));
    assert(!strcmp(s.version,"1.02.22062416"));
    assert(s.parse(Request::Tracking,decode(Request::Tracking,"fdfcfbfa060091010000010004030201"))&&s.tracking==1);
    assert(s.parse(Request::Tracking,decode(Request::Tracking,"fdfcfbfa060091010000020004030201"))&&s.tracking==2);
    assert(!s.parse(Request::Tracking,decode(Request::Tracking,"fdfcfbfa060091010100000004030201")));
    assert(!s.parse(Request::Tracking,decode(Request::Tracking,"fdfcfbfa060091010000090004030201")));
    assert(s.tracking==2);
    auto zones=decode(Request::Zones,"fdfcfbfa1e00c10100000100e803e80318fc88130000000000000000000000000000000004030201");
    assert(s.parse(Request::Zones,zones) && s.filter==1 && s.rect[0][2]==-1000 && s.rect[0][3]==5000 && s.rect[2][3]==0);
    for(int mode=0;mode<4;mode++){
        zones.data[10]=uint8_t(mode);
        assert(s.parse(Request::Zones,zones)==(mode<=2));
    }
    assert(s.parse(Request::End,decode(Request::End,"fdfcfbfafffffdfcfbfa0400fe01000004030200fdfcfbfa0400fe01000004030201")));
    assert(radarName("HLK-LD2450_5CC2")&& !radarName("HLK-LD2410_5CC2")&& !radarName("HLK-LD2450_") && !radarName("HLK-LD2450_1234 xyz"));
    puts("PASS LD2450 read-only whitelist, replies, mode, zones, version, noise, wrong ACK, invalid frames, device names");
}
