#pragma once
#include "radar_links.h"
void readRadarBLE();

namespace reserve {
void load();
bool enabled();
const char* peer();
const char* status();
int signal();
bool save(const char* name);
void start();
void demand(bool on);
void reset();
void drain(radar::Batch& out,uint32_t now);
void received(uint32_t now);
}
