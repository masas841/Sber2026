#pragma once
#include "radar.h"
#include <cstring>

namespace local {
// Heap-allocated as one object. Keep capacity attached to the array even
// when formatting the prefix and appending the history in different calls.
struct StatusReport {
    char json[4096];

    int finish(int prefix, const radar::Trail& history, uint32_t now) {
        constexpr char suffix[] = "]}}";
        if (prefix <= 0 || size_t(prefix) > sizeof json - sizeof suffix) return -1;
        // Trail::write includes a trailing NUL. The suffix replaces that NUL.
        const size_t room = sizeof json - size_t(prefix) - (sizeof suffix - 1);
        const int n = history.write(json + prefix, room, now);
        if (n < 0 || size_t(n) >= room) return -1;
        memcpy(json + prefix + n, suffix, sizeof suffix);
        return prefix + n + int(sizeof suffix) - 1;
    }
};
}
