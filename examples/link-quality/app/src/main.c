/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * Link quality, one node: sends numbered 802.15.4 frames, counts the ones it hears, and scans a
 * channel's energy. The test drives both nodes over their shells:
 *
 *   link scan <channel> <samples>              energy on the channel, 1 ms a sample
 *   link listen <channel> <run>                start counting the frames of a run
 *   link send <channel> <run> <count> <dbm>    send a run's frames, 5 ms apart
 *   link report                                what was heard since `listen`
 */

#include <errno.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>

#include <zephyr/device.h>
#include <zephyr/kernel.h>
#include <zephyr/net/ieee802154_radio.h>
#include <zephyr/net/net_core.h>
#include <zephyr/net/net_pkt.h>
#include <zephyr/shell/shell.h>
#include <zephyr/sys/byteorder.h>
#include <zephyr/sys/util.h>

#define PAN_ID     0x4C51 /* "LQ" */
#define MAGIC      0x4C51484CU
#define MAX_FRAMES 256
#define GAP_MS     5

/* Energy bins of 5 dB: [-110, -105), ... */
#define BIN_DB    5
#define BIN_FLOOR (-110)
#define BINS      24

/* A data frame to everyone on our PAN: short addresses, no acknowledgement asked for. */
struct __packed frame {
	uint16_t fcf;
	uint8_t seq;
	uint16_t pan;
	uint16_t dst;
	uint16_t src;
	uint32_t magic;
	uint16_t run;
	uint16_t index;
	uint8_t pad[20];
};

static const struct device *const radio = DEVICE_DT_GET(DT_CHOSEN(zephyr_ieee802154));
static const struct ieee802154_radio_api *api;

static struct k_spinlock lock; /* what was heard: written by the driver's receive thread */
static bool listening;
static uint16_t heard_run;
static uint8_t heard_channel;
static uint16_t heard_count;
static uint8_t heard_bits[MAX_FRAMES / 8];
static int8_t heard_rssi[MAX_FRAMES];

static K_SEM_DEFINE(scanned, 0, 1);
static volatile int16_t scan_dbm;

static uint32_t bins[BINS];
static uint8_t bits[MAX_FRAMES / 8];
static int8_t rssi[MAX_FRAMES];

/* The raw-mode driver hands every frame it receives to this. */
int net_recv_data(struct net_if *iface, struct net_pkt *pkt)
{
	struct frame f;

	ARG_UNUSED(iface);

	net_pkt_cursor_init(pkt);
	if (net_pkt_get_len(pkt) >= sizeof(f) && net_pkt_read(pkt, &f, sizeof(f)) == 0 &&
	    sys_le32_to_cpu(f.magic) == MAGIC) {
		uint16_t index = sys_le16_to_cpu(f.index);
		k_spinlock_key_t key = k_spin_lock(&lock);

		if (listening && sys_le16_to_cpu(f.run) == heard_run && index < MAX_FRAMES &&
		    !(heard_bits[index / 8] & BIT(index % 8))) {
			heard_bits[index / 8] |= BIT(index % 8);
			heard_rssi[heard_count++] =
				CLAMP(net_pkt_ieee802154_rssi_dbm(pkt), INT8_MIN, INT8_MAX);
		}
		k_spin_unlock(&lock, key);
	}
	net_pkt_unref(pkt);
	return 0;
}

/* The driver hands acknowledgements to this. We ask for none. */
enum net_verdict ieee802154_handle_ack(struct net_if *iface, struct net_pkt *pkt)
{
	ARG_UNUSED(iface);
	ARG_UNUSED(pkt);
	return NET_CONTINUE;
}

static int number(const struct shell *sh, const char *text, long min, long max, long *out)
{
	char *end;
	long v = strtol(text, &end, 10);

	if (*text == '\0' || *end != '\0' || v < min || v > max) {
		shell_error(sh, "error: %s is not a number from %ld to %ld", text, min, max);
		return -EINVAL;
	}
	*out = v;
	return 0;
}

static int tune(const struct shell *sh, long channel)
{
	int err = api->set_channel(radio, channel);

	err = err ? err : api->start(radio);
	if (err) {
		shell_error(sh, "error: channel %ld: %d", channel, err);
	}
	return err;
}

static void scan_done(const struct device *dev, int16_t max_ed)
{
	ARG_UNUSED(dev);
	scan_dbm = max_ed;
	k_sem_give(&scanned);
}

static int cmd_scan(const struct shell *sh, size_t argc, char **argv)
{
	long channel, samples;
	uint32_t failed = 0;

	if (number(sh, argv[1], 11, 26, &channel) || number(sh, argv[2], 1, 2000, &samples) ||
	    tune(sh, channel)) {
		return -EINVAL;
	}
	memset(bins, 0, sizeof(bins));
	for (long i = 0; i < samples; i++) {
		k_sem_reset(&scanned);
		if (api->ed_scan(radio, 1, scan_done) || k_sem_take(&scanned, K_MSEC(100)) ||
		    scan_dbm == SHRT_MAX) {
			failed++;
			continue;
		}
		bins[CLAMP((scan_dbm - BIN_FLOOR) / BIN_DB, 0, BINS - 1)]++;
	}
	shell_fprintf(sh, SHELL_NORMAL, "scanned channel=%ld samples=%ld failed=%u energy=", channel,
		      samples, failed);
	for (int i = 0; i < BINS; i++) {
		if (bins[i]) {
			shell_fprintf(sh, SHELL_NORMAL, "%d:%u,", BIN_FLOOR + i * BIN_DB, bins[i]);
		}
	}
	shell_fprintf(sh, SHELL_NORMAL, ";\n");
	return 0;
}

static int cmd_listen(const struct shell *sh, size_t argc, char **argv)
{
	long channel, run;

	if (number(sh, argv[1], 11, 26, &channel) || number(sh, argv[2], 0, UINT16_MAX, &run) ||
	    tune(sh, channel)) {
		return -EINVAL;
	}
	K_SPINLOCK(&lock) {
		heard_run = run;
		heard_channel = channel;
		heard_count = 0;
		memset(heard_bits, 0, sizeof(heard_bits));
		listening = true;
	}
	shell_print(sh, "listening channel=%ld run=%ld;", channel, run);
	return 0;
}

static int cmd_send(const struct shell *sh, size_t argc, char **argv)
{
	long channel, run, count, dbm;
	uint32_t failed = 0;
	struct net_pkt *pkt;
	struct frame f = {
		.fcf = sys_cpu_to_le16(0x8841), /* data, one PAN id, short addresses */
		.pan = sys_cpu_to_le16(PAN_ID),
		.dst = sys_cpu_to_le16(0xFFFF),
		.src = sys_cpu_to_le16(0x0001),
		.magic = sys_cpu_to_le32(MAGIC),
	};

	if (number(sh, argv[1], 11, 26, &channel) || number(sh, argv[2], 0, UINT16_MAX, &run) ||
	    number(sh, argv[3], 1, MAX_FRAMES, &count) || number(sh, argv[4], -40, 20, &dbm)) {
		return -EINVAL;
	}
	if (api->set_txpower(radio, dbm)) {
		shell_error(sh, "error: the radio can't send at %ld dBm", dbm);
		return -EINVAL;
	}
	if (tune(sh, channel)) {
		return -EIO;
	}
	pkt = net_pkt_alloc_with_buffer(NULL, sizeof(f), NET_AF_UNSPEC, 0, K_MSEC(100));
	if (pkt == NULL) {
		shell_error(sh, "error: no packet buffer");
		return -ENOMEM;
	}
	f.run = sys_cpu_to_le16(run);
	net_buf_add(pkt->buffer, sizeof(f));
	for (long i = 0; i < count; i++) {
		f.seq = i;
		f.index = sys_cpu_to_le16(i);
		memcpy(pkt->buffer->data, &f, sizeof(f));
		/* Without listening first: politeness would hide a busy channel as silence. */
		if (api->tx(radio, IEEE802154_TX_MODE_DIRECT, pkt, pkt->buffer)) {
			failed++;
		}
		k_msleep(GAP_MS);
	}
	net_pkt_unref(pkt);
	shell_print(sh, "sent channel=%ld run=%ld count=%ld failed=%u;", channel, run, count,
		    failed);
	return 0;
}

static int cmp_i8(const void *a, const void *b)
{
	return *(const int8_t *)a - *(const int8_t *)b;
}

static int cmd_report(const struct shell *sh, size_t argc, char **argv)
{
	uint16_t run = 0, count = 0;
	uint8_t channel = 0;

	K_SPINLOCK(&lock) {
		listening = false;
		run = heard_run;
		channel = heard_channel;
		count = heard_count;
		memcpy(bits, heard_bits, sizeof(bits));
		memcpy(rssi, heard_rssi, sizeof(rssi));
	}
	qsort(rssi, count, sizeof(rssi[0]), cmp_i8);
	shell_fprintf(sh, SHELL_NORMAL, "heard channel=%u run=%u count=%u rssi=%d frames=", channel,
		      run, count, count ? rssi[count / 2] : 0);
	for (size_t i = 0; i < sizeof(bits); i++) {
		shell_fprintf(sh, SHELL_NORMAL, "%02x", bits[i]);
	}
	shell_fprintf(sh, SHELL_NORMAL, ";\n");
	return 0;
}

SHELL_STATIC_SUBCMD_SET_CREATE(link_cmds,
	SHELL_CMD_ARG(scan, NULL, "<channel> <samples>", cmd_scan, 3, 0),
	SHELL_CMD_ARG(listen, NULL, "<channel> <run>", cmd_listen, 3, 0),
	SHELL_CMD_ARG(send, NULL, "<channel> <run> <count> <dbm>", cmd_send, 5, 0),
	SHELL_CMD_ARG(report, NULL, "what was heard since listen", cmd_report, 1, 0),
	SHELL_SUBCMD_SET_END);
SHELL_CMD_REGISTER(link, &link_cmds, "802.15.4 link quality", NULL);

static int radio_init(void)
{
	struct ieee802154_filter filter = {.pan_id = PAN_ID};

	if (!device_is_ready(radio)) {
		return -ENODEV;
	}
	api = radio->api;
	return api->filter(radio, true, IEEE802154_FILTER_TYPE_PAN_ID, &filter);
}

/* Before the shell's threads run, so no command finds the radio not set up. */
SYS_INIT(radio_init, APPLICATION, 99);

int main(void)
{
	return 0;
}
