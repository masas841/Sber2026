#include "../firmware/src/triggers.h"
#include <cassert>
#include <cstdio>

int main() {
    using namespace trigger;
    // Startup while occupied cannot change the image. Bounce and sustained occupancy.
    Contact c;
    assert(!c.sample(true,0) && !c.sample(true,1000) && c.closed);
    assert(!c.sample(false,1100) && !c.sample(false,1449) && c.closed);
    assert(!c.sample(false,1450) && c.armed && !c.closed);
    assert(!c.sample(true,1500) && !c.sample(true,1559));
    assert(!c.sample(false,1560) && !c.sample(true,1570));
    assert(c.sample(true,1630));
    assert(!c.sample(true,9000) && !c.sample(false,9100));
    assert(!c.sample(true,9120) && !c.sample(true,9310));
    assert(!c.sample(false,9400) && !c.sample(false,9750));
    assert(!c.sample(true,10000) && c.sample(true,10060));
    c={};
    assert(!c.sample(false,0xffffff00U) && !c.sample(false,100));
    assert(!c.sample(true,200) && c.sample(true,260));
    assert(parse("other")==Source::None && parse(nullptr)==Source::None);
    for (unsigned m=1;m<=4;++m) {
        Rule r{static_cast<Source>(m),60000};
        assert(r.valid() && parse(name(r.mode))==r.mode);
        Rule x; assert(x.load(r.pack()) && x.pack()==r.pack());
        assert(!x.load(0x54ff0bb8U) && !x.load(0x5401000fU) && !x.load(0xff010bb8U));
        assert(r.contact()==(m==3?Source::Camera:Source::Sensor));
        for(unsigned v=0;v<=4;++v) {
            assert(r.accepts(static_cast<Source>(v)) == (v>0 && v<4 && (m==4||m==v)));
        }
    }
    Gate g;
    assert(!strcmp(g.reject(Source::Sensor,0,false),"wrong_mode"));
    assert(!strcmp(g.reject(Source::Qr,0,true),"not_ready"));
    assert(!g.reject(Source::Qr,0,false));
    g.commit(Source::Qr,0xffffff00U);
    g.rule.mode=Source::All;
    assert(!strcmp(g.reject(Source::Camera,2743,false),"cooldown"));
    assert(!g.reject(Source::Camera,2744,false));
    g.commit(Source::Camera,2744);
    assert(g.last==Source::Camera && g.count==2);
    assert(!strcmp(g.reject(Source::Sensor,2777,false),"cooldown"));
    for (unsigned scene=1; scene<=4; ++scene)
        assert(Gate::next(uint8_t(scene))==(scene==4?1:scene+1));
    puts("PASS contact debounce / release / boot / modes / cooldown / timer wrap / NVS encoding");
}
