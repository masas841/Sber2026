#pragma once
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>

// LD2450 serial protocol v1.03. Commands are fixed here, never supplied by a caller.
namespace ldread {
enum class Request : uint8_t { Begin=0xff, Version=0xa0, Tracking=0x91, Zones=0xc1, End=0xfe };
inline size_t encode(Request request, uint8_t (&out)[14]) {
    const bool begin=request==Request::Begin;
    switch(request) {
        case Request::Begin: case Request::Version: case Request::Tracking:
        case Request::Zones: case Request::End: break;
        default: return 0;
    }
    const uint8_t header[]={0xfd,0xfc,0xfb,0xfa,uint8_t(begin?4:2),0,uint8_t(request),0,1,0};
    const uint8_t tail[]={4,3,2,1};
    const size_t n=begin?10:8;
    memcpy(out,header,n);
    memcpy(out+n,tail,4);
    return n+4;
}
inline uint16_t le(const uint8_t* p) { return p[0]|(uint16_t(p[1])<<8); }
struct Ack {
    uint8_t data[40]{};
    uint8_t n=0;
    uint16_t status() const { return le(data+8); }
    // A notification can contain a partial reply, several replies or live reports.
    bool feed(uint8_t b, Request wanted) {
        static constexpr uint8_t sync[]={0xfd,0xfc,0xfb,0xfa};
        static constexpr uint8_t tail[]={4,3,2,1};
        if(n==sizeof data)n=0;
        data[n++]=b;
        while(n){
            if(!memcmp(data,sync,n<4?n:4)){
                if(n<6)return false;
                const size_t len=le(data+4);
                if(len>=4 && len<=30 && !(len&1)){
                    if(n<8)return false;
                    if(data[6]==uint8_t(wanted)&&data[7]==1){
                        if(n<len+10)return false;
                        if(!memcmp(data+6+len,tail,4)){
                            n=0;
                            return true;
                        }
                    }
                }
            }
            --n;memmove(data,data+1,n);
        }
        return false;
    }
};
struct Settings {
    char version[20]{};
    int tracking=-1, filter=-1;
    int16_t rect[3][4]{};
    bool parse(Request request,const Ack& a) {
        const auto* p=a.data;
        if(p[6]!=uint8_t(request)||p[7]!=1||a.status())return false;
        const int len=le(p+4);
        switch(request) {
        case Request::Begin: return len==8 || len==4;
        case Request::End: return len==4;
        case Request::Version:
            if(len!=12)return false;
            snprintf(version,sizeof version,"%X.%02X.%02X%02X%02X%02X",p[13],p[12],p[17],p[16],p[15],p[14]);
            return true;
        case Request::Tracking:
            if(len!=6||(le(p+10)!=1 && le(p+10)!=2))return false;
            tracking=le(p+10);
            return true;
        case Request::Zones:
            if(len!=30||le(p+10)>2)return false;
            filter=le(p+10);
            // Configuration uses signed int16, unlike live target coordinates.
            for(int i=0;i<3;i++)for(int j=0;j<4;j++)rect[i][j]=int16_t(le(p+12+8*i+2*j));
            return true;
        }
        return false;
    }
};
inline bool radarName(const char* name) {
    const char prefix[]="HLK-LD2450";
    if(strncmp(name,prefix,sizeof(prefix)-1))return false;
    const char* p=name+sizeof(prefix)-1;
    if(!*p)return true;
    if(*p!='_'&&*p!='-')return false;
    const size_t n=strlen(++p);
    return n>=4 && n<=12 && strspn(p,"0123456789ABCDEFabcdef")==n;
}
}
