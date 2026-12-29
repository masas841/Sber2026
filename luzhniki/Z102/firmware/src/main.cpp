#include <Arduino.h>
#include <esp32-hal-bt.h>
#include <ETH.h>
#include <NetworkClient.h>
#include <esp_wifi.h>
#include <esp_netif.h>
#include <esp_http_server.h>
#include <bootloader_random.h>
#include <lwip/sockets.h>
#include "web_asset.h"
#include "esp_crt_bundle.h"
#include "esp_transport_ssl.h"
#include "esp_transport_ws.h"
#include "dmx.h"
#include "identity.h"
#include "scenes.h"
#include "network_stats.h"
static NetworkStats netStats;
#include "device.h"
#include "ota.h"
#include <atomic>

// Arduino's default routine accepts a new image before networking. Defer confirmation.
extern "C" bool verifyRollbackLater() { return true; }

namespace {
using trigger::Source;
protocol::History history;
UpdateStream update;
esp_transport_handle_t tls=nullptr, ws=nullptr;
// A normal WSS command is at most 1000 bytes. Allocate a binary
// block only after an authenticated OTA command, release it on failure.
constexpr size_t maxFrame=8196;
std::unique_ptr<uint8_t[]> sessionRx;
bool deferWeb=false;
bool configured=false, ready=false, apTrial=false;
std::atomic<bool> joined(false);
uint32_t localSince=0,localFrames=0;
std::atomic<bool> pending(false);
uint32_t opened=0,lastSent=0,lastSeen=0,nextTry=0,backoff=1000,healthSince=0,framesThen=0;
uint32_t ntpTry=0;
bool ntpStarted=false;
uint32_t clockSample=0;
bool watchRadar=false;
int64_t serverEpoch=0;
bool networkReady=false;

int64_t nowMs(){timeval t{};gettimeofday(&t,nullptr);return int64_t(t.tv_sec)*1000+t.tv_usec/1000;}
void disconnect(const char* reason){
    netStats.ended(joined.exchange(false),reason);
    sessionRx.reset();
    if(update.active){update.abort();control::pause(pending.load());local::owned.store(false);}
    if(ws){esp_transport_close(ws);esp_transport_destroy(ws);ws=nullptr;}
    if(tls){esp_transport_destroy(tls);tls=nullptr;}
    watchRadar=false;
    nextTry=millis()+backoff+esp_random()%500;
    backoff=std::min<uint32_t>(backoff*2,pending.load()?5000U:30000U);
}
bool send(char* data) {
    int len=strlen(data);
    auto op=ws_transport_opcodes_t(WS_TRANSPORT_OPCODES_TEXT|WS_TRANSPORT_OPCODES_FIN);
    return len>0 && esp_transport_ws_send_raw(ws,op,data,len,5000)==len;
}
// Telemetry is deliberately kept below the 1,000-byte WSS text limit.
// One snapshot, no per-target allocations and no history over the mobile link.
bool fields(char* out,size_t len,bool reported) {
    const auto s=control::snapshot(reported);
    char targets[100]{};
    if(s.online)for(int i=0;i<3;++i){
        const auto v=s.radarState.target(i);
        if(!v.valid)continue;
        size_t used=strlen(targets);
        const int n=snprintf(targets+used,sizeof(targets)-used,"%s[%d,%d,%d,%d]",used?",":"",i+1,v.x,v.y,v.speed);
        if(n<=0 || n>=int(sizeof(targets)-used))return false;
    }
    const auto& z=s.settings.zone;
    int size=snprintf(out,len,
       R"("scene":%u,"dimmer":%u,"zoom":%u,"focus":%u,"mode":"%s","cooldown":%u,"input":%s,"last":"%s","triggers":%u,)"
       R"("whiteSec":%u,"angle1":%u,"angle2":%u,"angle3":%u,"angle4":%u,)"
        R"("color1":%u,"color2":%u,"color3":%u,"color4":%u,)"
       R"("radar":{"kind":"%s","zone":{"xmin":%d,"xmax":%d,"ymin":%d,"ymax":%d},"targets":[%s],)"
       R"("online":%d,"armed":%d,"occupied":%d,"frames":%u,"gaps":%u,"link":"%s",)"
       R"("wireMs":%d,"bleMs":%d,"wireFrames":%u,"bleFrames":%u,"switches":%u,)"
       R"("bleState":"%s","bleRSSI":%d,"bleEnabled":%d})",
       s.light.scene,s.light.dimmer,s.light.zoom,s.light.focus,trigger::name(s.rule.mode),
       unsigned(s.rule.cooldown),s.closed?"true":"false",trigger::name(s.last),unsigned(s.count),
       s.whiteSec,s.angles.angleDeg(0),s.angles.angleDeg(1),s.angles.angleDeg(2),s.angles.angleDeg(3),
        s.angles.color[0],s.angles.color[1],s.angles.color[2],s.angles.color[3],
       s.settings.useRadar?"radar":"contact",z.xmin,z.xmax,z.ymin,z.ymax,targets,
       s.online,s.online&&s.radarState.armed(),s.online&&s.radarState.occupied(),
       unsigned(s.radarState.frames()),unsigned(s.radarState.gaps()),radar::name(s.link.source),
       int(s.link.wireAge),int(s.link.bleAge),unsigned(s.link.wireFrames),unsigned(s.link.bleFrames),
       unsigned(s.link.switches),reserve::status(),reserve::signal(),reserve::enabled());
    return size>0 && size<int(len);
}
// Owned exclusively by the WSS client task, including command replies.
char buff[1001],values[856];
bool state(const char* type){
    if(!fields(values,sizeof values,true))return false;
    int size=snprintf(buff,sizeof buff,
     R"({"op":"%s","build":%u,"pending":%s,%s,"uptime":%u,"frames":%u,"heap":%u,"largest":%u,"ip":"%s"})",
     type,BUILD_ID,pending.load()?"true":"false",values,
     unsigned(millis()/1000),unsigned(dmxFrames()),unsigned(ESP.getFreeHeap()),unsigned(ESP.getMaxAllocHeap()),ETH.localIP().toString().c_str());
    lastSent=millis();
    return size>0 && size<int(sizeof buff) && send(buff);
}
bool ack(const char* id,bool ok,const char* why){
    if(!fields(values,sizeof values,false))return false;
    int size=snprintf(buff,sizeof buff,R"({"op":"ack","id":"%s","ok":%s,"reason":"%s",%s})",
             id,ok?"true":"false",why,values);
    return size>0 && size<int(sizeof buff) && send(buff);
}
bool progress(){
    char buff[104];
    int size=snprintf(buff,sizeof buff,R"({"op":"progress","id":"%s","offset":%u})",update.id,unsigned(update.offset));
    return size>0 && size<int(sizeof buff) && send(buff);
}
void reboot(const char* id){
    control::pause(true);
    control::flush(true);
    ack(id,true,"rebooting");
    delay(350);ESP.restart();
}
bool connectDevice(){
    ++netStats.attempts;
    netStats.step="transport";
    tls=esp_transport_ssl_init();
    if(!tls)return false;
    if(cfg.ca) esp_transport_ssl_set_cert_data(tls,cfg.ca.get(),strlen(cfg.ca.get())+1);
    else esp_transport_ssl_crt_bundle_attach(tls,esp_crt_bundle_attach);
    ws=esp_transport_ws_init(tls);
    if(!ws)return false;
    char auth[80];snprintf(auth,sizeof auth,"Bearer %s",cfg.token);
    esp_transport_ws_config_t options{};
    options.ws_path="/device";
    options.auth=auth;
    if(esp_transport_ws_set_config(ws,&options)!=ESP_OK)return false;
    netStats.step="wss";
    if(esp_transport_connect(ws,cfg.host,cfg.port,9000)<0)return false;
    netStats.step="hello";
    opened=lastSeen=millis();
    return state("hello");
}
int angleIndex(const char* key){
    return strlen(key)==6 && !strncmp(key,"angle",5) && key[5]>='1' && key[5]<='4'?key[5]-'1':-1;
}
int colorIndex(const char* key){
    return strlen(key)==6 && !strncmp(key,"color",5) && key[5]>='1' && key[5]<='4'?key[5]-'1':-1;
}
const char* whiteLight(cJSON *j){
    const char* action=textOf(j,"action");
    if(!strcmp(action,"stop"))
        return cJSON_GetArraySize(j)==4?control::whiteCommand(action):"invalid";
    int64_t dimmer,zoom,focus;
    if(cJSON_GetArraySize(j)!=7 || !number(item(j,"dimmer"),0,255,dimmer) ||
       !number(item(j,"zoom"),0,255,zoom) || !number(item(j,"focus"),0,255,focus))return "invalid";
    return control::whiteCommand(action,{1,uint8_t(dimmer),uint8_t(zoom),uint8_t(focus)});
}
const char* setLight(cJSON *j){
    control::Lock hold;
    Light l=control::light;
    Alignment angles=control::alignment;
    unsigned count=0;
    for(cJSON* p=j->child;p;p=p->next) {
        const char* k=p->string;
        if(!strcmp(k,"op")||!strcmp(k,"expires")||!strcmp(k,"id"))continue;
        int64_t v=0;
        bool scene=!strcmp(k,"scene");
        int index=angleIndex(k), filter=colorIndex(k);
        if(!number(p,scene?1:0,scene?4:(index>=0?360:(filter>=0?5:255)),v))return "limits";
        if(index>=0){
            if(!angles.set(index,unsigned(v)))return "limits";
        }else if(filter>=0)angles.color[filter]=uint8_t(v);
        else if(scene)l.scene=v;
        else if(!strcmp(k,"zoom"))l.zoom=v;
        else if(!strcmp(k,"focus"))l.focus=v;
        else if(!strcmp(k,"dimmer"))l.dimmer=v;
        else return "unknown_field";
        count++;
    }
    return count?control::apply(l,&angles):"empty";
}
} // namespace
#include "local.h"
namespace {
bool onText(const char* str) {
    auto obj=parse(str); if(!obj)return false;
    cJSON* j=obj.get();
    auto op=textOf(j,"op");
    if(!strcmp(op,"welcome")){
        int64_t server=0;
        if(!number(item(j,"time"),1600000000000LL,4102444800000LL,server) ||
           llabs(server-nowMs())>10000)return false;
        // Anchor expiry to server time over authenticated WSS. Do not shift it on a slow reply.
        const uint32_t rtt=millis()-lastSent;
        if(rtt<=1500){
            clockSample=millis();
            serverEpoch=server+rtt/2;
        }else if(!joined) return false;
        lastSeen=millis();
        netStats.welcomeAt=lastSeen;
        watchRadar=cJSON_IsTrue(item(j,"watch"));
        if(!joined){
            netStats.step="ready";
            joined=true;healthSince=lastSeen;framesThen=dmxFrames();backoff=1000;
            Serial.println("WSS authenticated");
        }
        // At least three server responses and a progressing DMX engine before accepting an upgrade.
        if(pending.load() && !apTrial && local::healthy() && ESP.getFreeHeap()>=20000 && ESP.getMaxAllocHeap()>=9000 && millis()-healthSince>=15000 && dmxFrames()-framesThen>=300){
            if(esp_ota_mark_app_valid_cancel_rollback()!=ESP_OK)return false;
            pending.store(false);
            control::pause(false);
            Serial.println("OTA confirmed");
            return state("status");
        }
        return true;
    }
    auto id=textOf(j,"id");
    if(!protocol::hex(id,16))return false;
    if(!joined||pending.load()||update.active)return ack(id,false,"not_ready");
    bool ota=!strcmp(op,"ota");
    int64_t expires=0;
    if(!number(item(j,"expires"),1,4102444800000LL,expires)||millis()-clockSample>30000 || !protocol::fresh(serverEpoch+(millis()-clockSample),expires,ota))return ack(id,false,"expired");
    local::Guard guard;
    if(!guard.ok)return ack(id,false,"not_ready");
    if(!history.remember(id))return ack(id,false,"duplicate");
    if(!strcmp(op,"white")){
        const char* err=whiteLight(j);
        return ack(id,!err,err?err:"applied");
    }
    if(control::whiteActive())return ack(id,false,"not_ready");
    if(!strcmp(op,"set")||!strcmp(op,"mode")||!strcmp(op,"input")){
        const char* err=nullptr;
        if(!strcmp(op,"set"))err=setLight(j);
        else if(!strcmp(op,"mode")) err=selectRule(j);
        else if(!strcmp(op,"input")){
            auto obj=item(j,"settings");
            err=cJSON_GetArraySize(j)==4 && cJSON_IsObject(obj)?inputRule(obj):"invalid";
        }
        return ack(id,!err,err?err:"applied");
    }
    if(!strcmp(op,"reboot")){reboot(id);return false;}
    if(ota){
        int64_t version=0,size=0;
        if(!number(item(j,"build"),1,2147483647,version)||!number(item(j,"size"),1,0x1e0000,size))return ack(id,false,"limits");
        sessionRx.reset(new(std::nothrow) uint8_t[maxFrame+1]);
        if(!sessionRx)return ack(id,false,"low_memory");
        control::pause(true);
        const char* err=update.begin(id,version,size,textOf(j,"sha256"),textOf(j,"signature"));
        if(err){sessionRx.reset();control::pause(false);return ack(id,false,err);}
        guard.keep(); // released on failed write or disconnection, otherwise reboot
        return progress();
    }
    return ack(id,false,"unknown_command");
}
bool readMessage() {
    int poll=esp_transport_poll_read(ws,150);
    if(poll<=0)return poll==0;
    uint8_t text[1001];
    const int limit=update.active?int(maxFrame):1000;
    auto* rx=update.active?sessionRx.get():text;
    if(!rx)return false;
    int n=esp_transport_read(ws,reinterpret_cast<char*>(rx),limit,5000);
    if(n<=0)return n==0 && esp_transport_ws_get_read_opcode(ws)==WS_TRANSPORT_OPCODES_NONE;
    auto op=esp_transport_ws_get_read_opcode(ws);
    int total=esp_transport_ws_get_read_payload_len(ws);
    if(!esp_transport_ws_get_fin_flag(ws) || total<n || total>limit)return false;
    while(n<total){
        int more=esp_transport_read(ws,reinterpret_cast<char*>(rx+n),total-n,5000);
        if(more<=0)return false;
        n+=more;
    }
    if(op==WS_TRANSPORT_OPCODES_TEXT && n<=1000 && !memchr(rx,0,n)){
        rx[n]=0;
        return onText(reinterpret_cast<const char*>(rx));
    }
    if(op!=WS_TRANSPORT_OPCODES_BINARY || !update.active)return false;
    const char* err=update.push(rx,n);
    if(err){sessionRx.reset();control::pause(false);local::owned.store(false);return ack(update.id,false,err);}
    if(update.active)return progress();
    reboot(update.id);
    return false;
}
void rollbackGuard(void*){
    for(int tick=0;tick<150 && pending.load();++tick)vTaskDelay(pdMS_TO_TICKS(1000));
    if(pending.load()){
        Serial.println("OTA trial expired, returning to previous slot");
        esp_ota_mark_app_invalid_rollback_and_reboot();
        ESP.restart();
    }
    vTaskDelete(nullptr);
}
} // namespace

void setup(){
    Serial.setRxBufferSize(4096);
    Serial.begin(115200);
    Serial.println(BUILD_STAMP);
    esp_ota_img_states_t state;
    if(esp_ota_get_state_partition(esp_ota_get_running_partition(),&state)==ESP_OK &&
       state==ESP_OTA_IMG_PENDING_VERIFY){
        pending.store(true);
        if(xTaskCreate(rollbackGuard,"trial",4096,nullptr,3,nullptr)!=pdPASS)ESP.restart();
    }
    configured=loadSettings();
    reserve::load();
    // With no reserve configured, keep the full v8 TLS memory budget.
    if(configured && !reserve::enabled())btMemRelease(BT_MODE_BTDM);
    ready=control::start(configured,pending.load());
    if(!ready){Serial.println("DMX/input init failed");return;}
    if(pending.load() && !esp_ota_check_rollback_is_possible()){
        // First installation has no previous slot.
        if(esp_ota_mark_app_valid_cancel_rollback()==ESP_OK){pending.store(false);control::pause(false);}
    }
    apTrial=pending.load() && localTrial();
    if(!pending.load())markTrial(0);
    // Never use IO16 for RX. The board exposes it through its DATA output driver.
    if(control::active){pinMode(12,OUTPUT);digitalWrite(12,HIGH);}
    Network.begin();
    local::ap=local::startAP();
    // The server holds a stale socket for up to 32 s after the old
    // controller restarts. Let it expire while DHCP and NTP run. Keep
    // the HTTP task's stack free for the first TLS handshake. Local OTA
    // retains immediate HTTP access. AP starts on every boot.
    deferWeb=configured && !apTrial;
    if(deferWeb && pending.load())nextTry=34000;
    local::web=!deferWeb && local::ap && local::startWeb();
    Serial.printf("Local AP=%d HTTP=%d heap=%u\n",local::ap,local::web,unsigned(ESP.getFreeHeap()));
    localSince=millis();localFrames=dmxFrames();
    if(!deferWeb)reserve::start();
    if(!configured){
        Serial.println(control::active?"Standalone input enabled":"Setup via USB or AP, dimmer 0");
        return;
    }
    if(!ETH.begin(ETH_PHY_LAN8720,cfg.address,23,33,5,ETH_CLOCK_GPIO0_IN)){
        Serial.println("Check Ethernet PHY address via USB");return;
    }

    networkReady=true;
    Serial.printf("ETH PHY=%u DMX TX=%d\n",cfg.address,DMX_TX_PIN);
}

void loop(){
    if(!ready){delay(100);return;}
    serviceUSB(configured,pending.load()||update.active,joined,pending.load(),dmxFrames());
    uint32_t now=millis();
    if(deferWeb && (joined.load() || now>=(pending.load()?50000U:12000U))){
        deferWeb=false;
        local::web=local::ap && local::startWeb();
        reserve::start();
    }
    if(!local::owned.load())control::flush();
    if(pending.load() && apTrial && now-localSince>=15000 && dmxFrames()-localFrames>=300 && local::healthy()){
        char cookie[37]{};
        if(local::probe("/",nullptr,200,"Content-Encoding: gzip",cookie) &&
           local::probe("/api/state",nullptr,401,"login",cookie) &&
           esp_ota_mark_app_valid_cancel_rollback()==ESP_OK){
            markTrial(0);pending.store(false);control::pause(false);
            Serial.println("Local OTA confirmed");
        }else localSince=millis();
    }
    if(!networkReady){delay(25);return;}
    if(ready && configured && ETH.hasIP() && (!ntpStarted ||
       (nowMs()<1704067200000LL && now-ntpTry>45000))){
        Serial.println("Synchronizing UTC over NTP");
        netStats.step="ntp";
        ntpStarted=true; ntpTry=now;
        configTime(0,0,"pool.ntp.org","time.cloudflare.com","time.google.com");
    }
    if(!ready||!configured||!ETH.hasIP()||nowMs()<1704067200000LL){
        const char* waitFor=ETH.hasIP()?"ntp":"ethernet";
        if(ws) disconnect(waitFor);
        netStats.step=waitFor;
        delay(50);return;
    }
    if(!ws){
        if(int32_t(now-nextTry)<0){ delay(30);return; }
        if(!connectDevice()){Serial.println("WSS connection unavailable");disconnect(netStats.step.load());}
        return;
    }
    const char* reason=nullptr;
    if(!joined && now-opened>10000)reason="welcome_timeout";
    else if(now-lastSeen>31000)reason="heartbeat_timeout";
    else if(update.active && now-update.activity>25000)reason="ota_timeout";
    else if((now-lastSent>=10000 || (joined && !update.active && now-lastSent>=(watchRadar?250U:1000U) && (watchRadar||control::newStatus()))) && !state("status"))reason="tx";
    else if(!readMessage())reason="rx_protocol";
    if(reason){
        Serial.println("Session ended, holding last frame");
        disconnect(reason);
    }
}
