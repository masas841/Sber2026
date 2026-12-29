#include "../firmware/src/status_report.h"
#include "../firmware/src/network_stats.h"
#include <cassert>
#include <cstdio>
#include <cstring>

int main(){
    local::StatusReport report;
    radar::Trail history;
    radar::Tracker tracker;
    const int size=sizeof report.json;
    assert(report.finish(-1,history,0)<0 && report.finish(size,history,0)<0);
    assert(report.finish(size-4,history,0)==size-1);
    assert(!strcmp(report.json+size-4,"]}}"));
    // Conservative prefix budget with three maximum-width coordinates.
    const int prefix=2000;
    uint8_t bytes[30]={0xaa,0xff,3,0};
    bytes[28]=0x55;bytes[29]=0xcc;
    for(int i=4;i<=20;i+=8){
        bytes[i]=bytes[i+2]=0x70;
        bytes[i+1]=0x17;bytes[i+3]=0x97;bytes[i+6]=1;
    }
    for(unsigned i=0;i<48;++i){
        for(auto b:bytes)tracker.feed(b,i*50);
        history.capture(tracker,i*50);
        const int n=report.finish(prefix,history,i*50);
        assert(n>prefix+3 && n<size && !strcmp(report.json+n-3,"]}}"));
        assert(!strcmp(report.json+n-3-strlen("[0,-6000,6000,-6000,6000,-6000,6000]"),
                      "[0,-6000,6000,-6000,6000,-6000,6000]]}}"));
    }
    int total=report.finish(prefix,history,2999);
    assert(total>prefix+1800 && total<size);
    assert(report.finish(prefix+size-total-1,history,2999)==size-1);
    assert(report.finish(prefix+size-total,history,2999)<0);
    assert(report.finish(prefix,history,5349)>prefix+3);
    assert(report.finish(prefix,history,5350)==prefix+3);
    NetworkStats stats;
    stats.ended(false,"hello");
    assert(stats.failures==1 && stats.drops==0 && stats.welcomeAge(false,10)==-1);
    stats.welcomeAt=0xfffffff0;
    assert(stats.welcomeAge(true,32)==48);
    stats.ended(true,"heartbeat_timeout");
    assert(stats.failures==1 && stats.drops==1 && !strcmp(stats.lastError.load(),"heartbeat_timeout"));
    std::puts("PASS /api/state 0..48 rows, 3 targets, exact fit, truncation, expiry, WSS counters");
}
