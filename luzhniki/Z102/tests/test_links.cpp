#include "../firmware/src/radar_links.h"
#include <cassert>
#include <initializer_list>
#include <cstdio>
using namespace radar;

struct Frame {
    uint8_t bytes[30]={0xaa,0xff,0x03,0};
    Frame(bool person=false){
        bytes[28]=0x55;bytes[29]=0xcc;
        if(person){bytes[6]=0xe8;bytes[7]=0x83;bytes[10]=0x40;bytes[11]=1;}
    }
};
struct Bench {
    Links links;
    Tracker tracker;
    int hits=0;
    void send(Path path,uint32_t now,Frame f,int start=0,int end=30){
        for(int i=start;i<end;i++)
            if(links.feed(path,f.bytes[i],now,tracker))++hits;
    }
    void both(uint32_t t, bool person=false){send(Path::Wire,t,person);send(Path::Ble,t,person);}
};
int main(){
    assert(exactPeer("HLK-LD2450_9CA4")&&exactPeer("HLK-LD2450-9876"));
    assert(!exactPeer("HLK-LD2450")&&!exactPeer("HLK-LD2450_123")&&!exactPeer(nullptr));
    assert(!exactPeer("HLK-LD2450_0123456789ABC")&&!exactPeer("HLK-LD2450_11XX"));
    for(uint32_t start:{0U,0xffffff00U}){
        Bench b;
        for(unsigned t=0;t<=500;t+=100)b.both(start+t);
        assert(b.tracker.armed() && b.tracker.frames()==6);
        b.both(start+600,true);
        assert(!b.hits);
        b.both(start+700,true);
        assert(b.hits==1);
        for(unsigned t=800;t<1200;t+=100)b.send(Path::Ble,start+t,true);
        assert(b.links.status(start+1199).source==Path::Wire);
        Frame broken(true);broken.bytes[29]=0;
        b.send(Path::Wire,start+1199,broken);
        b.send(Path::Ble,start+1200,true);
        auto s=b.links.status(start+1200);
        assert(s.source==Path::Ble && s.wireAge==500 && s.bleAge==0 && s.switches==1);
        assert(s.wireFrames==8 && s.bleFrames==13 && b.hits==1);
        assert(s.uart.bytes==9*30 && s.uart.broken==1 && !s.uart.gaps);
        for(unsigned t=1300;t<=1800;t+=100)b.send(Path::Ble,start+t,true);
        assert(b.hits==1 && !b.tracker.armed());
        for(unsigned t=1900;t<=2400;t+=100)b.send(Path::Ble,start+t,false);
        assert(b.tracker.armed());
        b.send(Path::Wire,start+2500,false);
        auto stats=b.links.status(start+2500).uart;
        assert(stats.gaps==1 && stats.maxGapMs==1800 && stats.bytes==300);
        for(unsigned t=2500;t<=2800;t+=100)b.send(Path::Ble,start+t,true);
        assert(b.links.status(start+2800).source==Path::Ble && b.hits==2);
        // One isolated UART report must not count towards the stable second.
        for(unsigned t=2900;t<3900;t+=100)b.both(start+t,true);
        assert(b.links.status(start+3899).source==Path::Ble);
        b.both(start+3900,true);
        assert(b.links.status(start+3900).source==Path::Wire);
        assert(b.links.status(start+3900).switches==2);
        for(unsigned t=4000;t<=4600;t+=100)b.both(start+t,true);
        assert(b.hits==2);
        for(unsigned t=4700;t<=5200;t+=100)b.both(start+t);
        b.both(start+5300,true);b.both(start+5400,true);
        assert(b.hits==3 && b.links.status(start+5900).source==Path::None);
        b.send(Path::Ble,start+6000,true);b.send(Path::Ble,start+6100,true);
        assert(b.hits==3);
        b.links.disconnectBle(b.tracker);
        assert(b.links.status(start+6101).source==Path::None);
        b.send(Path::Wire,start+6200,true);b.send(Path::Wire,start+6300,true);
        assert(b.hits==3 && b.links.status(start+6300).source==Path::Wire);
    }
    for(int cut=1;cut<30;++cut){
        Bench b;
        b.send(Path::Wire,0,true,0,cut);
        b.send(Path::Ble,0,true,cut);
        assert(!b.tracker.frames());
        b.send(Path::Ble,20,false,0,cut);
        b.send(Path::Ble,80,false,cut);
        assert(b.tracker.frames()==1);
        b.send(Path::Ble,100,true,0,cut);
        b.links.disconnectBle(b.tracker);
        b.send(Path::Ble,110,true,cut);
        assert(b.tracker.frames()==1);
    }
    Bench cold;
    for(unsigned t=0;t<=600;t+=100)cold.send(Path::Ble,t,false);
    cold.send(Path::Ble,700,true);cold.send(Path::Ble,800,true);
    assert(cold.hits==1 && cold.links.status(800).source==Path::Ble);
    Batch pipe,out;Frame f;
    pipe.push(f.bytes,20,90);pipe.push(f.bytes+20,10,99);
    pipe.take(out,102);assert(!out.discontinuity && out.size==30 && !memcmp(out.bytes,f.bytes,30));
    pipe.push(f.bytes,30,110);pipe.take(out,311);assert(!out.size&&out.discontinuity);
    for(int i=0;i<7;i++)pipe.push(f.bytes,30,410);
    pipe.take(out,412);assert(out.discontinuity&&!out.size);
    puts("PASS UART + BLE: fragments, parallel feeds, occupancy, 500 ms loss, 1 s recovery, disconnect, cold start, stale/overflow, rollover, names");
}
