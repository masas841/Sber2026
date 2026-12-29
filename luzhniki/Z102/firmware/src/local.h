#pragma once
#include "status_report.h"
// Included once after the transport and scene helpers. Only the HTTP task uses sessions.
namespace local {
static constexpr char ssid[]="OMStudio-Z102";
static constexpr char addr[]="192.168.4.1";
static constexpr uint32_t apIP=0xc0a80401;
struct Access {char pass[21]{},pin[9]{};};
static Access key;
static httpd_handle_t http=nullptr;
static esp_netif_t* iface=nullptr;
static unsigned stations(){
    wifi_sta_list_t list{};
    return ap && esp_wifi_ap_get_sta_list(&list)==ESP_OK ? list.num : 0;
}
static void printAccess(){
    if(!ap){Serial.println("ZAP UNAVAILABLE");return;}
    Serial.printf("ZAP %s %s %s\n",ssid,key.pass,key.pin);
}
static bool credentials(){
    Preferences n;
    if(!n.begin("omwifi",false))return false;
    bool ok=n.getBytes("access",&key,sizeof key)==sizeof key &&
            strnlen(key.pass,sizeof key.pass)==20 && strnlen(key.pin,sizeof key.pin)==8;
    if(!ok){
        // No RF or ADC in use yet. Generate once, never derive passwords from the MAC.
        bootloader_random_enable();
        key={};
        const char alphabet[]="ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
        for(unsigned i=0;i<20;i++)key.pass[i]=alphabet[esp_random()&31];
        snprintf(key.pin,sizeof key.pin,"%08u",unsigned(esp_random()%100000000));
        bootloader_random_disable();
        ok=n.putBytes("access",&key,sizeof key)==sizeof key;
    }
    n.end();
    return ok;
}
static bool startAP(){
    if(!credentials()||!(iface=esp_netif_create_default_wifi_ap()))return false;
    wifi_init_config_t init=WIFI_INIT_CONFIG_DEFAULT();
    // The AP serves a local panel. Ethernet carries WSS and remote OTA.
    init.static_rx_buf_num=4;
    init.rx_ba_win=4;
    init.dynamic_rx_buf_num=12;
    init.dynamic_tx_buf_num=12;
    wifi_config_t opt{};
    memcpy(opt.ap.ssid,ssid,sizeof ssid);
    memcpy(opt.ap.password,key.pass,sizeof key.pass);
    opt.ap.ssid_len=sizeof(ssid)-1;
    opt.ap.channel=6; opt.ap.max_connection=3;
    opt.ap.authmode=WIFI_AUTH_WPA2_PSK;
    opt.ap.pairwise_cipher=WIFI_CIPHER_TYPE_CCMP;
    opt.ap.pmf_cfg.capable=true;
    esp_netif_ip_info_t ip{};
    return esp_wifi_init(&init)==ESP_OK && esp_wifi_set_storage(WIFI_STORAGE_RAM)==ESP_OK &&
           esp_wifi_set_mode(WIFI_MODE_AP)==ESP_OK && esp_wifi_set_config(WIFI_IF_AP,&opt)==ESP_OK &&
           esp_wifi_start()==ESP_OK && esp_netif_get_ip_info(iface,&ip)==ESP_OK &&
           ntohl(ip.ip.addr)==apIP;
}
static bool healthy(){
    esp_netif_ip_info_t ip{};
    return ap&&web&&http&&esp_netif_is_netif_up(iface) &&
           esp_netif_get_ip_info(iface,&ip)==ESP_OK && ntohl(ip.ip.addr)==apIP;
}
static uint32_t socketIp(int fd,bool peer){
    sockaddr_storage a{};
    sockaddr* p=reinterpret_cast<sockaddr*>(&a);socklen_t n=sizeof a;
    if((peer?getpeername(fd,p,&n):getsockname(fd,p,&n))!=0)return 0;
    if(p->sa_family==AF_INET)return ntohl(reinterpret_cast<sockaddr_in*>(p)->sin_addr.s_addr);
#if CONFIG_LWIP_IPV6
    if(p->sa_family==AF_INET6){
        const auto ip=reinterpret_cast<sockaddr_in6*>(p)->sin6_addr;
        if(IN6_IS_ADDR_V4MAPPED(&ip)){
            uint32_t last;
            memcpy(&last,&ip.s6_addr[12],4);
            return ntohl(last);
        }
    }
#endif
    return 0;
}
static esp_err_t onlyAP(httpd_handle_t,int fd){
    const auto peer=socketIp(fd,true),dest=socketIp(fd,false);
    // The local diagnostic client uses lwIP's lo interface, never the wireless route.
    if(dest==0x7f000001 && peer==0x7f000001)return ESP_OK;
    if(dest!=apIP || (peer>>8)!=(apIP>>8))return ESP_FAIL;
    // Refuse ambiguous addressing rather than providing control through an overlapping LAN.
    if(configured && ETH.hasIP() && ETH.localIP()[0]==192 && ETH.localIP()[1]==168 &&
       ETH.localIP()[2]==4)return ESP_FAIL;
    // The HTTP header and small JSON body should not wait for a delayed ACK.
    const int instant=1;
    (void)setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&instant,sizeof(instant));
    return ESP_OK;
}
template<size_t N>static bool header(httpd_req_t* r,const char* name,char (&out)[N]){
    return httpd_req_get_hdr_value_str(r,name,out,N)==ESP_OK;
}
static esp_err_t reply(httpd_req_t* r,int code=200,const char* reason=nullptr){
    const char* status=code==200?"200 OK":code==400?"400 Bad Request":code==401?"401 Unauthorized":
        code==409?"409 Conflict":code==429?"429 Too Many Requests":code==404?"404 Not Found":
        code==503?"503 Service Unavailable":"403 Forbidden";
    httpd_resp_set_status(r,status);
    httpd_resp_set_type(r,"application/json");
    char out[96];
    if(reason)snprintf(out,sizeof out,R"({"ok":false,"error":"%s"})",reason);
    else strcpy(out,R"({"ok":true})");
    const auto rc=httpd_resp_sendstr(r,out);
    // Drop unread request bodies (in particular rejected image uploads).
    return code>=400?ESP_FAIL:rc;
}
struct Session { char cookie[37]{};uint32_t at=0; };
static Session sessions[4];
static Session* session(httpd_req_t* r){
    char cookies[192];
    if(!header(r,"Cookie",cookies))return nullptr;
    char* rest=nullptr;
    for(char* v=strtok_r(cookies,"; ",&rest);v;v=strtok_r(nullptr,"; ",&rest)){
        for(auto& s:sessions)if(s.cookie[0] && !strcmp(v,s.cookie) && millis()-s.at<1800000){
            s.at=millis();return &s;
        }
    }
    return nullptr;
}
static esp_err_t login(httpd_req_t* r,cJSON* j){
    static unsigned fails=0,slot=0;
    static uint32_t last=0;
    if(fails>=5 && uint32_t(millis()-last)<60000)return reply(r,429,"limited");
    if(fails>=5)fails=0;
    const char* pin=textOf(j,"pin");
    if(cJSON_GetArraySize(j)!=1 || strlen(pin)!=8 || memcmp(pin,key.pin,8)){
        ++fails;last=millis();
        return reply(r,401,"invalid");
    }
    fails=0;
    auto& s=sessions[slot++%4];
    strcpy(s.cookie,"omz=");
    for(int i=0;i<4;i++)snprintf(s.cookie+4+i*8,9,"%08x",unsigned(esp_random()));
    s.at=millis();
    char set[110];snprintf(set,sizeof set,"%s; Path=/; HttpOnly; SameSite=Strict",s.cookie);
    httpd_resp_set_hdr(r,"Set-Cookie",set);
    return reply(r);
}
static const char* tf(bool v){return v?"true":"false";}
static esp_err_t report(httpd_req_t* r){
    radar::Trail history;
    auto s=control::snapshot(false,&history);
    auto z=s.settings.zone;
    char targets[192]{};
    if(s.online)for(int i=0;i<3;i++){
        auto t=s.radarState.target(i);
        auto used=strlen(targets);
        if(t.valid)snprintf(targets+used,sizeof(targets)-used,R"(%s{"slot":%d,"x":%d,"y":%d,"speed":%d})",
            used?",":"",i+1,t.x,t.y,t.speed);
    }
    // Only the synchronous HTTP server task calls report. Keep the bounded reply off its stack.
    std::unique_ptr<StatusReport> storage(new(std::nothrow) StatusReport);
    if(!storage)return reply(r,503,"memory");
    const bool connected=joined.load();
    const auto& u=s.link.uart;
    const int prefix=snprintf(storage->json,sizeof storage->json,
        R"({"build":%u,"scene":%u,"dimmer":%u,"zoom":%u,"focus":%u,"mode":"%s","cooldown":%u,)"
        R"("whiteSec":%u,"angle1":%u,"angle2":%u,"angle3":%u,"angle4":%u,)"
        R"("color1":%u,"color2":%u,"color3":%u,"color4":%u,)"
        R"("kind":"%s","input":%s,"triggers":%u,"last":"%s","active":%s,"configured":%s,)"
        R"("ip":"%s","wss":%s,"host":"%s","port":%u,"phy":%u,"frames":%u,"uptime":%u,"busy":%s,"pending":%s,)"
        R"("netStep":"%s","netAttempts":%u,"heapFree":%u,"heapLargest":%u,)"
        R"("wssFails":%u,"wssDrops":%u,"wssLast":"%s","wssMs":%d,)"
        R"("uartBytes":%u,"uartBad":%u,"uartErr":%u,"uartOver":%u,"uartGaps":%u,"uartMaxMs":%u,)"
        R"("zone":{"xmin":%d,"xmax":%d,"ymin":%d,"ymax":%d},)"
        R"("link":{"source":"%s","wireMs":%d,"bleMs":%d,"wireFrames":%u,"bleFrames":%u,)"
        R"("switches":%u,"peer":"%s","status":"%s","rssi":%d},)"
        R"("radar":{"online":%s,"armed":%s,"occupied":%s,"frames":%u,"targets":[%s],)"
        R"("frameMs":%d,"seenMs":%d,"targetFrames":%u,"gaps":%u,"trail":[)",
        BUILD_ID,s.light.scene,s.light.dimmer,s.light.zoom,s.light.focus,trigger::name(s.rule.mode),unsigned(s.rule.cooldown),
        s.whiteSec,s.angles.angleDeg(0),s.angles.angleDeg(1),s.angles.angleDeg(2),s.angles.angleDeg(3),
        s.angles.color[0],s.angles.color[1],s.angles.color[2],s.angles.color[3],
        s.settings.useRadar?"radar":"contact",tf(s.closed),unsigned(s.count),trigger::name(s.last),tf(s.enabled),tf(configured),
        configured?ETH.localIP().toString().c_str():"0.0.0.0",tf(connected),configured?cfg.host:"",cfg.port,cfg.address,
        unsigned(dmxFrames()),unsigned(millis()/1000),tf(owned.load()||s.whiteSec),tf(pending.load()),
        netStats.step.load(),netStats.attempts.load(),unsigned(ESP.getFreeHeap()),unsigned(ESP.getMaxAllocHeap()),
        netStats.failures.load(),netStats.drops.load(),netStats.lastError.load(),netStats.welcomeAge(connected,millis()),
        unsigned(u.bytes),unsigned(u.broken),unsigned(u.errors),unsigned(u.overruns),unsigned(u.gaps),unsigned(u.maxGapMs),
        z.xmin,z.xmax,z.ymin,z.ymax,
        radar::name(s.link.source),int(s.link.wireAge),int(s.link.bleAge),
        unsigned(s.link.wireFrames),unsigned(s.link.bleFrames),unsigned(s.link.switches),
        reserve::peer(),reserve::status(),reserve::signal(),
        tf(s.online),tf(s.online&&s.radarState.armed()),tf(s.online&&s.radarState.occupied()),unsigned(s.radarState.frames()),targets,
        int(s.radarState.frameAge(s.captured)),int(s.radarState.seenAge(s.captured)),
        unsigned(s.radarState.targetFrames()),unsigned(s.radarState.gaps()));
    const int n=storage->finish(prefix,history,s.captured);
    if(n<0)return reply(r,503,"report_size");
    httpd_resp_set_type(r,"application/json");
    return httpd_resp_send(r,storage->json,n);
}
static esp_err_t restart(httpd_req_t* r){
    control::pause(true);control::flush(true);
    reply(r);
    delay(500);ESP.restart();return ESP_OK;
}
static esp_err_t upload(httpd_req_t* r){
    char build[12]{},digest[65]{},sig[145]{},type[40]{};
    if(!header(r,"X-Build",build)||!header(r,"X-Sha256",digest)||!header(r,"X-Signature",sig)||
       !header(r,"Content-Type",type)||strcmp(type,"application/octet-stream")||
       !r->content_len || r->content_len>0x1e0000 || !*build || strspn(build,"0123456789")!=strlen(build))
        return reply(r,400,"invalid");
    auto version=strtoul(build,nullptr,10);
    if(!version||version>2147483647UL)return reply(r,400,"invalid");
    UpdateStream image;
    std::unique_ptr<uint8_t[]> bytes(new(std::nothrow) uint8_t[4100]);
    if(!bytes)return reply(r,409,"busy");
    control::pause(true);
    control::flush(true);
    const auto start=millis();
    const char* error=image.begin("0000000000000000",version,r->content_len,digest,sig,true);
    while(!error&&image.active){
        auto o=image.offset;
        int n=httpd_req_recv(r,reinterpret_cast<char*>(bytes.get()+4),std::min<size_t>(4096,r->content_len-o));
        if(n<=0 || millis()-start>120000){image.abort();error="interrupted";break;}
        bytes[0]=o>>24;bytes[1]=o>>16;bytes[2]=o>>8;bytes[3]=o;
        error=image.push(bytes.get(),n+4);
    }
    if(error){control::pause(false);return reply(r,400,error);}
    return restart(r);
}
static esp_err_t handle(httpd_req_t* r){
    httpd_resp_set_hdr(r,"Cache-Control","no-store");
    httpd_resp_set_hdr(r,"X-Content-Type-Options","nosniff");
    httpd_resp_set_hdr(r,"Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'");
    char host[24],origin[36],flag[4],type[60];
    if(!header(r,"Host",host)||(strcmp(host,addr)&&strcmp(host,"192.168.4.1:80")) ||
       (httpd_req_get_hdr_value_len(r,"Origin") &&
        (!header(r,"Origin",origin)||strcmp(origin,"http://192.168.4.1"))))return reply(r,403,"invalid");
    if(r->method==HTTP_GET){
        if(!strcmp(r->uri,"/")){
            httpd_resp_set_type(r,"text/html; charset=utf-8");
            httpd_resp_set_hdr(r,"Content-Encoding","gzip");
            return httpd_resp_send(r,reinterpret_cast<const char*>(webAsset),sizeof webAsset);
        }
        if(strcmp(r->uri,"/api/state"))return reply(r,404,"invalid");
        return session(r)?report(r):reply(r,401,"login");
    }
    if(!header(r,"X-OM",flag)||strcmp(flag,"1"))return reply(r,403,"invalid");
    const char* op=r->uri+5;
    bool auth=!strcmp(op,"login");
    Session* user=session(r);
    if(!auth&&!user)return reply(r,401,"login");
    const bool logout=!strcmp(op,"logout");
    Guard guard(!auth&&!logout);
    if(!auth&&!logout&&(!guard.ok||pending.load()||control::whiteActive()))return reply(r,409,"busy");
    if(!strcmp(op,"ota"))return upload(r);
    char body[600];
    if(!r->content_len || r->content_len>=sizeof body || !header(r,"Content-Type",type)||
       strncmp(type,"application/json",16))return reply(r,400,"invalid");
    size_t read=0;
    while(read<r->content_len){
        int count=httpd_req_recv(r,body+read,r->content_len-read);
        if(count<=0)return ESP_FAIL;
        read+=count;
    }
    body[read]=0;
    if(strlen(body)!=read||strstr(body,"\\u0000"))return reply(r,400,"invalid");
    auto doc=parse(body);auto j=doc.get();
    if(!j)return reply(r,400,"invalid");
    if(auth)return login(r,j);
    if(logout){
        *user={};
        httpd_resp_set_hdr(r,"Set-Cookie","omz=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict");
        return reply(r);
    }
    if(!strcmp(op,"set")){
        for(auto p=j->child;p;p=p->next)if(strcmp(p->string,"scene")&&(!control::active ||
            (angleIndex(p->string)<0 && colorIndex(p->string)<0 && strcmp(p->string,"dimmer") && strcmp(p->string,"zoom") && strcmp(p->string,"focus"))))
            return reply(r,400,"invalid");
        return setLight(j)?reply(r,400,"invalid"):reply(r);
    }
    if(!strcmp(op,"mode"))return inputRule(j)?reply(r,400,"invalid"):reply(r);
    auto count=cJSON_GetArraySize(j);
    if(!strcmp(op,"backup")){
#ifdef Z102_WIRED_ONLY
        return reply(r,409,"unavailable");
#else
        auto value=item(j,"peer");
        const char* name=textOf(j,"peer");
        if(count!=1 || !cJSON_IsString(value) || (*name && !radar::exactPeer(name)) ||
           !strcmp(name,reserve::peer()))return reply(r,400,"invalid");
        if(!reserve::save(name))return reply(r,409,"storage");
        return restart(r);
#endif
    }
    if(!strcmp(op,"standalone")){
        auto en=item(j,"enable");
        if(configured || count!=1 || !cJSON_IsBool(en) || !control::local(cJSON_IsTrue(en)))
            return reply(r,400,"invalid");
        return restart(r);
    }
    if(!strcmp(op,"network")){
        auto name=textOf(j,"host");
        if(count!=4 || !*name || item(j,"ca") || !strcmp(name,"localhost") || !strncmp(name,"127.",4) ||
           !strcmp(name,"0.0.0.0") || name[0]=='.' || name[strlen(name)-1]=='.' || strstr(name,"..") ||
           !storeSettings(body))return reply(r,400,"invalid");
        return restart(r);
    }
    if(!strcmp(op,"reboot")&&!count)return restart(r);
    return reply(r,404,"invalid");
}
static bool startWeb(){
    httpd_config_t config=HTTPD_DEFAULT_CONFIG();
    config.stack_size=11264;
    config.max_req_hdr_len=2560;
    config.max_open_sockets=4;
    config.lru_purge_enable=true;
    config.recv_wait_timeout=5;
    config.open_fn=onlyAP;
    config.uri_match_fn=httpd_uri_match_wildcard;
    if(httpd_start(&http,&config)!=ESP_OK)return false;
    httpd_uri_t route{};
    route.handler=handle;
    route.uri="/*";route.method=HTTP_GET;
    if(httpd_register_uri_handler(http,&route)==ESP_OK){
        route.uri="/api/*";route.method=HTTP_POST;
        if(httpd_register_uri_handler(http,&route)==ESP_OK)return true;
    }
    httpd_stop(http);http=nullptr;return false;
}
// USB bench only. Actual TCP to the HTTP server via loopback; no privileged HTTP route or credentials in logs.
static bool probe(const char* path,const char* payload,int code,const char* contains,char* cookie,
                  const char* extra=""){
    NetworkClient c;
    // With IP_NAPT enabled the ESP-IDF stack skips IPv4 self-delivery on Wi-Fi.
    if(!c.connect(IPAddress(127,0,0,1),80,1600)){
        Serial.println("HTTP loopback connect failed");return false;
    }
    c.printf("%s %s HTTP/1.1\r\nHost: 192.168.4.1\r\nConnection: close\r\n",payload?"POST":"GET",path);
    if(cookie[0])c.printf("Cookie: %s\r\n",cookie);
    if(payload)c.printf("X-OM: 1\r\nOrigin: http://192.168.4.1\r\nContent-Type: application/json\r\nContent-Length: %u\r\n",unsigned(strlen(payload)));
    c.printf("%s\r\n%s",extra,payload?payload:"");
    char response[2176]{};
    uint8_t chunk[512];
    const uint32_t start=millis();
    size_t got=0,total=0;
    bool page=!strcmp(path,"/");
    while(millis()-start<3000){
        if(c.available()){
            int n=c.read(chunk,sizeof chunk);
            if(n<=0)break;
            auto size=std::min<size_t>(n,sizeof(response)-got-1);
            memcpy(response+got,chunk,size);got+=size;total+=n;
            auto body=strstr(response,"\r\n\r\n");
            if(body){
                const size_t head=body+4-response;
                if(page && total>=head+sizeof webAsset)break;
                if(!page && strstr(body,contains))break;
            }
        }else if(!c.connected())break;
        else delay(2);
    }
    c.stop();
    auto body=strstr(response,"\r\n\r\n");
    if(!body || strncmp(response,"HTTP/1.1 ",9) || atoi(response+9)!=code ||
       !strstr(response,contains)){
        Serial.printf("HTTP probe %s code=%d bytes=%u\n",path,body?atoi(response+9):0,unsigned(total));
        return false;
    }
    if(page){
        const unsigned received=total-(body+4-response);
        if(received!=sizeof webAsset){
            Serial.printf("HTTP incomplete page %u/%u\n",received,unsigned(sizeof webAsset));
            return false;
        }
        return uint8_t(body[4])==0x1f && uint8_t(body[5])==0x8b;
    }
    if(!strcmp(path,"/api/login")){
        auto token=strstr(response,"omz=");
        if(!token || token+36>=body || token[36]!=';')return false;
        memcpy(cookie,token,36);cookie[36]=0;
    }
    return true;
}
static bool selfTest(){
    if(!healthy() || control::active || stations() || owned.load())return false;
    char cookie[37]{},loginBody[26]{},restore[24]{};
    snprintf(loginBody,sizeof loginBody,R"({"pin":"%s"})",key.pin);
    auto scene=control::snapshot().light.scene;
    snprintf(restore,sizeof restore,R"({"scene":%u})",scene);
    const char* ok=R"("ok":true)";
    if(!probe("/",nullptr,200,"Content-Encoding: gzip",cookie)){Serial.println("HTTP page check failed");return false;}
    if(!probe("/api/state",nullptr,401,"login",cookie)){Serial.println("HTTP access check failed");return false;}
    if(!probe("/api/login",loginBody,200,ok,cookie)){Serial.println("HTTP login check failed");return false;}
    bool passed=probe("/api/state",nullptr,200,R"("kind":)",cookie) &&
        probe("/api/set",R"({"dimmer":180})",400,"invalid",cookie) &&
        probe("/api/set",R"({"scene":4})",200,ok,cookie) &&
        probe("/api/state",nullptr,200,R"("scene":4)",cookie);
    bool restored=probe("/api/set",restore,200,ok,cookie);
    bool cleared=probe("/api/logout","{}",200,ok,cookie)&&probe("/api/state",nullptr,401,"login",cookie);
    Serial.printf("HTTP state=%d restored=%d logout=%d\n",passed,restored,cleared);
    return passed&&restored&&cleared;
}
} // namespace local
