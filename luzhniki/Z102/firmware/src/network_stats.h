#pragma once
#include <atomic>
#include <cstdint>

// The transport loop writes these. HTTP and USB read counters without
// taking a lock across network operations. Reasons are static literals.
struct NetworkStats {
    std::atomic<unsigned> attempts{0}, failures{0}, drops{0};
    std::atomic<const char*> step{"ethernet"}, lastError{"none"};
    std::atomic<uint32_t> welcomeAt{0};

    void ended(bool established, const char* reason) {
        if (established) ++drops;
        else ++failures;
        lastError = reason;
        step = "backoff";
    }
    int welcomeAge(bool connected, uint32_t now) const {
        const int32_t age = int32_t(now - welcomeAt.load());
        return connected ? (age < 0 ? 0 : age) : -1;
    }
};
