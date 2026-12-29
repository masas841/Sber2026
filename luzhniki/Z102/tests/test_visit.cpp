// Compile using tests/run_visit.py. Only board IO is substituted in this test.
#include <cstdint>
#include <cassert>
#include <cstring>
#include <map>
#include <vector>
#include <string>
#include <cstdio>
#define DMX_HOST_TEST
#include "../firmware/src/dmx.cpp"

static uint32_t clockNow=0,entropy=0;
uint32_t millis(){return clockNow;}
uint32_t esp_random(){return entropy++;}
using gpio_num_t=int;using uart_port_t=int;using SemaphoreHandle_t=void*;
using QueueHandle_t=void*;
enum {UART_DATA,UART_FRAME_ERR,UART_PARITY_ERR,UART_BREAK,UART_FIFO_OVF,UART_BUFFER_FULL,pdTRUE=1};
struct uart_event_t {int type;};
std::vector<int> uartQueue;
void xQueueReset(QueueHandle_t){uartQueue.clear();}
int xQueueReceive(QueueHandle_t,uart_event_t* e,int){
    if(uartQueue.empty())return 0;
    e->type=uartQueue.back();uartQueue.pop_back();return pdTRUE;
}
constexpr int GPIO_NUM_13=13,UART_NUM_1=1,UART_DATA_8_BITS=8,UART_PARITY_DISABLE=0,UART_STOP_BITS_1=1,
    UART_HW_FLOWCTRL_DISABLE=0,UART_SCLK_DEFAULT=0,ESP_OK=0,GPIO_MODE_INPUT=0,UART_PIN_NO_CHANGE=-1,
    GPIO_PULLUP_ONLY=0,portMAX_DELAY=500,pdPASS=1;
struct uart_config_t {int baud_rate,data_bits,parity,stop_bits,flow_ctrl,source_clk;};
int gpio_reset_pin(...){return 0;}int gpio_set_direction(...){return 0;}
int uart_driver_install(...){return 0;}int uart_param_config(...){return 0;}
int uart_set_pin(...){return 0;}int gpio_set_pull_mode(...){return 0;}
int uart_read_bytes(...){return 0;}int gpio_get_level(...){return 1;}
void uart_flush_input(...){}int pdMS_TO_TICKS(int v){return v;}void vTaskDelay(...){throw 1;}
int xTaskCreate(...){return 1;}void xSemaphoreTake(...){}void xSemaphoreGive(...){}
void* xSemaphoreCreateMutex(){return &clockNow;}
std::map<std::string,std::vector<uint8_t>> prefs;
static bool storageFail=false,dmxFail=false;
struct Preferences {
    bool begin(const char*,bool){return true;}void end(){}
    uint32_t getUInt(const char*,uint32_t n){return n;}bool getBool(const char*,bool b){return b;}
    size_t putBool(const char*,bool){return 1;}
    size_t putBytes(const char* k,const void* bytes,size_t n){
        if(storageFail)return 0;
        auto p=static_cast<const uint8_t*>(bytes);prefs[k]={p,p+n};return n;
    }
    size_t getBytes(const char* k,void* p,size_t n){
        if(prefs[k].size()!=n)return 0;
        memcpy(p,prefs[k].data(),n);return n;
    }
};
#include "../firmware/src/scenes.h"
namespace reserve{
    bool enabled(){return false;}void reset(){}void demand(bool){}
    void drain(radar::Batch&,uint32_t){}void received(uint32_t){}
}
DmxFrame packet{};
bool dmxBegin(Light l,const Alignment& a){return encodeFrame(l,a,packet);}
bool dmxApply(Light l,const Alignment& a,bool white){return !dmxFail&&encodeFrame(l,a,packet,white);}
void sample(uint32_t time,int targetCount=0,radar::Path source=radar::Path::Wire){
    using namespace control;
    clockNow=time;
    uint8_t bytes[30]={0xaa,0xff,3,0};
    bytes[28]=0x55;bytes[29]=0xcc;
    for(int i=0;i<targetCount;i++){
        bytes[i*8+6]=0xe8;bytes[i*8+7]=0x83;bytes[i*8+10]=0x40;bytes[i*8+11]=1;
    }
    if(source!=radar::Path::None)consume(bytes,30,time,source);
    serviceVisit(Source::Sensor,tracker.occupied(),tracker.frameAge(time),time);
    if(whiteActive()){
        assert(packet.slot[4]==0&&packet.slot[6]==0&&packet.slot[7]==0&&packet.slot[14]==0);
        return;
    }
    assert(packet.slot[4]==(alignment.color[light.scene-1]?8*alignment.color[light.scene-1]+3:0)&&packet.slot[5]==0&&packet.slot[14]==0);
    assert(packet.slot[6]==17+14*(light.scene-1)&&packet.slot[7]==alignment.slot[light.scene-1]);
}
int main(){
    using namespace control;
    trigger::Rule r{Source::Sensor,1000};
    Inputs config{r.pack(),1,{}};Light old{4,167,122,134};
    Preferences n;n.putBytes("inputs5",&config,sizeof config);n.putBytes("light",&old,sizeof old);
    uint8_t prior[4]={75,75,0,0};
    n.putBytes("angles11",prior,4);
    assert(start(true,false)&&light.scene==1&&light.dimmer==167);
    uartQueue={UART_FRAME_ERR,UART_DATA,UART_PARITY_ERR,UART_FIFO_OVF,UART_BUFFER_FULL,UART_BREAK};
    drainEvents();
    assert(snapshot().link.uart.errors==3 && snapshot().link.uart.overruns==2);
    resetInput();
    assert(!snapshot().link.uart.errors && !snapshot().link.uart.overruns);
    assert(alignment.angleDeg(0)==225 && alignment.angleDeg(1)==225 && packet.slot[4]==0);
    assert(setRule({Source::Camera,1000})&&setRule({Source::Qr,1000})&&setRule({Source::All,1000}));
    Alignment a{{5,15,55,120},{3,4,5,1}};
    assert(!apply(light,&a));
    Alignment bad{};storageFail=true;assert(apply(light,&bad)&&packet.slot[7]==5);storageFail=false;
    alignment={};assert(start(true,false)&&alignment.slot[3]==120&&packet.slot[7]==5&&packet.slot[4]==27&&prefs["angles11"][1]==75);
    for(unsigned t=0;t<=500;t+=100)sample(t);
    sample(600,1);assert(light.scene==1);
    sample(700,1);assert(light.scene==2&&events.count==1&&packet.slot[4]==35);
    sample(800,2);sample(900,1);sample(1000,0);sample(1100,1);
    sample(1600,1,radar::Path::Ble);sample(1700,1,radar::Path::Ble);
    assert(light.scene==2&&events.count==1);
    for(unsigned t=1800;t<=2200;t+=100)sample(t,0,radar::Path::Ble);
    assert(light.scene==2);dmxFail=true;
    sample(2300,0,radar::Path::Ble);assert(light.scene==2);
    dmxFail=false;sample(2310,0,radar::Path::Ble);assert(light.scene==1&&events.count==1&&packet.slot[4]==27);
    sample(2400,1,radar::Path::Ble);sample(2500,1,radar::Path::Ble);
    assert(light.scene>2&&events.count==2);
    sample(3250,0,radar::Path::None);assert(light.scene!=1);
    sample(4000,0,radar::Path::None);assert(light.scene==1&&events.count==2);
    for(unsigned t=4100;t<=4900;t+=100)sample(t);
    sample(5000,1);sample(5100,1);assert(events.count==3&&light.scene>=2);
    for(unsigned t=5200;t<=5700;t+=100)sample(t);
    assert(light.scene==1);
    sample(5800,1);sample(5900,1);assert(light.scene==1);
    sample(6000,1);sample(6100,1);assert(light.scene>=2&&events.count==4);
    for(unsigned t=6200;t<=6700;t+=100)sample(t);
    assert(!dirty&&light.scene==1&&events.count==4);
    const Light test{1,32,80,140}, adjusted{1,225,17,211};
    assert(whiteCommand("adjust",test)&&whiteCommand("start",{1,0,12,11}));
    pause(true);assert(whiteCommand("start",test));pause(false);
    for(unsigned t=7000;t<=7600;t+=100)sample(t);
    sample(7700,1);sample(7800,1);assert(light.scene!=1&&events.count==5);
    assert(!whiteCommand("start",test)&&snapshot().whiteSec==120);
    assert(!whiteCommand("stop")&&!whiteActive()&&light.scene==1&&packet.slot[6]==17);
    sample(7900,1);assert(light.scene==1&&events.count==5);
    assert(!whiteCommand("stop")&&!dirty);
    const Light normal{1,0,91,104};
    assert(!apply(normal)&&dirty);
    resetInput();
    const uint32_t startTime=UINT32_MAX-70000;
    clockNow=startTime;
    assert(!whiteCommand("start",test)&&whiteActive());
    assert(snapshot().whiteSec==120&&snapshot().light.dimmer==32&&light.dimmer==0);
    assert(whiteCommand("start",adjusted)&&apply(old)&&setRule(r)&&fire(Source::Sensor));
    for(unsigned i=0;i<=600;i+=100)sample(startTime+i);
    sample(startTime+700,1);sample(startTime+800,1);
    assert(snapshot().online&&tracker.occupied()&&events.count==5&&!visit.pending);
    clockNow=startTime+60000;
    assert(!whiteCommand("adjust",adjusted)&&snapshot().whiteSec==60);
    assert(packet.slot[1]==225&&packet.slot[11]==17&&packet.slot[12]==211);
    flush(true);
    assert(!dirty&&!memcmp(prefs["light"].data(),&normal,sizeof normal));
    sample(startTime+119999,0,radar::Path::None);assert(snapshot().whiteSec==1);
    clockNow=startTime+120000;
    assert(whiteCommand("adjust",test));
    sample(clockNow,0,radar::Path::None);
    assert(!whiteActive()&&!snapshot().whiteSec&&!visit.pending&&events.count==5);
    assert(packet.slot[1]==0&&packet.slot[4]==27&&packet.slot[6]==17&&packet.slot[7]==5);
    assert(packet.slot[11]==91&&packet.slot[12]==104&&!dirty);
    assert(!whiteCommand("start",test));
    dmxFail=true;
    assert(whiteCommand("stop")&&whiteActive()&&whiteCommand("adjust",test));
    dmxFail=false;sample(clockNow+10);assert(!whiteActive()&&packet.slot[6]==17);
    for(unsigned i=0;i<8;i++)sample(clockNow+100);
    sample(clockNow+100,1);sample(clockNow+100,1);
    assert(events.count==6&&light.scene>1);
    puts("PASS white test: isolated DMX, RAM only, stop, 120000 ms across wrap, no extension, UART retry, radar re-entry");
    for(int prev=0;prev<=4;prev++){
        trigger::Visit v;v.previous=uint8_t(prev);int mask=0;
        for(int i=0;i<12;i++){
            const int pick=v.choose(i);
            assert(pick>=2&&pick<=4&&pick!=prev);mask|=1<<pick;
        }
        assert(mask==(prev<2?28:28-(1<<prev)));
    }
    puts("PASS actual scenes: NVS migration, per-gobo angles, storage fault, multi-target hold, BLE takeover, exit, DMX retry, link loss, cooldown, no repeats");
}
