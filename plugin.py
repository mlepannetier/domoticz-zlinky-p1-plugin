"""
<plugin key="ZLinkyP1" name="ZLinky P1 Smart Meter" author="Morvan LEPANNETIER" version="1.0.2">
    <description>
        ZLinky standard-mode MQTT bridge to a Domoticz P1 Smart Meter.
    </description>
    <params>
        <param field="Mode1" label="MQTT Broker" width="200px" default="192.0.2.10"/>
        <param field="Mode2" label="MQTT Port" width="75px" default="1883"/>
        <param field="Mode3" label="MQTT Topic" width="300px" default="zigbee/YOUR_ZLINKY_DEVICE_ID"/>
        <param field="Username" label="MQTT Username" width="200px"/>
        <param field="Password" label="MQTT Password" width="200px" password="true"/>
        <param field="Mode4" label="Power field (apparent_power or active_power)" width="200px" default="apparent_power"/>
        <param field="Mode5" label="Update interval (s)" width="75px" default="30"/>
        <param field="Mode6" label="Smoothing window (s, 0 = off)" width="75px" default="0"/>
    </params>
</plugin>
"""

# ZLinky P1 Smart Meter plugin for Domoticz
# Reads a Zigbee2MQTT JSON topic and updates one Domoticz P1 Smart Meter.
#
# MQTT settings, power field, update interval and smoothing are configured in
# the Domoticz hardware page; the constants below are only fallback defaults.
# Default tariff mapping follows the ZLinky standard-mode documentation:
# EASF01 -> HC (Usage1), EASF02 -> HP (Usage2).
# Verify by observing which index increments during known HP/HC periods.

import json
import time
import threading
from collections import deque
from queue import Queue, Empty

import Domoticz

try:
    import paho.mqtt.client as mqtt
except ImportError:
    mqtt = None


# ------------------------- Configuration -------------------------

MQTT_HOST = "192.0.2.10"
MQTT_PORT = 1883
MQTT_USERNAME = "YOUR_MQTT_USERNAME"
MQTT_PASSWORD = "PUT_YOUR_MQTT_PASSWORD_HERE"
MQTT_TOPIC = "zigbee/YOUR_ZLINKY_DEVICE_ID"
MQTT_CLIENT_ID = "domoticz-zlinky-p1"

DEVICE_NAME = "Linky ZLinky P1"
DEVICE_UNIT = 1

# Domoticz P1 expects:
# USAGE1;USAGE2;RETURN1;RETURN2;CONS;PROD
# Energy counters must be cumulative Wh integers.
#
# CONS source: ZLinky apparent_power (SINSTS, instantaneous VA), which gives a
# smooth curve. "active_power" (CCASN) is a 10-min averaged W value that makes
# the graph spiky. Set to None to report 0.
POWER_FIELD = "apparent_power"

# The last valid report is re-sent to Domoticz every UPDATE_INTERVAL_SECONDS so
# that every 5-min graph window gets a sample (no drops to 0 between reports).
UPDATE_INTERVAL_SECONDS = 30

# The ZLinky only refreshes its HC/HP indexes occasionally, which gives spiky
# power on the Domoticz graph. When enabled, the indexes sent to Domoticz ramp
# linearly between reports (at most MAX_RAMP_SECONDS).
INTERPOLATE_INDEXES = True
MAX_RAMP_SECONDS = 1800

# Moving average of CONS over this many seconds (0 = disabled).
SMOOTHING_SECONDS = 0

# ZLinky standard mode / HP-HC mapping (must be validated on the installation).
HC_FIELD = "current_tier1_summ_delivered"  # EASF01, kWh
HP_FIELD = "current_tier2_summ_delivered"  # EASF02, kWh

HEARTBEAT_SECONDS = 5
RECONNECT_DELAY_SECONDS = 5

# ----------------------- End configuration -----------------------


class BasePlugin:
    def __init__(self):
        self.client = None
        self.message_queue = Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.last_payload_time = 0
        self.connected = False
        self.last_values = None
        self.last_log_time = 0
        self.latest_payload = None
        self.index_prev = None
        self.index_last = None
        self.last_update_time = 0
        self.power_samples = deque(maxlen=1000)

    def load_parameters(self):
        global MQTT_HOST, MQTT_PORT, MQTT_TOPIC, MQTT_USERNAME, MQTT_PASSWORD
        global POWER_FIELD, UPDATE_INTERVAL_SECONDS, SMOOTHING_SECONDS

        def text(key, default):
            value = str(Parameters.get(key, "")).strip()
            return value if value else default

        def number(key, default):
            try:
                value = float(str(Parameters.get(key, "")).strip())
                return value if value >= 0 else default
            except ValueError:
                return default

        MQTT_HOST = text("Mode1", MQTT_HOST)
        MQTT_PORT = int(number("Mode2", MQTT_PORT))
        MQTT_TOPIC = text("Mode3", MQTT_TOPIC)
        MQTT_USERNAME = text("Username", MQTT_USERNAME)
        MQTT_PASSWORD = str(Parameters.get("Password", "")) or MQTT_PASSWORD
        POWER_FIELD = text("Mode4", POWER_FIELD)
        UPDATE_INTERVAL_SECONDS = number("Mode5", UPDATE_INTERVAL_SECONDS)
        SMOOTHING_SECONDS = number("Mode6", SMOOTHING_SECONDS)

    def onStart(self):
        Domoticz.Log("ZLinky P1: starting")
        self.load_parameters()
        if mqtt is None:
            Domoticz.Error(
                "ZLinky P1: Python module paho-mqtt is missing. "
                "Install it in the Python environment used by Domoticz."
            )
            return

        if DEVICE_UNIT not in Devices:
            Domoticz.Device(
                Name=DEVICE_NAME,
                Unit=DEVICE_UNIT,
                Type=250,
                Subtype=1
            ).Create()

        try:
            try:
                # paho-mqtt 2.x, compatibility mode for callbacks written for 1.x
                self.client = mqtt.Client(
                    callback_api_version=mqtt.CallbackAPIVersion.VERSION1,
                    client_id=MQTT_CLIENT_ID,
                    protocol=mqtt.MQTTv311
                )
            except (AttributeError, TypeError):
                # paho-mqtt 1.x
                self.client = mqtt.Client(
                    client_id=MQTT_CLIENT_ID,
                    clean_session=True,
                    protocol=mqtt.MQTTv311
                )

            if MQTT_USERNAME:
                self.client.username_pw_set(MQTT_USERNAME, MQTT_PASSWORD)

            self.client.on_connect = self.on_mqtt_connect
            self.client.on_disconnect = self.on_mqtt_disconnect
            self.client.on_message = self.on_mqtt_message
            self.client.reconnect_delay_set(
                min_delay=RECONNECT_DELAY_SECONDS,
                max_delay=60
            )
            self.client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=60)
            self.client.loop_start()
        except Exception as exc:
            Domoticz.Error("ZLinky P1: MQTT initialization failed: " + str(exc))

    def onStop(self):
        Domoticz.Log("ZLinky P1: stopping")
        if self.client is not None:
            try:
                self.client.loop_stop()
                self.client.disconnect()
            except Exception:
                pass
        self.stop_event.set()

    def onHeartbeat(self):
        # Domoticz device updates are performed here, in the plugin thread.
        now = time.time()

        try:
            try:
                while True:
                    arrival, payload = self.message_queue.get_nowait()
                    self.record_payload(arrival, payload)
            except Empty:
                pass

            # Re-send the last valid report periodically to keep the graph smooth.
            if self.latest_payload is None:
                return
            if now - self.last_update_time < UPDATE_INTERVAL_SECONDS:
                return

            hc_kwh, hp_kwh = self.current_indexes(now)

            # kWh -> Wh integer, as required by Domoticz P1.
            usage1_hc = int(round(hc_kwh * 1000))
            usage2_hp = int(round(hp_kwh * 1000))

            cons_w = int(round(self.current_power(now)))

            # No production index is reported for this consumption-only setup.
            svalue = "{};{};0;0;{};0".format(
                usage1_hc, usage2_hp, cons_w
            )

            if DEVICE_UNIT in Devices:
                Devices[DEVICE_UNIT].Update(nValue=0, sValue=svalue)
                self.last_update_time = now
                if now - self.last_log_time >= 60:
                    Domoticz.Log(
                        "ZLinky P1: updated HC={} Wh, HP={} Wh, CONS={} "
                        "(source={})".format(
                            usage1_hc, usage2_hp, cons_w, POWER_FIELD
                        )
                    )
                    self.last_log_time = now
        except (TypeError, ValueError, OverflowError) as exc:
            Domoticz.Error("ZLinky P1: invalid MQTT values: " + str(exc))

    def record_payload(self, arrival, payload):
        self.latest_payload = payload
        if POWER_FIELD:
            self.power_samples.append((
                arrival,
                self.as_nonnegative_number(payload.get(POWER_FIELD, 0))
            ))

        hc = self.as_nonnegative_number(payload.get(HC_FIELD))
        hp = self.as_nonnegative_number(payload.get(HP_FIELD))
        last = self.index_last
        if last is not None and (hc, hp) == (last[1], last[2]):
            return
        # A counter going backwards means a reset: do not interpolate across it.
        if last is not None and (hc < last[1] or hp < last[2]):
            self.index_prev = None
        else:
            self.index_prev = last
        self.index_last = (arrival, hc, hp)

    def current_indexes(self, now):
        # The ZLinky refreshes its energy indexes only occasionally, which makes
        # Domoticz compute spiky power from the counter deltas. Ramp linearly from
        # the previous report to the latest one instead (delay = one report period).
        arrival, hc, hp = self.index_last
        prev = self.index_prev
        if prev is None or not INTERPOLATE_INDEXES:
            return hc, hp
        ramp = min(arrival - prev[0], MAX_RAMP_SECONDS)
        if ramp <= 0:
            return hc, hp
        frac = min(1.0, max(0.0, (now - arrival) / ramp))
        return (prev[1] + (hc - prev[1]) * frac,
                prev[2] + (hp - prev[2]) * frac)

    def current_power(self, now):
        if not self.power_samples:
            return 0
        if SMOOTHING_SECONDS <= 0:
            return self.power_samples[-1][1]
        while len(self.power_samples) > 1 and \
                now - self.power_samples[0][0] > SMOOTHING_SECONDS:
            self.power_samples.popleft()
        return sum(w for _, w in self.power_samples) / len(self.power_samples)

    @staticmethod
    def as_nonnegative_number(value):
        number = float(value)
        if number < 0:
            raise ValueError("negative energy value")
        return number

    def on_mqtt_connect(self, client, userdata, flags, rc):
        if rc == 0:
            self.connected = True
            Domoticz.Log("ZLinky P1: connected to MQTT")
            client.subscribe(MQTT_TOPIC, qos=0)
        else:
            self.connected = False
            Domoticz.Error("ZLinky P1: MQTT connection refused, code {}".format(rc))

    def on_mqtt_disconnect(self, client, userdata, rc):
        self.connected = False
        if rc != 0:
            Domoticz.Log("ZLinky P1: MQTT disconnected; reconnect will be attempted")

    def on_mqtt_message(self, client, userdata, message):
        try:
            payload = json.loads(message.payload.decode("utf-8"))
            if not isinstance(payload, dict):
                return

            # Ignore partial/unusable reports instead of overwriting counters.
            if HC_FIELD not in payload or HP_FIELD not in payload:
                return

            hc = self.as_nonnegative_number(payload[HC_FIELD])
            hp = self.as_nonnegative_number(payload[HP_FIELD])
            self.as_nonnegative_number(hc)
            self.as_nonnegative_number(hp)

            # Preserve the latest complete report. Paho callback runs off-thread;
            # only queue data here and update Domoticz in onHeartbeat().
            self.message_queue.put((time.time(), payload))
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            Domoticz.Error("ZLinky P1: unable to parse MQTT message: " + str(exc))


global _plugin
_plugin = BasePlugin()


def onStart():
    _plugin.onStart()


def onStop():
    _plugin.onStop()


def onHeartbeat():
    _plugin.onHeartbeat()
