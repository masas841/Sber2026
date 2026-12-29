#pragma once
#include <stdint.h>

struct Light {
    uint8_t scene, dimmer, zoom, focus;
};

// Independent of the historic four-byte Light preference. Values are CH7 steps.
struct Alignment {
    uint8_t slot[4]{};
    uint8_t color[4]{}; // CH4 fixed filters. 0 = open white, 1..5 = wheel position.
    bool valid() const {
        for(auto filter:color)if(filter>5)return false;
        for(auto step:slot)if(step>120)return false;
        return true;
    }
    unsigned angleDeg(unsigned index) const {return 3U*slot[index];}
    bool set(unsigned index, unsigned degrees) {
        if(index>=4 || degrees>360 || degrees%3)return false;
        slot[index]=uint8_t(degrees/3);
        return true;
    }
};
static_assert(sizeof(Light)==4 && sizeof(Alignment)==8,"NVS layout");
// Call once during setup. Scenes are numbered 1..4.
bool dmxBegin(Light value, const Alignment& alignment);
// True only after the UART has sent the requested frame. No fixture feedback.
bool dmxApply(Light value, const Alignment& alignment, bool white=false);
uint32_t dmxFrames();
