#include "dmx.h"

// AG1641SCT, STANDARD 14CH, start address 001. Slot 0 is the null start code.
struct DmxFrame {
    uint8_t slot[33];
};

static bool encodeFrame(Light value, const Alignment& alignment, DmxFrame &frame, bool white=false) {
    static constexpr uint8_t gobo[] = {17, 31, 45, 59};
    if (value.scene < 1 || value.scene > sizeof(gobo) || !alignment.valid()) return false;
    frame = {};  // Includes strobe, rotation, effects and control/reset.
    frame.slot[1] = value.dimmer;
    // Open beam uses CH4=0 and CH6=0. Never interpret it as a fifth preset.
    if (!white) {
        const uint8_t filter=alignment.color[value.scene-1];
        frame.slot[4]=filter ? uint8_t(8*filter+3) : 0;
        frame.slot[6] = gobo[value.scene - 1];
        frame.slot[7] = alignment.slot[value.scene - 1];
    }
    frame.slot[11] = value.zoom;
    frame.slot[12] = value.focus;
    // CH13 fine focus and CH14 reset/control remain zero.
    return true;
}

#ifndef DMX_HOST_TEST
#include <atomic>
#include "driver/uart.h"
#include "esp_rom_sys.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#ifndef DMX_TX_PIN
#define DMX_TX_PIN 18
#endif

static constexpr uart_port_t port = UART_NUM_2;
static constexpr TickType_t period = pdMS_TO_TICKS(30);
static constexpr TickType_t budget = pdMS_TO_TICKS(150);
static constexpr TickType_t drain = pdMS_TO_TICKS(10);

struct Request {
    DmxFrame frame;
    uint32_t id;
    TickType_t started;
};
struct Receipt {
    uint32_t id;
    bool sent;
};

static DmxFrame activeFrame;
static std::atomic<uint32_t> sentFrames{0};
static QueueHandle_t requests, receipts;
static SemaphoreHandle_t submitLock;
static uint32_t sequence;

static bool transmit(const DmxFrame &frame) {
    // Keep TX routed to the UART even during BREAK. Waveshare handles DE.
    if (uart_wait_tx_done(port, drain) != ESP_OK ||
        uart_set_line_inverse(port, UART_SIGNAL_TXD_INV) != ESP_OK) return false;
    esp_rom_delay_us(176);
    if (uart_set_line_inverse(port, UART_SIGNAL_INV_DISABLE) != ESP_OK) return false;
    esp_rom_delay_us(24);

    // The full packet fits in the ESP32's 128-byte FIFO. No refill ISR needed.
    const int written = uart_tx_chars(port, reinterpret_cast<const char *>(frame.slot),
                                      sizeof(frame.slot));
    if (written != int(sizeof(frame.slot)) || uart_wait_tx_done(port, drain) != ESP_OK)
        return false;
    sentFrames.fetch_add(1, std::memory_order_relaxed);
    return true;
}

static void outputTask(void *) {
    TickType_t last = xTaskGetTickCount();
    for (;;) {
        // Do not send a burst to catch up if flash operations delayed this task.
        if (xTaskGetTickCount() - last >= period) last = xTaskGetTickCount();
        vTaskDelayUntil(&last, period);
        Request req;
        if (xQueueReceive(requests, &req, 0) != pdTRUE) {
            transmit(activeFrame);
            continue;
        }
        bool ok = xTaskGetTickCount() - req.started < budget && transmit(req.frame);
        if (ok) activeFrame = req.frame;
        Receipt ack{req.id, ok};
        xQueueOverwrite(receipts, &ack);
    }
}

bool dmxBegin(Light value, const Alignment& alignment) {
    if (submitLock || !encodeFrame(value, alignment, activeFrame)) return false;
    uart_config_t cfg{};
    cfg.baud_rate = 250000;
    cfg.data_bits = UART_DATA_8_BITS;
    cfg.parity = UART_PARITY_DISABLE;
    cfg.stop_bits = UART_STOP_BITS_2;
    cfg.flow_ctrl = UART_HW_FLOWCTRL_DISABLE;
    cfg.source_clk = UART_SCLK_DEFAULT;
    if (uart_driver_install(port, 256, 0, 0, nullptr, 0) != ESP_OK) return false;
    requests = xQueueCreate(1, sizeof(Request));
    receipts = xQueueCreate(1, sizeof(Receipt));
    submitLock = xSemaphoreCreateMutex();
    if (requests && receipts && submitLock &&
        uart_param_config(port, &cfg) == ESP_OK &&
        uart_set_line_inverse(port, UART_SIGNAL_INV_DISABLE) == ESP_OK &&
        uart_set_pin(port, DMX_TX_PIN, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE,
                     UART_PIN_NO_CHANGE) == ESP_OK &&
        transmit(activeFrame) &&
        xTaskCreate(outputTask, "dmx", 3072, nullptr, 4, nullptr) == pdPASS)
        return true;

    if (requests) vQueueDelete(requests);
    if (receipts) vQueueDelete(receipts);
    if (submitLock) vSemaphoreDelete(submitLock);
    submitLock = nullptr;
    uart_driver_delete(port);
    return false;
}

bool dmxApply(Light value, const Alignment& alignment, bool white) {
    Request req{};
    req.started = xTaskGetTickCount();
    if (!submitLock || !encodeFrame(value, alignment, req.frame, white) ||
        xSemaphoreTake(submitLock, budget) != pdTRUE) return false;
    req.id = ++sequence;
    bool sent = false;
    // Both mutex contention and the receipt wait count toward one deadline.
    if (xTaskGetTickCount() - req.started < budget &&
        xQueueOverwrite(requests, &req) == pdPASS) {
        Receipt ack;
        for (;;) {
            TickType_t elapsed = xTaskGetTickCount() - req.started;
            if (elapsed >= budget ||
                xQueueReceive(receipts, &ack, budget - elapsed) != pdTRUE) break;
            if (ack.id == req.id) {
                sent = ack.sent;
                break;
            }
        }
    }
    xSemaphoreGive(submitLock);
    return sent;
}

uint32_t dmxFrames() {
    return sentFrames.load(std::memory_order_relaxed);
}
#endif
