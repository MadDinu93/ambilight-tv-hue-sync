"""Constants for Ambilight TV + Hue Sync."""

DOMAIN = "ambilight_hue_stream"

CONF_TV_HOST = "tv_host"
CONF_TV_NAME = "tv_name"  # as the TV calls itself, for the panel
CONF_TV_USER = "tv_user"
CONF_TV_PASS = "tv_pass"
CONF_TV_API = "tv_api"  # how to talk to a TV that is not a Google TV (see tv.py); missing for the others
CONF_HUE_HOST = "hue_host"
CONF_HUE_USER = "hue_user"
CONF_HUE_CLIENTKEY = "hue_clientkey"
CONF_HUE_APPID = "hue_appid"
CONF_ENT_ID = "entertainment_id"
CONF_ADB = "adb_source"
CONF_HUE_CERT = "hue_cert_sha256"  # SHA-256 of the bridge's certificate, saved at setup and checked on every request

# Options (Settings -> Devices & services -> Configure)
OPT_AUTO = "auto_mode"
AUTO_OFF, AUTO_TV_ON, AUTO_HDMI = "off", "tv_on", "hdmi"
# TV inputs that can pick a preset by themselves; options are stored as "preset_<key>".
SOURCE_KEYS = ("hdmi1", "hdmi2", "hdmi3", "hdmi4", "app", "other")
OPT_PRESET_PREFIX = "preset_"
# What the lights do while a film is paused: the media players to follow (none = off), and what the lights show then:
# the screen (dimmed), a white, a color, or what they did before the sync. Brightness in %, saturation as a share of the
# preset's (%, only for the screen).
OPT_PAUSE = ("pause_players", "pause_mode", "pause_brightness", "pause_saturation", "pause_kelvin", "pause_color")
OPT_PAUSE_PLAYERS, OPT_PAUSE_MODE, OPT_PAUSE_BRIGHTNESS, OPT_PAUSE_SATURATION, OPT_PAUSE_KELVIN, OPT_PAUSE_COLOR = OPT_PAUSE
PAUSE_MODES = PAUSE_DIM, PAUSE_WHITE, PAUSE_COLOR, PAUSE_BEFORE = ("dim", "white", "color", "before")
PAUSE_DEFAULTS = {OPT_PAUSE_MODE: PAUSE_DIM, OPT_PAUSE_BRIGHTNESS: 40, OPT_PAUSE_SATURATION: 80, OPT_PAUSE_KELVIN: 2700, OPT_PAUSE_COLOR: "#ff9650"}
PAUSE_LIMITS = {OPT_PAUSE_BRIGHTNESS: (5, 100), OPT_PAUSE_SATURATION: (0, 150), OPT_PAUSE_KELVIN: (2000, 6500)}
# They have a pause button, but only tell whether the TV is on.
NO_PAUSE_PLATFORMS = ("androidtv_remote", "braviatv", "philips_js", "samsungtv")
# The app of a Philips TV that shows an input or a channel. Over ADB the TV then goes between "playing" and "off" all the
# time, whatever the box on that input does.
TV_INPUT_APP = "org.droidtv.playtv"
PAUSE_DELAY_S = 0.1  # skips a pause that a player reports only for a moment; a longer false one is softened by the fade
PAUSE_FADE_S = 0.5

# Preset tunables: key -> (min, max, step)
TUNABLES = {
    "brightness": (5, 100, 1),  # %
    "saturation": (0.5, 2.0, 0.05),  # x
    "smoothing_color": (0, 1500, 10),  # ms
    "smoothing_brightness": (0, 2000, 10),  # ms
    "spread": (0.2, 2.0, 0.05),  # how far around a light's position the screen is sampled
    "gain": (1.0, 4.0, 0.1),  # x, Ambilight measured values are low (often 20-60/255)
    "curve": (0.4, 1.0, 0.05),  # exponent on brightness; < 1 lifts dark scenes
    "min_brightness": (0, 30, 1),  # %
    "zone_count": (1, 8, 1),  # pixels averaged along the light's side in "some" zone mode
    "native_delay": (0, 100, 5),  # % of the TV's own Ambilight+Hue lag to emulate
}
TUNABLE_FALLBACK = {"zone_count": 3, "native_delay": 0}

# Which screen pixels a light follows (see zones.py).
ZONE_MODES = ("smooth", "nearest", "some", "side", "native")
# "standard" = the two smoothing sliders; "native" (experimental) = the TV's own temporal filter
# (see streamer._NativeFilter).
SMOOTHING_MODES = ("standard", "native")

# Non-Hue lights are driven with light.turn_on, so they are rate limited.
EXTRA_LIGHT_DEFAULTS = {"x": 1.0, "z": 0.0, "update_hz": 5.0, "transition": 0.3}
# Extra smoothing of the colors sent to a non-Hue light (time constant in s); "auto" = 0.2 for color lights, 0.8 for white-only ones.
EXTRA_SMOOTHING = {"auto": None, "fast": 0.1, "normal": 0.3, "slow": 0.8}
# Whether a non-Hue light gets its color and brightness in separate commands; "auto" = only IKEA lights on Zigbee.
EXTRA_SEPARATE = ("auto", "on", "off")
# Whether small changes are sent to a non-Hue color light too, instead of only visible steps; "auto" = lights on FINE_PLATFORMS.
EXTRA_FINE_STEPS = ("auto", "on", "off")
FINE_PLATFORMS = ("esphome",)  # they fade every command themselves and do not flicker with many small ones
# An ESPHome light with an effect of this name smooths the colors on the device, so it is used by itself. Only on ESPHome:
# on cheap RGB controllers "Smooth" is a show that cycles through all colors.
SMOOTH_EFFECT = "Smooth"
# What suits a non-Hue light whatever the preset, so it is the same in all of them. Its place on the screen is not.
EXTRA_LIGHT_OWN = ("update_hz", "transition", "max_saturation", "smoothing", "separate", "fine_steps")
# Lights that reach Home Assistant over a Zigbee-like mesh: commands are queued and acknowledged one by one, so they do not
# keep up with more than a few updates per second (measured on IKEA panels via Zigbee2MQTT: 10 Hz builds a backlog).
MESH_PLATFORMS = ("mqtt", "zha", "deconz", "matter", "tradfri", "zigbee")
MESH_MAX_HZ = 5.0
ZIGBEE_PLATFORMS = ("mqtt", "zha", "deconz")
EXTRA_LIGHT_MAX_HZ = 10.0
# Plain on/off lights: brightness (0-255) at which they switch on / off, and the shortest time between two switches.
# One shared threshold would make them (and any relay behind them) chatter when a scene hovers around it.
ONOFF_ON, ONOFF_OFF = 48, 28
ONOFF_MIN_S = 3.0

# Where colors come from: raw video edges, or the TV's own Ambilight output (its selected style).
SOURCES = ("video", "tv_style")
DARK_LEVEL = 0.03  # sampled brightness (0..1) below which a light counts as "dark"
# Below this sampled brightness a colour is mostly 8-bit noise, so it fades to neutral (the TV does the
# same below 5 % after gamma, which is ~24/255 at the Native gain).
CHROMA_FULL_LEVEL = 0.095
# "Ambilight on dark content" (same Off/Low/Medium/High as the TV setting, which the TV does not
# expose, so every preset has its own): glow level in % when the screen edge is (near) black.
DARK_CONTENT_LEVELS = {"off": 0, "low": 3, "medium": 7, "high": 12}

# "TV Ambilight Style" presets: this firmware no longer exposes the TV's Ambilight LED output
# (/ambilight/processed is all zeros, /currentconfiguration always "OFF"), so the selected style
# is read from the TV settings menu and emulated on the raw video colors.
TV_MENU_STYLE = 2130968783  # parent node; data.activenode_id = active category
TV_MENU_CATEGORIES = {2130968788: "video", 2130968785: "audio", 2130968786: "color", 2130968789: "off"}
TV_MENU_VIDEO_STYLE = 2130968788  # selected_item: 1 Standard, 2 Cinema, 3 Sports, 5 Game
TV_MENU_BRIGHTNESS = 2130968780  # 0..10
TV_MENU_SATURATION = 2130968782  # -2..2
TV_STYLE_POLL_S = 5  # how often it is read while streaming (the TV does not announce every change of it)
TV_STYLE_QUICK_S, TV_STYLE_QUICK_FOR_S = 1, 20  # and for a while after a change, because more changes often follow
TV_BACKOFF_MAX_S = 15  # longest pause between requests to a TV that does not answer
TV_WAKE_S = 3  # the same while automatic start is on, so that the lights follow soon after the TV is switched on
TV_COLOR_SENSOR_S = 10  # the TV color sensor changes at most this often: every change is a row in the database
# How long the TV has to stay on another input before it counts. Opening the TV's home screen or menu for a moment looks
# like "app" (seen: mostly 5-15 s), which must not stop the sync or change the preset, so leaving HDMI takes longer.
INPUT_SETTLE_S = 2
INPUT_LEAVE_HDMI_S = 15
CHANNEL_REFRESH_S = 30  # how often the light positions are re-read from the bridge (while streaming or the panel is open)
POWER_MISSING_S = 60  # a TV that does not tell its power state is not asked for it again for this long
BLACK_OFF_S = 180  # such a TV may keep answering in standby, with only black: after this long it counts as off
POWER_CHECK_S = 5  # while streaming: how often the TV is asked whether it went to standby
TV_GONE_S = 30  # no answer at all from the TV for this long: it is off, or it has got another IP address
TV_SEARCH_S = 60  # how often it is looked for then
TV_OTHER_S = 3600  # another TV that did not know our pairing is not asked again for this long
AUTO_RETRY_S = (15, 30, 60, 120, 300)  # pauses between attempts when an automatic start did not get through
# Emulation of the TV's Follow video styles.
TV_VIDEO_STYLES = {
    1: {"name": "Standard", "smoothing_color": 150, "smoothing_brightness": 300, "gain": 2.2, "curve": 0.7, "saturation": 1.0},
    2: {"name": "Cinema", "smoothing_color": 400, "smoothing_brightness": 700, "gain": 1.8, "curve": 0.8, "saturation": 0.9},
    3: {"name": "Sports", "smoothing_color": 60, "smoothing_brightness": 120, "gain": 2.6, "curve": 0.65, "saturation": 1.25},
    5: {"name": "Game", "smoothing_color": 40, "smoothing_brightness": 90, "gain": 2.6, "curve": 0.65, "saturation": 1.2},
}
TV_STYLE_DEFAULT = {"category": "video", "style": 1, **TV_VIDEO_STYLES[1], "brightness_factor": 1.0}

DEFAULT_PRESETS = {
    # Follows the TV's own Ambilight style (Follow video / audio / color...); only min/max brightness apply.
    "tv_style": {"name": "TV Ambilight Style", "source": "tv_style", "dark_content": "off", "brightness": 100,
                 "saturation": 1.0, "smoothing_color": 100, "smoothing_brightness": 220, "spread": 0.7,
                 "gain": 1.0, "curve": 1.0, "min_brightness": 0, "extra_lights": []},
    # Mimics the TV's own Ambilight+Hue: its 10 edge zones, ~2.35x brightness gain, its gamma (which already deepens colours) and
    # (optionally, native_delay) its slow Hue transitions, as measured on one TV firmware. Off by default:
    # at 100 % the lights trail the picture by up to about 2 s, which looks like a fault.
    "native": {"name": "Native", "source": "video", "dark_content": "low", "brightness": 100, "saturation": 1.0,
               "smoothing_color": 160, "smoothing_brightness": 160, "spread": 0.7, "gain": 2.35, "curve": 1.0,
               "min_brightness": 5, "zone_mode": "native", "native_delay": 0, "smoothing_mode": "native", "extra_lights": []},
    "movie": {"name": "Movie", "source": "video", "dark_content": "low", "brightness": 70, "saturation": 1.0,
              "smoothing_color": 250, "smoothing_brightness": 450, "spread": 0.8, "gain": 2.0, "curve": 0.75,
              "min_brightness": 2, "extra_lights": []},
    "movie_intensive": {"name": "Movie Intensive", "source": "video", "dark_content": "low", "brightness": 100,
                        "saturation": 1.25, "smoothing_color": 150, "smoothing_brightness": 300, "spread": 0.6,
                        "gain": 2.8, "curve": 0.65, "min_brightness": 3, "extra_lights": []},
    "game": {"name": "Game", "source": "video", "dark_content": "low", "brightness": 90, "saturation": 1.0,
             "smoothing_color": 100, "smoothing_brightness": 220, "spread": 0.7, "gain": 2.2, "curve": 0.7,
             "min_brightness": 3, "extra_lights": []},
    "game_intensive": {"name": "Game Intensive", "source": "video", "dark_content": "medium", "brightness": 100,
                       "saturation": 1.3, "smoothing_color": 40, "smoothing_brightness": 90, "spread": 0.5,
                       "gain": 3.0, "curve": 0.6, "min_brightness": 5, "extra_lights": []},
    "relax": {"name": "Relax", "source": "video", "dark_content": "medium", "brightness": 45, "saturation": 0.9,
              "smoothing_color": 800, "smoothing_brightness": 1200, "spread": 1.5, "gain": 1.6, "curve": 0.8,
              "min_brightness": 5, "extra_lights": []},
}
FIRST_PRESETS = ("tv_style", "native")  # at the top of the list, also for presets saved in another order
DEFAULTS_VERSION = 3  # bump when a new default preset is added, so existing installs get it once
DEFAULT_ACTIVE = "game"

SEND_HZ = 50
TV_GIVEUP_S = 15
ADB_PORT = 5555
PANEL_URL = "ambilight-hue"
STATIC_URL = "/ambilight_hue_stream_static"
