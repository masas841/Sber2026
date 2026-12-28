#pragma once

#include <cstdint>
#include <cstdio>
#include <cstddef>

namespace radar {
struct Zone {
    int xmin = -750, xmax = 750, ymin = 500, ymax = 2000;

    constexpr bool valid() const {
        return xmin >= -6000 && xmax <= 6000 && ymin >= 0 && ymax <= 6000 &&
               xmin < xmax && ymin < ymax && xmax - xmin >= 100 && ymax - ymin >= 100;
    }
};

struct Target {
    int x = 0, y = 0, speed = 0;
    bool valid = false;
};

// Hi-Link LD2450 reports only. This class never writes to the module.
// Keep independent reassembly state for UART and for fragmented BLE notifications.
class Framer {
    static constexpr unsigned length = 30;
    static constexpr uint8_t prefix[4] = {0xaa, 0xff, 0x03, 0x00};
    uint8_t data_[length]{};
    unsigned used_ = 0;
    uint32_t byteAt_ = 0;
    // Retain a possible next header even after a truncated report or dropped byte.
    void resync() {
        for (unsigned start = 1; start < length; ++start) {
            unsigned count = 0;
            while (count < 4 && start + count < length &&
                   data_[start + count] == prefix[count]) ++count;
            if (count != 4 && start + count != length) continue;
            used_ = length - start;
            for (unsigned i = 0; i < used_; ++i) data_[i] = data_[start + i];
            return;
        }
        used_ = 0;
    }

public:
    enum Status { Partial, Broken, Ready };
    const uint8_t* bytes() const { return data_; }
    Status push(uint8_t byte, uint32_t nowMs) {
        if (used_ && uint32_t(nowMs - byteAt_) > 250) used_ = 0;
        byteAt_ = nowMs;
        if (used_ < 4 && byte != prefix[used_]) {
            if (byte == prefix[0]) {
                data_[0] = byte;
                used_ = 1;
            } else {
                used_ = 0;
            }
            return Partial;
        }
        data_[used_++] = byte;
        if (used_ < length) return Partial;
        if (data_[28] != 0x55 || data_[29] != 0xcc) {
            resync();
            return Broken;
        }
        used_ = 0;
        return Ready;
    }
};

class Tracker {
public:
    static constexpr uint32_t timeoutMs = 500;
private:
    static constexpr uint32_t continuityMs = 250;
    static constexpr uint32_t clearMs = 500;
    static constexpr int marginMm = 150;

    Zone zone_{};
    Framer single_;
    Target targets_[3]{};
    uint32_t frames_ = 0, last_ = 0, clearSince_ = 0;
    uint32_t lastSeen_=0, targetFrames_=0, gaps_=0;
    bool seen_=false;
    bool received_ = false, armed_ = false, occupied_ = false;
    bool confirming_ = false, clearing_ = false;

    static int read16(const uint8_t* p) {
        return int(p[0]) | (int(p[1]) << 8);
    }

    // Sign and magnitude, bit 15 SET means positive. Both zeros decode to zero.
    static int quantity(const uint8_t* p) {
        const int raw = read16(p);
        return (raw & 0x8000) ? (raw & 0x7fff) : -raw;
    }

    bool inside(const Target& t, int margin) const {
        return t.x >= zone_.xmin - margin && t.x <= zone_.xmax + margin &&
               t.y >= zone_.ymin - margin && t.y <= zone_.ymax + margin;
    }

    void interruptEvidence() {
        confirming_ = false;
        clearing_ = false;
    }

    bool report(const uint8_t* data_, uint32_t now) {
        if (received_ && !online(now)) ++gaps_;
        ++frames_;
        received_ = true;
        last_ = now;
        bool hasTarget = false, hit = false, nearby = false, suspect = false;
        for (unsigned i = 0; i < 3; ++i) {
            const uint8_t* p = data_ + 4 + 8 * i;
            Target& t = targets_[i];
            t = {quantity(p), quantity(p + 2), quantity(p + 4), false};
            const int resolution = read16(p + 6);
            // Empty slots are eight 00 bytes. Do not treat corrupt slots as proof
            // of an empty passage. Zero radial velocity is a valid observation.
            if (!(read16(p) | read16(p + 2) | read16(p + 4) | resolution)) continue;
            t.valid = resolution > 0 && (t.x != 0 || t.y != 0) &&
                      t.x >= -6000 && t.x <= 6000 && t.y >= 0 && t.y <= 6000;
            if (!t.valid) {
                suspect = true;
                continue;
            }
            hasTarget = true;
            if (!zone_.valid()) continue;
            hit |= inside(t, 0);
            nearby |= inside(t, marginMm);
        }
        if (hasTarget) {
            ++targetFrames_;
            lastSeen_ = now;
            seen_ = true;
        }
        // Diagnostics do not participate in the trigger gate.
        if (!zone_.valid()) return false;
        if (hit) {
            clearing_ = false;
            if (!confirming_) {
                confirming_ = true;
                return false;
            }
            occupied_ = true;
            const bool edge = armed_;
            armed_ = false;
            return edge;
        }
        confirming_ = false;
        if (nearby || suspect) {
            clearing_ = false;
        } else if (!clearing_) {
            clearing_ = true;
            clearSince_ = now;
        } else if (uint32_t(now - clearSince_) >= clearMs) {
            occupied_ = false;
            armed_ = true;
        }
        return false;
    }

public:
    void reset(Zone zone) {
        *this = Tracker{};
        zone_ = zone;
    }

    // Never combine a partial entry or a release observed on two different links.
    void breakStream() {
        interruptEvidence();
        armed_ = false;
    }
    void damaged() { interruptEvidence(); }
    bool feed(uint8_t byte, uint32_t nowMs) {
        auto result = single_.push(byte, nowMs);
        if (result == Framer::Broken) damaged();
        return result == Framer::Ready && accept(single_, nowMs);
    }
    bool accept(const Framer& frame, uint32_t nowMs) {
        if (received_ && uint32_t(nowMs - last_) > continuityMs) {
            interruptEvidence();
            if (!online(nowMs)) {
                // A stream outage is not an exit, even if the first new frame is empty.
                armed_ = false;
            }
        }
        return report(frame.bytes(), nowMs);
    }

    bool online(uint32_t nowMs) const {
        return received_ && uint32_t(nowMs - last_) < timeoutMs;
    }
    int32_t frameAge(uint32_t now) const { return received_ ? age(now,last_) : -1; }
    int32_t seenAge(uint32_t now) const { return seen_ ? age(now,lastSeen_) : -1; }
    static int32_t age(uint32_t now,uint32_t at) {
        const auto dt=uint32_t(now-at);
        return dt>86400000U ? 86400000 : int32_t(dt);
    }
    uint32_t targetFrames() const { return targetFrames_; }
    uint32_t gaps() const { return gaps_; } // Recovered gaps of at least timeoutMs.
    bool occupied() const { return occupied_; }
    bool hitConfirmed() const { return occupied_ && confirming_; }
    bool armed() const { return armed_; }
    uint32_t frames() const { return frames_; }
    Target target(int index) const {
        return (index >= 0 && index < 3) ? targets_[index] : Target{};
    }
};
// Separate from Tracker: ordinary snapshots and the sensor task stay small.
// One row per complete frame. Empty slots are (0,0), never drawn or interpolated.
class Trail {
    struct Row { uint32_t at; int16_t xy[6]; };
    static constexpr unsigned capacity=48;
    Row rows_[capacity]{};
    unsigned next_=0, count_=0;
public:
    void clear() { next_=count_=0; }
    void expire(uint32_t now) {
        while(count_ && uint32_t(now-rows_[(next_+capacity-count_)%capacity].at)>=3000) --count_;
    }
    void capture(const Tracker& t,uint32_t now) {
        expire(now);
        Row row{};
        row.at=now;
        bool any=false;
        for(int i=0;i<3;i++){
            const auto v=t.target(i);
            if(!v.valid) continue;
            row.xy[2*i]=int16_t(v.x);
            row.xy[2*i+1]=int16_t(v.y);
            any=true;
        }
        if(!any)return;
        rows_[next_]=row;
        next_=(next_+1)%capacity;
        if(count_<capacity)++count_;
    }
    // Comma-separated rows [ageMs, x1, y1, x2, y2, x3, y3]. No network calls under the lock.
    int write(char* dst,size_t cap,uint32_t now) const {
        if(!cap)return -1;
        size_t used=0;
        dst[0]=0;
        for(unsigned i=count_;i>0;--i){
            const auto& row=rows_[(next_+capacity-i)%capacity];
            const unsigned dt=uint32_t(now-row.at);
            if(dt>=3000)continue;
            const auto p=row.xy;
            int n=snprintf(dst+used,cap-used,"%s[%u,%d,%d,%d,%d,%d,%d]",used?",":"",dt,
                           int(p[0]),int(p[1]),int(p[2]),int(p[3]),int(p[4]),int(p[5]));
            if(n<=0||size_t(n)>=cap-used)return -1;
            used+=size_t(n);
        }
        return int(used);
    }
};
} // namespace radar
