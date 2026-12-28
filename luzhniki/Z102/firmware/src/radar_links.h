#pragma once
#include "radar.h"
#include "ld_read.h"

namespace radar {
enum class Path { None, Wire, Ble };
inline const char* name(Path path){
    return path==Path::Wire ? "uart" : path==Path::Ble ? "ble" : "none";
}
inline bool exactPeer(const char* peer) {
    // An unqualified HLK-LD2450 must never become the reserve by proximity.
    return peer && ldread::radarName(peer) && strlen(peer)>strlen("HLK-LD2450");
}

struct LinkStatus {
    Path source;
    int32_t wireAge,bleAge;
    uint32_t wireFrames,bleFrames,switches;
};

// The two paths report the same physical scene. A standby packet is never
// replayed. Only the chosen stream is allowed to advance the single event gate.
class Links {
    struct Stream {
        Framer decoder;
        uint32_t frames=0,last=0,stableSince=0;
        bool seen=false;
        int32_t age(uint32_t now) const {return seen?Tracker::age(now,last):-1;}
        bool fresh(uint32_t now) const {return seen && uint32_t(now-last)<500;}
        void record(uint32_t now){
            if(!seen || uint32_t(now-last)>250)stableSince=now;
            last=now;seen=true;++frames;
        }
    };
    Stream wire_,ble_;
    uint32_t switches_=0;
    Path selected_=Path::None;
public:
    LinkStatus status(uint32_t now)const {
        bool live=selected_==Path::Wire?wire_.fresh(now):selected_==Path::Ble && ble_.fresh(now);
        return {live?selected_:Path::None,wire_.age(now),ble_.age(now),wire_.frames,ble_.frames,switches_};
    }
    void disconnectBle(Tracker& tracker){
        ble_.decoder=Framer{};
        ble_.seen=false;
        if(selected_==Path::Ble)tracker.breakStream();
    }
    bool feed(Path path,uint8_t byte,uint32_t now,Tracker& tracker){
        Stream& s=path==Path::Wire?wire_:ble_;
        auto state=s.decoder.push(byte,now);
        if(state==Framer::Broken && selected_==path)tracker.damaged();
        if(state!=Framer::Ready)return false;
        s.record(now);
        if(path!=selected_){
            if(path==Path::Ble && selected_!=Path::Ble && wire_.fresh(now))return false;
            // Do not jump back on a single good packet from a flapping cable.
            if(path==Path::Wire && selected_==Path::Ble && ble_.fresh(now) &&
               uint32_t(now-wire_.stableSince)<1000)return false;
            if(selected_!=Path::None){
                tracker.breakStream();
                ++switches_;
            }
            selected_=path;
        }
        return tracker.accept(s.decoder,now);
    }
};

// Bounded hand-off from the NimBLE host to the sensor task. Keep fragments
// within one connection only, never dispatch old notifications after a stall.
struct Batch {
    uint8_t bytes[192]{};
    unsigned size=0;
    uint32_t first=0;
    bool discontinuity=false;
    void drop(){size=0;discontinuity=true;}
    void push(const uint8_t* src,size_t len,uint32_t now){
        if(!len)return;
        if(size && uint32_t(now-first)>200)drop();
        if(len>sizeof(bytes)-size){drop();return;}
        if(!size)first=now;
        memcpy(bytes+size,src,len);
        size+=static_cast<unsigned>(len);
    }
    void take(Batch& out,uint32_t now){
        if(size && int32_t(now-first)>200)drop();
        out.size=size;
        out.discontinuity=discontinuity;
        if(size)memcpy(out.bytes,bytes,size);
        size=0;discontinuity=false;
    }
};
}
