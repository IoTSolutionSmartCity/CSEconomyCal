#include "./Inc/lcd.h"
#include "./Inc/screenbox.h"
#include "driver/gpio.h"
#include "driver/rmt_encoder.h"
#include "driver/rmt_tx.h"
#include "esp_attr.h"
#include "esp_cpu.h"
#include "esp_log.h"
#include "esp_rom_sys.h"
#include "freertos/FreeRTOS.h"
#include "soc/gpio_struct.h"

static const char *TAG = "LED";

// The onboard RGB LED is a WS2812 on GPIO48, the same pin as panel SDA.
// A WS2812 keeps its last colour until it receives a 24-bit frame, so the pin
// has to carry a timed off-frame. GPIO48 is only free for that after LCD init.
static bool board_led_off_rmt(void)
{
    rmt_channel_handle_t led_chan = NULL;
    rmt_encoder_handle_t encoder = NULL;
    bool ok = false;

    rmt_tx_channel_config_t tx_chan_config = {
        .clk_src = RMT_CLK_SRC_DEFAULT,
        .gpio_num = GPIO_NUM_48,
        .mem_block_symbols = 48,
        .resolution_hz = 10 * 1000 * 1000,
        .trans_queue_depth = 1,
    };
    if (rmt_new_tx_channel(&tx_chan_config, &led_chan) != ESP_OK) {
        ESP_LOGE(TAG, "RMT channel create failed");
        return false;
    }

    rmt_bytes_encoder_config_t bytes_encoder_config = {
        .bit0 = {.level0 = 1, .duration0 = 3, .level1 = 0, .duration1 = 9},
        .bit1 = {.level0 = 1, .duration0 = 9, .level1 = 0, .duration1 = 3},
        .flags.msb_first = 1,
    };
    if (rmt_new_bytes_encoder(&bytes_encoder_config, &encoder) != ESP_OK ||
        rmt_enable(led_chan) != ESP_OK) {
        ESP_LOGE(TAG, "RMT encoder enable failed");
        goto out;
    }

    uint8_t off[3] = {0, 0, 0};
    rmt_transmit_config_t tx_config = {.loop_count = 0};
    if (rmt_transmit(led_chan, encoder, off, sizeof(off), &tx_config) != ESP_OK ||
        rmt_tx_wait_all_done(led_chan, pdMS_TO_TICKS(100)) != ESP_OK) {
        ESP_LOGE(TAG, "RMT off frame failed");
        goto out;
    }
    ok = true;

out:
    if (led_chan) {
        rmt_disable(led_chan);
    }
    if (encoder) {
        rmt_del_encoder(encoder);
    }
    if (led_chan) {
        rmt_del_channel(led_chan);
    }
    return ok;
}

static void IRAM_ATTR board_led_off_bitbang(void)
{
    const uint32_t bit = 1u << (GPIO_NUM_48 - 32);

    portDISABLE_INTERRUPTS();
    for (int i = 0; i < 24; ++i) {
        GPIO.out1_w1ts.val = bit;
        uint32_t start = esp_cpu_get_cycle_count();
        while ((esp_cpu_get_cycle_count() - start) < 80) {
        }
        GPIO.out1_w1tc.val = bit;
        start = esp_cpu_get_cycle_count();
        while ((esp_cpu_get_cycle_count() - start) < 180) {
        }
    }
    portENABLE_INTERRUPTS();
}

static void board_led_off(void)
{
    gpio_set_level(EXAMPLE_LCD_IO_SPI_CS, 1);
    gpio_reset_pin(GPIO_NUM_48);

    if (!board_led_off_rmt()) {
        gpio_set_direction(GPIO_NUM_48, GPIO_MODE_OUTPUT);
        board_led_off_bitbang();
    }

    gpio_set_direction(GPIO_NUM_48, GPIO_MODE_OUTPUT);
    gpio_set_level(GPIO_NUM_48, 0);
    esp_rom_delay_us(300);
    ESP_LOGI(TAG, "RGB LED off");
}

void app_main(void)
{
    lcd_init();
    board_led_off();
    screenbox_run();
}
