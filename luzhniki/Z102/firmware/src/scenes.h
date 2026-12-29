#pragma once
#include <Arduino.h>
#include <Preferences.h>
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/queue.h"
#include "dmx.h"
#include "triggers.h"
#include "radar.h"
#include "ble_probe.h"
#include "driver/uart.h"
#include "driver/gpio.h"

// Protect all DMX edits including those made while a TLS connection is blocked.
// Never do socket I/O while holding this mutex.
namespace control {
using trigger::Source;
static constexpr gpio_num_t INPUT_PIN=GPIO_NUM_13;
static constexpr uart_port_t RX_PORT=UART_NUM_1;
static QueueHandle_t uartEvents=nullptr;
static constexpr unsigned eventDepth=16;
static bool initInput(){
    // One input, two consumers selected in software. Never drive this pin.
    // Install once on the same core, avoid remapping Ethernet pins via Serial1.
    uart_config_t c{};
    c.baud_rate=256000;
    c.data_bits=UART_DATA_8_BITS; c.parity=UART_PARITY_DISABLE;
    c.stop_bits=UART_STOP_BITS_1; c.flow_ctrl=UART_HW_FLOWCTRL_DISABLE;
    c.source_clk=UART_SCLK_DEFAULT;
    return gpio_reset_pin(INPUT_PIN)==ESP_OK &&
           gpio_set_direction(INPUT_PIN,GPIO_MODE_INPUT)==ESP_OK &&
           uart_driver_install(RX_PORT,1024,0,eventDepth,&uartEvents,0)==ESP_OK &&
           uart_param_config(RX_PORT,&c)==ESP_OK &&
           uart_set_pin(RX_PORT,UART_PIN_NO_CHANGE,INPUT_PIN,UART_PIN_NO_CHANGE,UART_PIN_NO_CHANGE)==ESP_OK &&
           gpio_set_pull_mode(INPUT_PIN,GPIO_PULLUP_ONLY)==ESP_OK;
}
struct Inputs {
    uint32_t rule=0;
    uint32_t useRadar=0;
    radar::Zone zone{};
};
static Inputs inputs;
static radar::Tracker tracker;
static radar::Links links;
static void drainEvents(){
    // Data still comes from uart_read_bytes. Never flush on an error.
    uart_event_t event{};
    for(unsigned i=0;i<eventDepth && xQueueReceive(uartEvents,&event,0)==pdTRUE;++i){
        switch(event.type){
            case UART_FRAME_ERR: case UART_PARITY_ERR: case UART_BREAK: links.wireError();break;
            case UART_FIFO_OVF: case UART_BUFFER_FULL: links.wireOverrun();break;
            default: break;
        }
    }
}
static radar::Trail trail;
static bool pulse=false;
static bool wasOccupied=false;
static SemaphoreHandle_t mutex=nullptr;
struct Lock {
    Lock(){xSemaphoreTake(mutex, portMAX_DELAY);}
    ~Lock(){xSemaphoreGive(mutex);}
    Lock(const Lock&)=delete;
    Lock& operator=(const Lock&)=delete;
};
static Light light{1,0,128,128};
static Alignment alignment{};
static trigger::Visit visit;
static trigger::Gate events;
static trigger::Contact contact;
static bool dirty=false, paused=true, changed=false, active=false;
static uint32_t saveAt=0;

// RAM only. The presence task services this deadline even with no WSS, HTTP or radar frames.
struct WhiteTest {
    static constexpr uint32_t duration=120000;
    Light output{};
    uint32_t started=0;
    bool running=false, stopping=false;
    bool expired(uint32_t now)const{return uint32_t(now-started)>=duration;}
    unsigned seconds(uint32_t now)const{
        if(!running)return 0;
        // Keep the interlock until the normal frame has actually gone out.
        if(stopping||expired(now))return 1;
        return (duration-uint32_t(now-started)+999)/1000;
    }
};
static WhiteTest white;
static bool whiteActive(){Lock hold;return white.running;}
static const char* stopWhiteLocked(){
    if(!white.running)return nullptr;
    white.stopping=true;
    Light idle=light;
    idle.scene=1;
    if(!dmxApply(idle,alignment))return "no_dmx";
    light=idle;
    white={};
    visit.leave();
    visit.restored();
    changed=true;
    return nullptr;
}
static const char* whiteCommand(const char* action,Light output={}){
    Lock hold;
    if(!strcmp(action,"stop"))return stopWhiteLocked();
    if(!active||paused||white.stopping)return "not_ready";
    const bool start=!strcmp(action,"start");
    if(!start && strcmp(action,"adjust"))return "invalid";
    if(output.scene!=1 || (start&&!output.dimmer))return "limits";
    const uint32_t now=millis();
    if(start==white.running || (!start&&white.expired(now)))return "not_ready";
    if(start){
        white.started=now;
        white.running=true;
        visit.leave();
        visit.restored();
    }
    white.output=output;
    if(!dmxApply(output,alignment,true)){
        // A lost UART receipt can mean the test frame was already emitted.
        stopWhiteLocked();
        return "no_dmx";
    }
    changed=true;
    return nullptr;
}

struct Snapshot {
    Light light;
    Alignment angles;
    trigger::Rule rule;
    uint32_t count;
    Source last;
    bool closed, enabled;
    Inputs settings;
    radar::Tracker radarState;
    bool online;
    uint32_t captured;
    radar::LinkStatus link;
    unsigned whiteSec;
};
static Snapshot snapshot(bool reported=false, radar::Trail* history=nullptr) {
    Lock hold;
    if(reported)changed=false;
    const uint32_t now=millis();
    const auto link=links.status(now);
    bool online=inputs.useRadar && link.source!=radar::Path::None && tracker.online(now);
    if(history)*history=trail;
    return {white.running?white.output:light,alignment,events.rule,events.count,events.last,inputs.useRadar?(online&&tracker.occupied()):contact.closed,
            active,inputs,tracker,online,now,link,white.seconds(now)};
}
static bool newStatus(){Lock hold;return changed;}
static void resetInput(){
    visit.leave();
    contact={};pulse=false;wasOccupied=false;
    tracker.reset(inputs.zone);
    links={};
    reserve::reset();
    reserve::demand(inputs.useRadar && !paused);
    trail.clear();
    uart_flush_input(RX_PORT);
    xQueueReset(uartEvents);
}
static void pause(bool value){Lock hold;paused=value;resetInput();}

// Called with the scene lock held. Commit only after the UART accepts the new frame.
static const char* apply(const Light& next,const Alignment* angles=nullptr,bool transient=false) {
    if(white.running)return "not_ready";
    const Alignment& desired=angles?*angles:alignment;
    if(!desired.valid())return "limits";
    if(!dmxApply(next,desired))return "no_dmx";
    if(memcmp(&desired,&alignment,sizeof alignment)){
        Preferences n;
        bool saved=false;
        if(n.begin("omz102",false)){
            saved=n.putBytes("gobo14",&desired,sizeof desired)==sizeof desired;
            n.end();
        }
        if(!saved){
            dmxApply(light,alignment);
            return "storage";
        }
        alignment=desired;
        changed=true;
    }
    if(memcmp(&light,&next,sizeof light)) {
        light=next;
        if(active && !transient) {
            if(!dirty)saveAt=millis()+60000;
            dirty=true;
        }
        changed=true;
    }
    return nullptr;
}
// Called after consuming BOTH transports. A single missing UART report cannot
// cause a return to the idle slide during Bluetooth takeover.
static void serviceVisit(Source source,bool occupied,int32_t age,uint32_t now) {
    if(white.running){
        if(white.stopping || white.expired(now))stopWhiteLocked();
        return;
    }
    visit.update(occupied,age);
    if(paused)return;
    if(visit.returning){
        Light idle=light;
        idle.scene=1;
        if(light.scene!=1 && apply(idle,nullptr,true))return;
        visit.restored();
    }
    if(!visit.pending || (inputs.useRadar&&!tracker.hitConfirmed()) || age>=int32_t(radar::Tracker::timeoutMs) ||
       events.reject(source,now,false))return;
    Light next=light;
    next.scene=visit.choose(esp_random());
    if(apply(next,nullptr,true))return;
    visit.exhibited(next.scene);
    events.commit(source,millis());
    changed=true;
}
static const char* triggerLocked(Source source) {
    if(auto error=events.reject(source,millis(),paused||white.running))return error;
    Light next=light;
    next.scene=source==Source::Sensor?visit.choose(esp_random()):trigger::Gate::next(next.scene);
    if(auto error=apply(next))return error;
    if(source==Source::Sensor)visit.previous=next.scene;
    events.commit(source,millis());
    changed=true;
    return nullptr;
}
static const char* fire(Source source) {
    Lock hold;
    return source==Source::Sensor?triggerLocked(source):"unsupported";
}

static const char* setRule(trigger::Rule value, const Inputs* replacement=nullptr) {
    if(!value.valid() || value.mode!=Source::Sensor)return "limits";
    Lock hold;
    if(paused||white.running)return "not_ready";
    Inputs next=replacement?*replacement:inputs;
    if(next.useRadar>1 || !next.zone.valid())return "limits";
    next.rule=value.pack();
    if(memcmp(&inputs,&next,sizeof next)){
        Preferences n;
        if(!n.begin("omz102",false))return "storage";
        bool saved=n.putBytes("inputs5",&next,sizeof next)==sizeof next;
        n.end();
        if(!saved)return "storage";
        inputs=next;
        resetInput(); // No event until the passage has cleared.
        events.rule=value;
        if(value.accepts(Source::Sensor) && light.scene!=1)visit.returning=true;
        changed=true;
    }
    return nullptr;
}

static void flush(bool force=false) {
    Lock hold;
    if(!dirty||(!force && int32_t(millis()-saveAt)<0))return;
    Preferences n;
    if(n.begin("omz102",false)){
        Light saved=light;
        if(events.rule.accepts(Source::Sensor))saved.scene=1;
        if(n.putBytes("light",&saved,sizeof saved)==sizeof saved)dirty=false;
        n.end();
    }
    saveAt=millis()+60000;
}

// Standalone enable is independent of the WSS endpoint and requires local operator access.
static bool local(bool enable) {
    Lock hold;
    if(paused)return false;
    Preferences n;
    if(!n.begin("omz102",false))return false;
    bool saved=n.putBool("local",enable)>0;
    n.end();
    if(saved)paused=true;
    return saved;
}
// Bench-only pulse goes through the same contact filter. Never drives GPIO13.
static uint32_t pulseStart=0;
static bool benchPulse() {
    Lock hold;
    if(active || inputs.useRadar || paused || pulse || !contact.armed || contact.raw)return false;
    pulseStart=millis();
    pulse=true;
    return true;
}
static void consume(const uint8_t* data,int n,uint32_t now,radar::Path path=radar::Path::Wire){
    trail.expire(now);
    for(int i=0;i<n;++i) {
        const auto before=tracker.frames();
        const bool fire=links.feed(path,data[i],now,tracker);
        if(tracker.frames()!=before)trail.capture(tracker,now);
        if(fire && !paused && !white.running && events.rule.accepts(Source::Sensor))visit.enter();
    }
    bool occupied=tracker.online(now)&&tracker.occupied()&&links.status(now).source!=radar::Path::None;
    if(occupied!=wasOccupied)changed=true;
    wasOccupied=occupied;
}
static bool benchFrame(const uint8_t* frame){
    Lock hold;
    if(active || paused || !inputs.useRadar || reserve::enabled())return false;
    const uint32_t now=millis();
    consume(frame,30,now);
    serviceVisit(Source::Sensor,tracker.occupied(),tracker.frameAge(now),now);
    return true;
}
static void sensorTask(void*) {
    for(;;) {
        {
            Lock hold;
            const uint32_t now=millis();
            events.tick(now);
            uint8_t bytes[256];
            drainEvents();
            const int n=uart_read_bytes(RX_PORT,bytes,sizeof bytes,0);
            if(inputs.useRadar){
                if(n<0)links.wireError();
                consume(bytes,n,now);
                if(reserve::enabled() && !paused){
                    radar::Batch batch;
                    reserve::drain(batch,now);
                    if(batch.discontinuity)links.disconnectBle(tracker);
                    if(batch.size){
                        const auto prev=links.status(now).bleFrames;
                        consume(batch.bytes,batch.size,now,radar::Path::Ble);
                        if(links.status(now).bleFrames!=prev)reserve::received(now);
                    }
                }
                serviceVisit(Source::Sensor,tracker.occupied(),tracker.frameAge(now),now);
            } else {
                bool before=contact.closed;
                if(pulse && uint32_t(now-pulseStart)>=200) pulse=false;
                const bool edge=contact.sample(pulse || !gpio_get_level(INPUT_PIN),now);
                if(contact.closed!=before)changed=true;
                const Source source=events.rule.contact();
                if(edge && !paused && !white.running && events.rule.accepts(source)) {
                    if(source==Source::Sensor)visit.enter();
                    else triggerLocked(source);
                }
                serviceVisit(source,contact.closed,0,now);
            }
        }
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}
static bool start(bool configured, bool trial) {
    mutex=xSemaphoreCreateMutex();
    if(!mutex)return false;
    active=configured;
    Preferences n;
    if(n.begin("omz102",true)) {
        Alignment storedAngles{};
        // Preserve the v11-v13 four-byte blob for automatic rollback.
        if(n.getBytes("gobo14",&storedAngles,sizeof storedAngles)==sizeof storedAngles &&
           storedAngles.valid())alignment=storedAngles;
        else {
            storedAngles={};
            if(n.getBytes("angles11",storedAngles.slot,4)==4 && storedAngles.valid())
                alignment=storedAngles;
        }
        Inputs stored{};
        if(n.getBytes("inputs5",&stored,sizeof stored)==sizeof stored && stored.useRadar<=1 &&
           stored.zone.valid() && events.rule.load(stored.rule))inputs=stored;
        else events.rule.load(n.getUInt("rule",0));
        active=active||n.getBool("local",false);
        if(active) {
            Light saved{};
            if(n.getBytes("light",&saved,sizeof saved)==sizeof saved && saved.scene>=1 && saved.scene<=4)
                light=saved;
            else light={1,180,128,128};
        }
        n.end();
    } else if(active)light={1,180,128,128};
    events.rule.mode=Source::Sensor; // Migrate old QR/all modes in RAM only.
    light.scene=1;
    inputs.rule=events.rule.pack();
    if(!initInput())return false;
    paused=trial;
    resetInput();
    if(!dmxBegin(light,alignment))return false;
    return xTaskCreate(sensorTask,"presence",4096,nullptr,2,nullptr)==pdPASS;
}
}
