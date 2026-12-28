#include <Arduino.h>
#ifdef Z102_WIRED_ONLY
#include "ble_probe.h"
// No BLE host/controller on equipment with wired radar only.
// Never erase a binding saved by a dual-channel image.
void readRadarBLE(){Serial.println("ZBLE unavailable");}
namespace reserve {
void load(){}
bool enabled(){return false;}
const char* peer(){return "";}
const char* status(){return "unavailable";}
int signal(){return 0;}
bool save(const char*){return false;}
void start(){}
void demand(bool){}
void reset(){}
void drain(radar::Batch& out,uint32_t){out={};}
void received(uint32_t){}
}
#else
#include <Preferences.h>
#include <atomic>
#include <NimBLEDevice.h>
#include "ld_read.h"
#include "ble_probe.h"

// USB diagnostics and automatic reception have mutually exclusive ownership of NimBLE.
namespace {
using namespace ldread;
portMUX_TYPE lock=portMUX_INITIALIZER_UNLOCKED;
Ack incoming;
Request wanted=Request::End;
bool waiting=false, complete=false;
uint32_t notifications=0;

void onBytes(NimBLERemoteCharacteristic*,uint8_t* bytes,size_t size,bool){
    portENTER_CRITICAL(&lock);
    ++notifications;
    for(size_t i=0; i<size && waiting; ++i) {
        if(incoming.feed(bytes[i],wanted)) {
            complete=true;
            waiting=false;
        }
    }
    portEXIT_CRITICAL(&lock);
}
struct Result {
    Settings settings;
    unsigned matches=0, notes=0, mtu=0;
    int rssi=0;
    char peer[25]="";
    const char* status="not_found";
    const char* closed="na";
    const char* version="na";
    const char* tracking="na";
    const char* zones="na";
};

const char* exchange(NimBLEClient* client, NimBLERemoteCharacteristic* channel,
                     Request request, Settings& out){
    uint8_t bytes[14];
    const size_t count=encode(request,bytes);
    if(!count || !client->isConnected())return "disconnected";
    portENTER_CRITICAL(&lock);
    wanted=request;
    incoming=Ack{};
    complete=false;
    waiting=true;
    portEXIT_CRITICAL(&lock);
    const bool sent=channel->writeValue(bytes,count,!channel->canWriteNoResponse());
    const uint32_t started=millis();
    while(sent && client->isConnected() && millis()-started<1200){
        portENTER_CRITICAL(&lock);
        const bool done=complete;
        portEXIT_CRITICAL(&lock);
        if(done)break;
        delay(10);
    }
    portENTER_CRITICAL(&lock);
    waiting=false;
    const bool ok=complete;
    const auto packet=incoming;
    portEXIT_CRITICAL(&lock);
    if(!sent)return "write_error";
    if(!ok)return client->isConnected()?"timeout":"disconnected";
    if(packet.status())return "rejected";
    return out.parse(request,packet)?"ok":"invalid";
}
void inspect(NimBLEClient* client,Result& r){
    r.mtu=client->getMTU();
    auto service=client->getService(NimBLEUUID(uint16_t(0xfff0)));
    if(!service){r.status="no_service";return;}
    auto notify=service->getCharacteristic(NimBLEUUID(uint16_t(0xfff1)));
    auto tx=service->getCharacteristic(NimBLEUUID(uint16_t(0xfff2)));
    if(!notify || !notify->canNotify() || !tx || !(tx->canWriteNoResponse() || tx->canWrite())){
        r.status="incompatible";return;
    }
    portENTER_CRITICAL(&lock);
    waiting=false;notifications=0;
    portEXIT_CRITICAL(&lock);
    if(!notify->subscribe(true,onBytes,true)){r.status="subscribe_error";return;}
    delay(180);
    const char* begin=exchange(client,tx,Request::Begin,r.settings);
    if(!strcmp(begin,"ok")){
        r.version=exchange(client,tx,Request::Version,r.settings);
        r.tracking=exchange(client,tx,Request::Tracking,r.settings);
        r.zones=exchange(client,tx,Request::Zones,r.settings);
        r.status=(!strcmp(r.version,"ok") && !strcmp(r.tracking,"ok") && !strcmp(r.zones,"ok"))?"ok":"partial";
    } else r.status=begin;
    // Even on a missing entry ACK the device might have entered configuration mode.
    r.closed=exchange(client,tx,Request::End,r.settings);
    if(strcmp(r.closed,"ok") && client->isConnected())r.closed=exchange(client,tx,Request::End,r.settings);
    if(strcmp(r.closed,"ok"))r.status="exit_unconfirmed";
    portENTER_CRITICAL(&lock);
    r.notes=notifications;
    portEXIT_CRITICAL(&lock);
}
// Only retain LD2450 peers. NimBLE drops each advertisement after its callback.
struct Selection : NimBLEScanCallbacks {
    const char* filter=nullptr;
    NimBLEAddress address{};
    char name[25]{};
    unsigned matches=0;
    int rssi=0;
    void onResult(const NimBLEAdvertisedDevice* dev) override {
        const auto n=dev->getName();
        if(n.size()!=strlen(n.c_str()) || !radarName(n.c_str()) || (filter && n!=filter))return;
        if(matches && address!=dev->getAddress()){matches=2;return;}
        if(matches>1)return;
        matches=1;
        address=dev->getAddress();
        rssi=dev->getRSSI();
        snprintf(name,sizeof name,"%s",n.c_str());
    }
};
void scanRadar(Selection& selection,uint32_t ms){
    selection.matches=0;
    auto scan=NimBLEDevice::getScan();
    scan->setScanCallbacks(&selection);
    scan->setActiveScan(true);
    scan->setMaxResults(0);
    scan->setInterval(100);
    scan->setWindow(60);
    scan->getResults(ms);
}
void discover(Result& r){
    static Selection selection;
    scanRadar(selection,4500);
    r.matches=selection.matches;
    if(!r.matches)return;
    if(r.matches!=1){r.status="ambiguous";return;}
    memcpy(r.peer,selection.name,sizeof r.peer);
    r.rssi=selection.rssi;
    auto client=NimBLEDevice::createClient();
    if(!client){r.status="no_client";return;}
    client->setConnectRetries(0);
    client->setConnectTimeout(4000);
    if(client->connect(selection.address))inspect(client,r);
    else r.status="connect_failed";
    if(client->isConnected()){
        client->disconnect();
        for(int i=0;i<100 && client->isConnected();i++)delay(10);
    }
    delay(60);
    if(!client->isConnected())NimBLEDevice::deleteClient(client);
}
}
void readRadarBLE(){
    Result r;
    if(ESP.getFreeHeap()<60000 || ESP.getMaxAllocHeap()<12500){Serial.println("ZBLE low_memory");return;}
    if(!NimBLEDevice::init("")){Serial.println("ZBLE init_error");return;}
    discover(r);
    const bool stopped=NimBLEDevice::deinit(true);
    const auto& s=r.settings;
    Serial.printf("ZBLE %s count=%u peer=%s rssi=%d mtu=%u notifications=%u fw=%s mode=%d filter=%d",
        r.status,r.matches,r.peer[0]?r.peer:"-",r.rssi,r.mtu,r.notes,s.version[0]?s.version:"-",s.tracking,s.filter);
    if(s.filter>=0)for(int i=0;i<3;i++){
        auto v=s.rect[i];
        Serial.printf(" z%d=%d,%d,%d,%d",i+1,v[0],v[1],v[2],v[3]);
    }
    Serial.printf(" version_ack=%s mode_ack=%s zone_ack=%s exit=%s stopped=%d heap=%u minheap=%u\n",
                  r.version,r.tracking,r.zones,r.closed,stopped,unsigned(ESP.getFreeHeap()),unsigned(ESP.getMinFreeHeap()));
}

// Warm standby. GATT waits, scans and retry backoff never run on the DMX,
// input, HTTP or WSS tasks. The host callback only copies bounded raw bytes.
namespace reserve {
namespace {
struct Binding {
    char name[25]{};
    uint8_t address[6]{};
    uint8_t type=0, pinned=0;
};
Binding boot;
SemaphoreHandle_t settings=nullptr;
std::atomic<bool> requested(false),changing(false);
std::atomic<const char*> stage("off");
std::atomic<int> rssi(0);
std::atomic<uint32_t> reportAt(0);
radar::Batch pendingBytes;
portMUX_TYPE pipeLock=portMUX_INITIALIZER_UNLOCKED;
bool taking=false;
bool wanted(){return requested.load() && !changing.load();}
void accepting(bool value) {
    portENTER_CRITICAL(&pipeLock);
    taking=value;
    pendingBytes.drop();
    portEXIT_CRITICAL(&pipeLock);
}
void receive(NimBLERemoteCharacteristic*,uint8_t* bytes,size_t size,bool){
    uint32_t now=millis();
    portENTER_CRITICAL(&pipeLock);
    if(taking)pendingBytes.push(bytes,size,now);
    portEXIT_CRITICAL(&pipeLock);
}
bool persist(const Binding& value,bool operatorChange) {
    if(!settings || xSemaphoreTake(settings,pdMS_TO_TICKS(700))!=pdTRUE)return false;
    bool ok=false;
    if(operatorChange || wanted()){
        Preferences n;
        if(n.begin("omz102",false)){
            ok=n.putBytes("bleCfg9",&value,sizeof value)==sizeof value;
            n.end();
        }
        if(ok && operatorChange)changing=true;
    }
    xSemaphoreGive(settings);
    return ok;
}
void listen(NimBLEClient* client,const NimBLEAddress& address) {
    auto svc=client->getService(NimBLEUUID(uint16_t(0xfff0)));
    auto ch=svc ? svc->getCharacteristic(NimBLEUUID(uint16_t(0xfff1))) : nullptr;
    if(!wanted())return;
    if(!ch || !ch->canNotify() || !ch->subscribe(true,receive,true)){
        stage="subscribe_error";return;
    }
    if(!boot.pinned){
        // Pin only a unique named peer exposing the expected notify service.
        Binding next=boot;
        memcpy(next.address,address.getVal(),6);
        next.type=address.getType();
        next.pinned=1;
        if(!persist(next,false)){stage="storage";return;}
        memcpy(boot.address,next.address,6);
        boot.type=next.type;
        boot.pinned=1;
    }
    uint32_t started=millis();
    reportAt=started;
    stage="subscribed";
    accepting(true);
    while(wanted() && client->isConnected()){
        const uint32_t last=reportAt.load();
        if(uint32_t(millis()-last)>=2500){stage="no_frames";break;}
        if(last!=started)stage="streaming";
        delay(75);
    }
    accepting(false);
    if(!client->isConnected())stage="disconnected";
}
void attempt(){
    static Selection found;
    found.filter=boot.name;
    stage="scanning";
    rssi=0;
    scanRadar(found,2700);
    if(!wanted())return;
    if(found.matches!=1){stage=found.matches?"ambiguous":"not_found";return;}
    if(boot.pinned && (boot.type!=found.address.getType() || memcmp(boot.address,found.address.getVal(),6))){
        stage="wrong_address";return;
    }
    rssi=found.rssi;
    auto client=NimBLEDevice::getDisconnectedClient();
    if(!client)client=NimBLEDevice::createClient();
    if(!client){stage="no_client";return;}
    client->setConnectRetries(0);
    client->setConnectTimeout(3500);
    stage="connecting";
    if(client->connect(found.address)){
        if(wanted())listen(client,found.address);
    }else stage="connect_failed";
    if(client->isConnected())client->disconnect();
    // Reuse a single client on the next attempt. No callback deletes it.
}
void task(void*){
    bool initialized=false;
    for(;;){
        if(!wanted()){stage="idle";delay(250);continue;}
        if(!initialized){
            if(ESP.getFreeHeap()<49000 || ESP.getMaxAllocHeap()<12500){
                stage="low_memory";delay(5000);continue;
            }
            if(!NimBLEDevice::init("")){stage="init_error";delay(5000);continue;}
            initialized=true;
        }
        if(ESP.getFreeHeap()<17000 || ESP.getMaxAllocHeap()<4096){
            stage="low_memory";delay(5000);continue;
        }
        attempt();
        for(unsigned i=0;i<30 && wanted();++i)delay(100);
    }
}
}
void load(){
    Preferences n;
    Binding saved;
    if(n.begin("omz102",true)){
        if(n.getBytes("bleCfg9",&saved,sizeof saved)==sizeof saved &&
           !saved.name[sizeof(saved.name)-1] && radar::exactPeer(saved.name) && saved.pinned<=1)
            boot=saved;
        n.end();
    }
    settings=xSemaphoreCreateMutex();
    if(enabled())stage="idle";
}
bool enabled(){return boot.name[0]!=0;}
const char* peer(){return boot.name;}
const char* status(){return stage.load();}
int signal(){return rssi.load();}
bool save(const char* name){
    Binding next;
    if(!name || (*name && !radar::exactPeer(name)))return false;
    if(*name && !strcmp(name,boot.name))return false;
    snprintf(next.name,sizeof next.name,"%s",name);
    return persist(next,true);
}
void start(){
    if(enabled() && xTaskCreate(task,"radarBLE",6144,nullptr,1,nullptr)!=pdPASS)stage="low_memory";
}
void demand(bool on){requested=on && enabled();}
void reset(){
    portENTER_CRITICAL(&pipeLock);
    pendingBytes.drop();
    portEXIT_CRITICAL(&pipeLock);
}
void drain(radar::Batch& out,uint32_t now){
    portENTER_CRITICAL(&pipeLock);
    pendingBytes.take(out,now);
    portEXIT_CRITICAL(&pipeLock);
}
void received(uint32_t now){reportAt=now;}
}
#endif
