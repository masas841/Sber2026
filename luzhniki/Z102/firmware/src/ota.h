#pragma once
#include <Arduino.h>
#include "esp_ota_ops.h"
#include "mbedtls/sha256.h"
#include "mbedtls/pk.h"
#include "guards.h"
#include "identity.h"
#if !CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE
#error "A rollback-capable ESP-IDF bootloader is required"
#endif
// Exact target slot AND build identify a local trial, even after power loss.
// A remote update clears any stale local marker before it can switch slots.
static uint64_t trialKey(uint32_t build,uint32_t address){
    return (uint64_t(build)<<32)|address;
}
static bool markTrial(uint64_t key){
    Preferences n;
    if(!n.begin("omwifi",false))return false;
    bool ok=n.getULong64("trial",0)==key || n.putULong64("trial",key)==8;
    n.end();
    return ok;
}
static bool localTrial(){
    Preferences n;
    if(!n.begin("omwifi",true))return false;
    auto key=n.getULong64("trial",0);
    n.end();
    return key==trialKey(BUILD_ID,esp_ota_get_running_partition()->address);
}
class UpdateStream {
    uint64_t marker=0;
    esp_ota_handle_t handle=0;
    const esp_partition_t* target=nullptr;
    uint8_t expected[32]{};
    mbedtls_sha256_context sha{};
    uint32_t total=0;
public:
    char id[17]{};
    uint32_t offset=0, activity=0;
    bool active=false;
    void abort() {
        if(active) esp_ota_abort(handle);
        mbedtls_sha256_free(&sha);
        active=false;
    }
    const char* begin(const char* cid, uint32_t version, uint32_t size, const char* digest,const char* signature,bool fromAP=false) {
        if(active) return "busy";
        if(version<=BUILD_ID) return "old_build";
        if(!(target=esp_ota_get_next_update_partition(nullptr)) || size<1024 || size>target->size) return "bad_size";
        size_t n=signature?strlen(signature):0;
        uint8_t der[72],hash[32];
        if(n<16 || n>144 || (n&1) || !protocol::decodeHex(signature,der,n/2) ||
           !protocol::decodeHex(digest,expected,32)) return "bad_manifest";
        char message[128];
        int len=snprintf(message,sizeof message,"OMZ102:1:%u:%u:%s",unsigned(version),unsigned(size),digest);
        mbedtls_pk_context pk;
        mbedtls_pk_init(&pk);
        bool verified=mbedtls_sha256((const uint8_t*)message,len,hash,0)==0 &&
            mbedtls_pk_parse_public_key(&pk,(const uint8_t*)otaPublic,sizeof otaPublic)==0 &&
            mbedtls_pk_verify(&pk,MBEDTLS_MD_SHA256,hash,sizeof hash,der,n/2)==0;
        mbedtls_pk_free(&pk);
        if(!verified) return "bad_signature";
        if(esp_ota_begin(target,OTA_WITH_SEQUENTIAL_WRITES,&handle)!=ESP_OK) return "flash_begin";
        active=true;
        memcpy(id,cid,sizeof id);
        marker=fromAP?trialKey(version,target->address):0;
        total=size;
        offset=0;
        activity=millis();
        mbedtls_sha256_init(&sha);
        if(mbedtls_sha256_starts(&sha,0)) {abort();return "sha_start";}
        return nullptr;
    }
    const char *push(const uint8_t* data,size_t n) {
        if(!active) return "unexpected_chunk";
        if(!protocol::validChunk(data,n,offset,total)) {abort();return "chunk_order";}
        if(esp_ota_write(handle,data+4,n-4)!=ESP_OK || mbedtls_sha256_update(&sha,data+4,n-4)){
            abort();return "flash_write";
        }
        offset+=n-4;
        activity=millis();
        if(offset<total) return nullptr;
        uint8_t got[32];
        if(mbedtls_sha256_finish(&sha,got) || memcmp(got,expected,32)) {abort();return "digest";}
        mbedtls_sha256_free(&sha);
        active=false;
        if(esp_ota_end(handle)!=ESP_OK) return "bad_image";
        if(!markTrial(marker))return "storage";
        if(esp_ota_set_boot_partition(target)!=ESP_OK){markTrial(0);return "boot_slot";}
        return nullptr;
    }
};
