#include "../firmware/src/radar.h"
#include <cassert>
#include <climits>
#include <cstdio>
#include <cstring>

namespace {
using radar::Tracker;
using radar::Zone;

// Hi-Link LD2450 serial protocol v1.03, section 2.3.
constexpr uint8_t sample[] = {
    0xaa,0xff,0x03,0x00, 0x0e,0x03,0xb1,0x86,0x10,0x00,0x40,0x01,
    0,0,0,0,0,0,0,0, 0,0,0,0,0,0,0,0, 0x55,0xcc
};
static_assert(sizeof(sample) == 30);

struct Frame {
    uint8_t bytes[30] = {0xaa,0xff,0x03,0x00};
    Frame() { bytes[28] = 0x55; bytes[29] = 0xcc; }

    static void put(uint8_t* out, int raw) {
        out[0] = static_cast<uint8_t>(raw & 255);
        out[1] = static_cast<uint8_t>(raw >> 8);
    }

    static int encode(int n) { return n < 0 ? -n : n + 32768; }

    void set(unsigned slot, int x, int y, int speed = 0, int resolution = 320) {
        assert(slot < 3);
        auto p = bytes + 4 + 8 * slot;
        put(p, encode(x));
        put(p + 2, encode(y));
        put(p + 4, encode(speed));
        put(p + 6, resolution);
    }

    bool send(Tracker& tracker, uint32_t now) const {
        for (unsigned i = 0; i < 29; ++i) assert(!tracker.feed(bytes[i], now));
        return tracker.feed(bytes[29], now);
    }
};

void clear(Tracker& tracker, uint32_t start) {
    for (uint32_t t = 0; t <= 500; t += 100) assert(!Frame{}.send(tracker, start + t));
    assert(tracker.armed() && !tracker.occupied());
}

void bounds() {
    static_assert(Zone{}.valid());
    static_assert(Zone{-6000, 6000, 0, 6000}.valid());
    static_assert(Zone{5900, 6000, 5900, 6000}.valid());
    static_assert(!Zone{-6001, 0, 0, 6000}.valid());
    static_assert(!Zone{-6000, 6001, 0, 6000}.valid());
    static_assert(!Zone{-50, 50, -1, 6000}.valid());
    static_assert(!Zone{-50, 50, 1, 6001}.valid());
    static_assert(!Zone{-50, 49, 0, 100}.valid());
    static_assert(!Zone{-50, 50, 0, 99}.valid());
    static_assert(!Zone{INT_MAX, INT_MIN, 0, 100}.valid());
    static_assert(!Zone{-750, 750, INT_MAX, INT_MIN}.valid());
    Tracker tracker;
    tracker.reset({0, 10, 0, 200});
    for (uint32_t t = 0; t <= 1000; t += 100) assert(!Frame{}.send(tracker, t));
    assert(!tracker.armed());
}

void protocol() {
    Tracker tr;
    assert(!tr.armed() && !tr.occupied() && !tr.online(0) && tr.frames() == 0);
    for (const auto b : sample) assert(!tr.feed(b, 0));
    const auto t = tr.target(0);
    assert(t.valid && t.x == -782 && t.y == 1713 && t.speed == -16);
    assert(!tr.target(1).valid && !tr.target(2).valid);
    assert(!tr.target(-1).valid && !tr.target(3).valid && tr.frames() == 1);
    assert(tr.online(0) && tr.online(499) && !tr.online(500));
    Frame f;
    f.set(0, 0, 900, 0);
    f.set(1, 1000, -250, -35);
    f.set(2, 300, 450, 257);
    assert(!f.send(tr, 1000));
    assert(tr.target(0).valid && tr.target(0).speed == 0 && tr.target(0).x == 0);
    assert(!tr.target(1).valid && tr.target(1).y == -250 && tr.target(1).speed == -35);
    assert(tr.target(2).valid && tr.target(2).x == 300 && tr.target(2).speed == 257);
    f.set(0, 0, 0);
    f.set(1, 6001, 250);
    f.set(2, 300, 450, 20, 0);
    for (uint32_t ms = 1100; ms <= 2100; ms += 100) assert(!f.send(tr, ms));
    assert(!tr.armed() && !tr.target(0).valid && !tr.target(1).valid && !tr.target(2).valid);
}

void lifecycle() {
    Tracker tr;
    Frame visitor, boundary, second, empty;
    visitor.set(2, -750, 500);
    boundary.set(0, 900, 2150);
    second.set(0, 750, 2000, -118);
    for (uint32_t t = 0; t < 900; t += 100) assert(!visitor.send(tr, t));
    assert(tr.occupied() && !tr.armed());
    clear(tr, 900);
    assert(!visitor.send(tr, 1500) && !empty.send(tr, 1600)); // one frame of noise
    assert(!visitor.send(tr, 1700) && visitor.send(tr, 1800));
    assert(tr.occupied() && !tr.armed());
    for (uint32_t t = 1900; t < 2900; t += 100) assert(!boundary.send(tr, t));
    assert(tr.occupied() && !tr.armed());
    for (uint32_t t = 2900; t < 3400; t += 100) assert(!empty.send(tr, t));
    assert(!second.send(tr, 3400) && !second.send(tr, 3500)); // no clear gap
    Frame outside;
    outside.set(0, 901, 1500);
    for (uint32_t t = 3600; t <= 4100; t += 100) assert(!outside.send(tr, t));
    assert(tr.armed() && !tr.occupied());
    assert(!second.send(tr, 4200) && second.send(tr, 4300));
    tr.reset({100, 300, 600, 700});
    assert(!tr.online(4300) && tr.frames() == 0 && !tr.target(0).valid);
    clear(tr, 4400);
    Frame group;
    group.set(0, 800, 1200);
    group.set(1, 120, 690);
    group.set(2, 300, 600);
    assert(!group.send(tr, 5000) && group.send(tr, 5100));
    assert(!group.send(tr, 5200));
}

void streamGaps() {
    Frame person;
    person.set(1, -24, 1270);
    Tracker tr;
    clear(tr, 0);
    assert(!person.send(tr, 600));
    assert(!person.send(tr, 1100) && !person.send(tr, 1200)); // gap during confirmation
    assert(!tr.armed() && tr.occupied());
    clear(tr, 1300);
    assert(!person.send(tr, 1900) && person.send(tr, 2000));
    assert(!tr.online(2500));
    assert(!Frame{}.send(tr, 5000) && !person.send(tr, 5100) && !person.send(tr, 5200));
    assert(tr.occupied() && !tr.armed());
    assert(!Frame{}.send(tr, 5300) && !Frame{}.send(tr, 5900));
    assert(!tr.armed()); // no fabricated release over an outage
    clear(tr, 6000);
    assert(!person.send(tr, 6600) && person.send(tr, 6700));
    tr.reset({});
    constexpr uint32_t start = 0xffffff00U;
    clear(tr, start);
    assert(!person.send(tr, start + 600) && person.send(tr, start + 700));
    assert(tr.online(start + 1199) && !tr.online(start + 1200));
}

void framing() {
    Frame bad;
    bad.bytes[29] = 0;
    for (unsigned slice = 1; slice < 30; ++slice) {
        Tracker tr;
        assert(!tr.feed(0x55, 0) && !tr.feed(0xaa, 0));
        for (unsigned i = 0; i < slice; ++i) assert(!tr.feed(sample[i], 0));
        for (auto b : sample) assert(!tr.feed(b, 1));
        assert(tr.frames() == 1 && tr.target(0).x == -782);
        assert(!bad.send(tr, 100) && tr.frames() == 1);
    }
    Tracker tr;
    clear(tr, 0);
    Frame visitor;
    visitor.set(0, 0, 1000);
    assert(!visitor.send(tr, 600) && !bad.send(tr, 700));
    assert(!visitor.send(tr, 800) && visitor.send(tr, 900));
    tr.reset({});
    for (unsigned i = 0; i < 20; ++i) assert(!tr.feed(sample[i], 0));
    for (unsigned i = 20; i < 30; ++i) assert(!tr.feed(sample[i], 400));
    assert(tr.frames() == 0);
    for (unsigned i = 0; i < 1000; ++i) assert(!tr.feed(0xaa, i));
    for (auto b : sample) assert(!tr.feed(b, 1100));
    assert(tr.frames() == 1);
}
void trailTest(){
    Tracker tr;
    radar::Trail h;
    char out[2048]{};
    assert(h.write(out,sizeof out,0)==0 && tr.seenAge(0)<0 && tr.frameAge(0)<0);
    uint32_t t=UINT_MAX-100;
    Frame visitor;
    visitor.set(0,0,500,0);
    visitor.set(2,-4500,2800,-8);
    visitor.send(tr,t);
    h.capture(tr,t);
    assert(tr.targetFrames()==1 && tr.seenAge(t+250)==250);
    Frame{}.send(tr,t+200);
    h.capture(tr,t+200);
    assert(h.write(out,sizeof out,t+250)>0);
    assert(!strcmp(out,"[250,0,500,0,0,-4500,2800]"));
    assert(tr.online(t+250)&&tr.frameAge(t+250)==50&&!tr.target(0).valid);
    assert(!tr.online(t+800));
    Frame{}.send(tr,t+800);
    assert(tr.gaps()==1 && tr.targetFrames()==1 && tr.seenAge(t+800)==800);
    assert(h.write(out,4,t+2999)==-1 && h.write(out,sizeof out,t+2999)>0);
    assert(h.write(out,sizeof out,t+3000)==0);
    h.expire(t+3001);
    assert(h.write(out,sizeof out,t+30)==0);
    for(int i=0;i<3;i++)visitor.set(i,-6000,6000,-32767);
    for(unsigned i=0;i<70;i++){
        visitor.send(tr,5000+i*40);
        h.capture(tr,5000+i*40);
    }
    const int size=h.write(out,sizeof out,7900);
    assert(size>0 && size<2000 && !strncmp(out,"[2020,",6));
    assert(strstr(out,"[140,-6000,6000,-6000,6000,-6000,6000]"));
    assert(h.write(out,size,7900)<0);
    tr.reset({}); h.clear();
    assert(h.write(out,sizeof out,8000)==0 && !tr.targetFrames() && tr.gaps()==0);
    std::puts("PASS 3-second history / frame gaps / slot number / overflow / timestamp wrap");
}
} // namespace

int main() {
    bounds();
    protocol();
    lifecycle();
    streamGaps();
    framing();
    trailTest();
    std::puts("PASS LD2450: v1.03 vector / signs / 3 slots / framing / entry / hysteresis / rearm / link loss / time wrap");
}
