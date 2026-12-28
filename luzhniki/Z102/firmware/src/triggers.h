#pragma once
#include <cstdint>
#include <cstring>

namespace trigger {
enum class Source : uint8_t { None, Qr, Sensor, Camera, All };

inline const char* name(Source s) {
    switch (s) {
        case Source::Qr:     return "qr";
        case Source::Sensor: return "sensor";
        case Source::Camera: return "camera";
        case Source::All:    return "all";
        default:             return "none";
    }
}
inline Source parse(const char* s) {
    if (s) {
        if (!strcmp(s,"qr")) return Source::Qr;
        if (!strcmp(s,"sensor")) return Source::Sensor;
        if (!strcmp(s,"camera")) return Source::Camera;
        if (!strcmp(s,"all")) return Source::All;
    }
    return Source::None;
}
struct Rule {
    Source mode = Source::Qr;
    uint32_t cooldown = 3000;
    bool valid() const {
        return mode >= Source::Qr && mode <= Source::All && cooldown>=1000 && cooldown<=60000;
    }
    uint32_t pack() const {
        return 0x54000000U | (uint32_t(mode)<<16) | cooldown;
    }
    bool load(uint32_t value) {
        Rule r{static_cast<Source>((value>>16)&255U), value&65535U};
        if ((value>>24)!=0x54 || !r.valid()) return false;
        *this=r;
        return true;
    }
    Source contact() const { return mode==Source::Camera ? Source::Camera : Source::Sensor; }
    bool accepts(Source input) const {
        return input>=Source::Qr && input<=Source::Camera && (mode==Source::All || mode==input);
    }
};

// Active low. Arm only after a stable open contact, including at startup.
// A blocked press is consumed. Holding a contact through a cooldown cannot retrigger.
struct Contact {
    static constexpr uint32_t press=60, release=350;
    bool started=false, raw=false, closed=false, armed=false;
    uint32_t since=0;
    bool sample(bool active, uint32_t now) {
        if (!started || active!=raw) {started=true;raw=active;since=now;}
        if (uint32_t(now-since) < (active?press:release)) return false;
        closed=active;
        if (!active) {armed=true;return false;}
        if (!armed) return false;
        armed=false;
        return true;
    }
};

// A visit belongs to the physical input only. QR/camera packets have no
// release edge and continue to use their existing one-shot command path.
struct Visit {
    static constexpr int32_t outageMs=1500;
    uint8_t previous=0;
    bool pending=false,showing=false,returning=false;
    void enter(){pending=true;}
    void leave(){pending=false;returning=returning||showing;}
    void update(bool occupied,int32_t frameAge=0){
        if(!occupied || frameAge<0 || frameAge>=outageMs)leave();
    }
    uint8_t choose(uint32_t random) const {
        if(previous<2||previous>4)return uint8_t(2+random%3);
        // All other slides remain equally likely. Never loop on a random draw.
        const uint8_t n=uint8_t(2+(random&1U));
        return uint8_t(n+(n>=previous));
    }
    void exhibited(uint8_t n){previous=n;pending=false;showing=true;returning=false;}
    void restored(){showing=returning=false;}
};

struct Gate {
    Rule rule{};
    Source last=Source::None;
    uint32_t count=0, lastAt=0;
    bool cooling=false;
    void tick(uint32_t now) {
        if (cooling && uint32_t(now-lastAt)>=rule.cooldown) cooling=false;
    }
    const char* reject(Source input, uint32_t now, bool blocked) {
        if (blocked) return "not_ready";
        if (!rule.accepts(input)) return "wrong_mode";
        tick(now);
        return cooling ? "cooldown" : nullptr;
    }
    void commit(Source input, uint32_t now) {
        last=input;
        ++count;
        lastAt=now;
        cooling=true;
    }
    static uint8_t next(uint8_t scene) {return uint8_t(scene%4+1);}
};
}
