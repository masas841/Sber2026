#pragma once
#include <Arduino.h>
#include <Preferences.h>
#include <cJSON.h>
#include <cmath>
#include <memory>
#include <sys/time.h>
#include "guards.h"
#include "ble_probe.h"
using Json = std::unique_ptr<cJSON,decltype(&cJSON_Delete)>;
inline cJSON* item(cJSON* obj,const char* key) {return cJSON_GetObjectItemCaseSensitive(obj,key);}
inline const char* textOf(cJSON* obj,const char* key) {
    auto x=item(obj,key);return cJSON_IsString(x)?x->valuestring:"";
}
inline bool number(cJSON* x,int64_t low,int64_t high,int64_t& value) {
    if(!cJSON_IsNumber(x))return false;
    double v=x->valuedouble;
    if(!std::isfinite(v) || v<low || v>high || floor(v)!=v)return false;
    value=int64_t(v);
    return true;
}
inline Json parse(const char *data) {
    Json parsed(cJSON_ParseWithOpts(data,nullptr,true),cJSON_Delete);
    if(!cJSON_IsObject(parsed.get())) parsed.reset();
    if(parsed)for(auto a=parsed->child;a;a=a->next)for(auto b=a->next;b;b=b->next)
        if(strcmp(a->string,b->string)==0)return Json(nullptr,cJSON_Delete);
    return parsed;
}
struct Settings {
    char host[128]{},token[65]{},ca[2304]{};
    uint16_t port=443;
    uint8_t address=1;
    bool valid()const {
        if(!memchr(host,0,sizeof host)||!memchr(token,0,sizeof token)||!memchr(ca,0,sizeof ca)||
           !host[0]||!protocol::hex(token,64)||!port||address>1)return false;
        for(auto p=host;*p;++p)if(!isalnum(*p)&&*p!='-'&&*p!='.')return false;
        return !ca[0] || (strstr(ca,"-----BEGIN CERTIFICATE-----")==ca &&
                            strstr(ca,"-----END CERTIFICATE-----"));
    }
};
// Do not change the on-flash layout. Hold only the actual private CA in
// memory for the lifetime of the TLS transport, never downgrade trust on OOM.
struct Endpoint {
    char host[128]{},token[65]{};
    uint16_t port=443;
    uint8_t address=1;
    std::unique_ptr<char[]> ca;
};
static Endpoint cfg;
static bool loadSettings(){
    Settings stored;
    Preferences n;
    if(!n.begin("omz102",true))return false;
    size_t cnt=n.getBytes("endpoint",&stored,sizeof stored);n.end();
    if(cnt!=sizeof stored || !stored.valid())return false;
    if(stored.ca[0]){
        size_t bytes=strlen(stored.ca)+1;
        cfg.ca.reset(new(std::nothrow) char[bytes]);
        if(!cfg.ca)return false;
        memcpy(cfg.ca.get(),stored.ca,bytes);
    }
    memcpy(cfg.host,stored.host,sizeof cfg.host);
    memcpy(cfg.token,stored.token,sizeof cfg.token);
    cfg.port=stored.port;cfg.address=stored.address;
    return true;
}
static bool storeSettings(const char* line){
    auto j=parse(line); if(!j)return false;
    std::unique_ptr<Settings> tmp(new(std::nothrow) Settings);
    if(!tmp)return false;
    Settings& s=*tmp;
    auto o=j.get();
    int64_t port=0,addr=0;
    if(!number(item(o,"port"),1,65535,port)||!number(item(o,"phy"),0,1,addr))return false;
    s.port=port;s.address=addr;
    if(strlcpy(s.host,textOf(o,"host"),sizeof s.host)>=sizeof s.host ||
       strlcpy(s.token,textOf(o,"token"),sizeof s.token)>=sizeof s.token ||
       strlcpy(s.ca,textOf(o,"ca"),sizeof s.ca)>=sizeof s.ca || !s.valid())return false;
    Preferences n;
    if(!n.begin("omz102",false))return false;
    size_t len=n.putBytes("endpoint",&s,sizeof s);
    n.end();
    return len==sizeof s;
}
static const char* selectRule(cJSON* obj){
    int64_t delayMs=0;
    auto mode=trigger::parse(textOf(obj,"mode"));
    for(cJSON* p=obj->child;p;p=p->next) {
        const char* k=p->string;
        if(strcmp(k,"id")&&strcmp(k,"op")&&strcmp(k,"expires")&&strcmp(k,"mode")&&strcmp(k,"cooldown"))
            return "unknown_field";
    }
    if(!number(item(obj,"cooldown"),1000,60000,delayMs))return "limits";
    return control::setRule({mode,uint32_t(delayMs)});
}
// A single owner serializes USB, WSS and HTTP mutations including streamed OTA.
#include <atomic>
namespace local {
    static bool ap=false,web=false;
    static unsigned stations();
    static void printAccess();
    static bool selfTest();
    static std::atomic<bool> owned{false};
    struct Guard{
        bool ok;
        explicit Guard(bool allow=true):ok(allow && !owned.exchange(true)){}
        void keep(){ok=false;}
        ~Guard(){if(ok)owned.store(false);}
        Guard(const Guard&)=delete;
        Guard& operator=(const Guard&)=delete;
    };
}
static const char* inputRule(cJSON* obj){
    if(!obj||cJSON_GetArraySize(obj)!=4)return "invalid";
    control::Inputs in;
    auto kind=textOf(obj,"kind");
    if(!strcmp(kind,"radar"))in.useRadar=1;
    else if(strcmp(kind,"contact"))return "invalid";
    int64_t cooldown=0,x1=0,x2=0,y1=0,y2=0;
    auto z=item(obj,"zone");
    if(!number(item(obj,"cooldown"),1000,60000,cooldown) ||
       !cJSON_IsObject(z) || cJSON_GetArraySize(z)!=4 ||
       !number(item(z,"xmin"),-6000,6000,x1) || !number(item(z,"xmax"),-6000,6000,x2) ||
       !number(item(z,"ymin"),0,6000,y1) || !number(item(z,"ymax"),0,6000,y2))return "invalid";
    in.zone={int(x1),int(x2),int(y1),int(y2)};
    return control::setRule({trigger::parse(textOf(obj,"mode")),uint32_t(cooldown)},&in);
}
static void printUSB(bool configured,bool connected,bool trial,uint32_t frames){
    auto s=control::snapshot();
    Serial.printf("OMZ102 %u configured=%d phy=%u tx=%d ip=%s wss=%d trial=%d dmx_frames=%u clock=%d "
                  "mode=%s cooldown=%u io13=%d input=%d last=%s triggers=%u scene=%u dimmer=%u active=%d ",
                  BUILD_ID,configured,cfg.address,DMX_TX_PIN,
                  configured?ETH.localIP().toString().c_str():"0.0.0.0",
                  connected,trial,unsigned(frames),time(nullptr)>1704067200,
                  trigger::name(s.rule.mode),unsigned(s.rule.cooldown),gpio_get_level(control::INPUT_PIN),
                  s.closed,trigger::name(s.last),unsigned(s.count),s.light.scene,s.light.dimmer,s.enabled);
    auto z=s.settings.zone;
    Serial.printf("ap=%d web=%d stations=%u kind=%s radarFrames=%u radarOnline=%d armed=%d occupied=%d "
                  "xmin=%d xmax=%d ymin=%d ymax=%d heap=%u ",
                  local::ap,local::web,local::stations(),s.settings.useRadar?"radar":"contact",
                  unsigned(s.radarState.frames()),s.online,s.online&&s.radarState.armed(),s.online&&s.radarState.occupied(),
                  z.xmin,z.xmax,z.ymin,z.ymax,unsigned(ESP.getFreeHeap()));
    Serial.printf("angle1=%u angle2=%u angle3=%u angle4=%u ",
                  s.angles.angleDeg(0),s.angles.angleDeg(1),s.angles.angleDeg(2),s.angles.angleDeg(3));
    Serial.printf("whiteSec=%u frameMs=%d seenMs=%d targetFrames=%u gaps=%u",s.whiteSec,
                  int(s.radarState.frameAge(s.captured)),int(s.radarState.seenAge(s.captured)),
                  unsigned(s.radarState.targetFrames()),unsigned(s.radarState.gaps()));
    unsigned count=0;
    if(s.online)for(int i=0;i<3;i++){
        const auto t=s.radarState.target(i);
        if(!t.valid)continue;
        ++count;
        Serial.printf(" x%d=%d y%d=%d v%d=%d",i+1,t.x,i+1,t.y,i+1,t.speed);
    }
    const auto& u=s.link.uart;
    Serial.printf(" uartBytes=%u uartBad=%u uartErr=%u uartOver=%u uartGaps=%u uartMaxMs=%u",
                  unsigned(u.bytes),unsigned(u.broken),unsigned(u.errors),unsigned(u.overruns),
                  unsigned(u.gaps),unsigned(u.maxGapMs));
    Serial.printf(" netStep=%s netAttempts=%u wssFails=%u wssDrops=%u wssLast=%s wssMs=%d",
                  netStats.step.load(),netStats.attempts.load(),netStats.failures.load(),
                  netStats.drops.load(),netStats.lastError.load(),netStats.welcomeAge(connected,millis()));
    Serial.printf(" targets=%u link=%s wireMs=%d bleMs=%d wireFrames=%u bleFrames=%u switches=%u "
                  "bleState=%s blePeer=%s bleRSSI=%d\n",count,radar::name(s.link.source),
                  int(s.link.wireAge),int(s.link.bleAge),unsigned(s.link.wireFrames),unsigned(s.link.bleFrames),
                  unsigned(s.link.switches),reserve::status(),reserve::enabled()?reserve::peer():"-",reserve::signal());
}
static void usbResult(const char* type, const char* error) {
    Serial.printf("%s %s\n",type,error?error:"OK");
}
static void usbRestart(const char* type) {
    control::pause(true);control::flush(true);
    usbResult(type,nullptr);
    Serial.flush();delay(300);ESP.restart();
}
// Access details are returned only on explicit physical USB request.
static void serviceUSB(bool configured,bool blocked,bool connected,bool trial,uint32_t frames) {
    // Keep ZINFO and short commands available even during a TLS handshake.
    static char small[96];
    static std::unique_ptr<char[]> extended;
    constexpr size_t capacity=3072;
    static size_t len=0;
    static bool overflow=false;
    while(Serial.available()) {
        int ch=Serial.read();
        if(ch<0||ch=='\r') continue;
        char* line=extended?extended.get():small;
        if(ch!='\n') {
            if(overflow)continue;
            if(!extended && len==sizeof small-1){
                extended.reset(new(std::nothrow) char[capacity]);
                if(!extended){overflow=true;continue;}
                memcpy(extended.get(),small,len);
                memset(small,0,sizeof small);
                line=extended.get();
            }
            if(len<capacity-1 && ch!=0) line[len++]=char(ch);else overflow=true;
            continue;
        }
        line[len]='\0';
        local::Guard guard(!blocked && strcmp(line,"ZINFO") && strcmp(line,"ZHTTP"));
        const bool busy=blocked||!guard.ok||control::whiteActive();
        if(!overflow && !strcmp(line,"ZINFO"))printUSB(configured,connected,trial,frames);
        else if(!overflow && !strcmp(line,"ZBLE")){
            if(busy || configured)usbResult("ZBLE",configured?"standalone_only":"not_ready");
            else if(reserve::enabled())usbResult("ZBLE","reserve_enabled");
            else if(!control::snapshot().online)usbResult("ZBLE","no_wired_radar");
            else readRadarBLE();
        }
        else if(!overflow && !strncmp(line,"ZBACKUP ",8)){
            const char* name=line+8;
            bool off=!strcmp(name,"off");
            if(!busy && (off || radar::exactPeer(name)) && reserve::save(off?"":name))
                usbRestart("ZBACKUP");
            else usbResult("ZBACKUP","REJECTED");
        }
        else if(!overflow && !strcmp(line,"ZAP"))local::printAccess();
        else if(!overflow && !strcmp(line,"ZHTTP")){
            usbResult("ZHTTP",!blocked && local::selfTest()?nullptr:"REJECTED");
        } else if(!overflow && !strncmp(line,"ZRAD ",5)){
            auto obj=parse(line+5);
            usbResult("ZRAD",busy?"not_ready":inputRule(obj.get()));
        } else if(!overflow && !strncmp(line,"ZFRAME ",7)){
            uint8_t bytes[30];
            usbResult("ZFRAME",!busy && protocol::decodeHex(line+7,bytes,30) &&
                      control::benchFrame(bytes)?nullptr:"REJECTED");
        } else if(!overflow && !strcmp(line,"ZPULSE")) {
            usbResult("ZPULSE",(!busy && control::benchPulse())?nullptr:"REJECTED");
        } else if(!overflow && !strncmp(line,"ZMODE ",6)) {
            auto obj=parse(line+6);
            const char* error=busy?"not_ready":(!obj || cJSON_GetArraySize(obj.get())!=2)?
                              "limits":selectRule(obj.get());
            usbResult("ZMODE",error);
        } else if(!overflow && !strncmp(line,"ZTEST ",6)) {
            auto source=trigger::parse(line+6);
            usbResult("ZTEST",busy?"not_ready":control::fire(source));
        } else if(!overflow && !strncmp(line,"ZLOCAL ",7)) {
            bool yes=!strcmp(line+7,"on");
            if(!busy && !configured && (yes || !strcmp(line+7,"off")) && control::local(yes))
                usbRestart("ZLOCAL");
            else usbResult("ZLOCAL","REJECTED");
        } else if(!overflow && !strncmp(line,"ZCFG ",5)) {
            if(!busy && storeSettings(line+5))usbRestart("ZCFG");
            else usbResult("ZCFG","REJECTED");
        }
        memset(line,0,len+1);extended.reset();len=0;overflow=false;
    }
}
