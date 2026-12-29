#define DMX_HOST_TEST
#include "../firmware/src/dmx.cpp"
#include <cassert>
#include <cstring>
#include <cstdio>

int main() {
    constexpr uint8_t gobo[] = {17, 31, 45, 59};
    DmxFrame frame;
    Alignment angles{};
    static_assert(sizeof(frame.slot) == 33, "Start code plus 32 DMX slots");
    for(unsigned a=0;a<=360;++a){
        for(unsigned i=0;i<4;i++){
            assert(angles.set(i,a)==(a%3==0));
            if(a%3==0)assert(angles.angleDeg(i)==a);
        }
    }
    assert(!angles.set(4,90)&&!angles.set(0,361));
    angles.slot[2]=121;
    assert(!encodeFrame({3,180,90,90},angles,frame));
    angles={{0,30,60,120}};
    for (unsigned n = 0; n <= 255; ++n) {
        std::memset(&frame,255,sizeof(frame));
        bool valid=encodeFrame({static_cast<uint8_t>(n),210,77,120},angles,frame);
        assert(valid==(n>=1 && n<=4));
        if(!valid)continue;
        uint8_t expected[33]={0,210,0,0,0,0,gobo[n-1],angles.slot[n-1],0,0,0,77,120,0,0};
        assert(std::memcmp(expected,frame.slot,sizeof(expected))==0);
    }
    for(unsigned n=1;n<=4;++n)for(unsigned c=0;c<=255;++c){
        Alignment wheel=angles;
        wheel.color[n-1]=uint8_t(c);
        assert(encodeFrame({uint8_t(n),210,77,120},wheel,frame)==(c<=5));
        if(c<=5){
            assert(frame.slot[4]==(c?8*c+3:0) && frame.slot[4]<48 && frame.slot[5]==0);
            assert(frame.slot[6]==gobo[n-1]&&frame.slot[7]==wheel.slot[n-1]&&frame.slot[14]==0);
            assert(encodeFrame({uint8_t(n),32,31,209},wheel,frame,true));
            uint8_t white[33]={0,32,0,0,0,0,0,0,0,0,0,31,209};
            assert(std::memcmp(white,frame.slot,sizeof(white))==0);
        }
    }
    puts("PASS E2 STANDARD: all 24 fixed filter / gobo combinations, reject 6..255, angles, optics, no reset");
}
