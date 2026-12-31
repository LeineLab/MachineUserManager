#!/usr/bin/python3
# -*- coding: utf-8 -*-

import logging
from pn532pi import Pn532I2c, Pn532, pn532
import nfc_poller
from RPLCD import i2c
import time
import RPi.GPIO as GPIO
from math import ceil
from importlib import import_module
from mqtt_notify import MqttNotify
import callbacks

logging.basicConfig()
logging.getLogger().setLevel(logging.INFO)



class _CallbacksWithDefaults:
    """Use user_callbacks, falling back to the default (no-op) callbacks.

    An outdated user_callbacks.py that lacks a newer callback would otherwise
    raise AttributeError on the first call of that event.
    """

    def __init__(self, user_module, default_module):
        self._user = user_module
        self._default = default_module

    def __getattr__(self, name):
        try:
            return getattr(self._user, name)
        except AttributeError:
            logging.debug("user_callbacks does not define %s, using default", name)
            return getattr(self._default, name)


try:
    import user_callbacks

    callbacks = _CallbacksWithDefaults(user_callbacks, callbacks)
except ImportError:
    logging.info("No user_callbacks available, using defaults")

from config import *

try:
    from user_config import *
except ImportError:
    logging.info("No user_config available, using defaults")

lang = import_module("languages.{}".format(UI_LANGUAGE))
import makerspaceapi

makerspaceapi.api.configure(
    machine=MACHINE_NAME,
    api_url=API_URL,
    api_token=API_TOKEN,
)

pni2c = Pn532I2c(1)
nfc = Pn532(pni2c)
nfc.begin()
nfc.setPassiveActivationRetries(nfc_poller.ACTIVATION_RETRIES)
nfc.SAMConfig()
nfc_reader = nfc_poller.NfcPoller(nfc)
nfc_reader.start()

GPIO.setmode(GPIO.BCM)

lcd = i2c.CharLCD("PCF8574", 0x27, port=1, charmap="A00", cols=20, rows=4)

notify = None
try:
    notify = MqttNotify(
        host=MQTT_HOST,
        username=MQTT_USERNAME,
        password=MQTT_PASSWORD,
        name=MQTT_DEVICE,
        manufacturer=MQTT_MFC,
        model=MQTT_MODEL,
    )
except NameError:
    logging.info("MQTT_HOST not defined, not setting up MQTT notifier.")

do_cancel = False
do_confirm = False
job_is_running = False
machine_is_on = False


# Interrupt functions
def INT_cancel(channel):
    global do_cancel
    do_cancel = True


def INT_confirm(channel):
    global do_confirm
    do_confirm = True


def INT_state(channel):
    global job_is_running
    job_is_running = GPIO.input(channel) != INVERT_STATE


def INT_on(channel):
    global machine_is_on
    machine_is_on = GPIO.input(channel) != INVERT_POWER


# SETUP GPIOS
logging.debug("Setting up GPIOs")
GPIO.setwarnings(False)  # May yield warnings on restart otherwise
GPIO.setup(MACHINE_PROT, GPIO.OUT)
try:
    GPIO.setup(LED_R, GPIO.OUT)
except NameError:
    logging.info("No GPIO defined for LED_R")
try:
    GPIO.setup(LED_Y, GPIO.OUT)
except:
    logging.info("No GPIO defined for LED_Y")
try:
    GPIO.setup(LED_G, GPIO.OUT)
except NameError:
    logging.info("No GPIO defined for LED_G")
try:
    GPIO.setup(ALARM, GPIO.OUT)
except NameError:
    logging.info("No GPIO defined for ALARM")
try:
    GPIO.setup(MACHINE_STATE, GPIO.IN, GPIO.PUD_UP)
except NameError:
    logging.info("No GPIO defined for MACHINE_STATE")
try:
    GPIO.setup(MACHINE_ON, GPIO.IN, GPIO.PUD_UP)
except NameError:
    logging.info("No GPIO defined for MACHINE_ON")
GPIO.setup(BTN_CONFIRM, GPIO.IN, GPIO.PUD_UP)
GPIO.setup(BTN_CANCEL, GPIO.IN, GPIO.PUD_UP)
try:
    GPIO.setup(LED_CANCEL, GPIO.OUT)
except NameError:
    logging.info("No GPIO defined for LED_CANCEL")
try:
    GPIO.setup(LED_CONFIRM, GPIO.OUT)
except NameError:
    logging.info("No GPIO defined for LED_CONFIRM")

logging.debug("Configuring interrupt routines")

GPIO.add_event_detect(
    BTN_CONFIRM,
    GPIO.FALLING if INVERT_BUTTONS else GPIO.RISING,
    callback=INT_confirm,
    bouncetime=300,
)
GPIO.add_event_detect(
    BTN_CANCEL,
    GPIO.FALLING if INVERT_BUTTONS else GPIO.RISING,
    callback=INT_cancel,
    bouncetime=300,
)

try:
    GPIO.add_event_detect(MACHINE_STATE, GPIO.BOTH, callback=INT_state, bouncetime=300)
except NameError:
    logging.info("No GPIO defined for MACHINE_STATE, not setting up interrupt")
try:
    GPIO.add_event_detect(MACHINE_ON, GPIO.BOTH, callback=INT_on, bouncetime=300)
except NameError:
    logging.info("No GPIO defined for MACHINE_ON, not setting up interrupt")

# Initial state
try:
    job_is_running = GPIO.input(MACHINE_STATE) != INVERT_STATE
except NameError:
    job_is_running = (
        False  # No pin for machine state defined, always assume no job is active
    )
try:
    machine_is_on = GPIO.input(MACHINE_ON) != INVERT_POWER
except NameError:
    machine_is_on = (
        True  # No pin for machine power defined, always assume machine is on
    )

uid = 0
price_once = 0
price_minute = 0
time_remaining = 0
credit = 0
username = "OVERRRIDE"
job_started = 0
last_state_change = 0
job_active = False
warning_sent = False
try:
    if OVERRIDE:
        logging.info("Override mode active")
except NameError:
    OVERRIDE = False

session_active = OVERRIDE


def set_red_led(state: bool):
    try:
        GPIO.output(LED_R, state != INVERT_LEDS)
    except NameError:
        logging.info("No pin defined for LED_R or INVERT_LEDS not set")
    except Exception as e:
        logging.exception("Error while setting pin LED_R")


def set_yellow_led(state):
    try:
        GPIO.output(LED_Y, state != INVERT_LEDS)
    except NameError:
        logging.info("No pin defined for LED_Y or INVERT_LEDS not set")
    except Exception as e:
        logging.exception("Error while setting pin LED_Y")


def set_green_led(state: bool):
    try:
        GPIO.output(LED_G, state != INVERT_LEDS)
    except NameError:
        logging.info("No pin defined for LED_G or INVERT_LEDS not set")
    except Exception:
        logging.exception("Error while setting pin LED_G")


def set_button_leds(confirm: bool, cancel: bool):
    try:
        GPIO.output(LED_CONFIRM, confirm != INVERT_BUTTON_LEDS)
    except NameError:
        logging.info("No pin defined for LED_CONFIRM or INVERT_BUTTON_LED not set")
    except Exception:
        logging.exception("Error while setting pin LED_CONFIRM")
    try:
        GPIO.output(LED_CANCEL, cancel != INVERT_BUTTON_LEDS)
    except NameError:
        logging.info("No pin defined for LED_CANCEL or INVERT_BUTTON_LED not set")
    except Exception:
        logging.exception("Error while setting pin LED_CANCEL")


def set_alarm(state: bool):
    try:
        GPIO.output(ALARM, state != INVERT_ALARM)
    except NameError:
        logging.info("No pin defined for ALARM or INVERT_ALARM not set")
    except Exception:
        logging.exception("Error while setting pin ALARM")


def set_protection(state: bool):
    GPIO.output(MACHINE_PROT, state == INVERT_PROT)
    # Don't fetch error here to avoid failing silently


def read_tag():
    return nfc_reader.get_int()


def unlock_machine():
    global session_active, warning_sent
    session_active = True
    set_protection(0)
    set_red_led(0)
    set_green_led(1)
    warning_sent = False


def lock_machine():
    global session_active
    session_active = False
    set_protection(1)
    set_red_led(1)
    set_green_led(0)
    set_yellow_led(0)


def countdown(t):
    for i in range(t):
        lcd.cursor_pos = (3, 19)
        lcd.write_string(str(5 - i))
        time.sleep(1)


def display_text(arr, REASON=""):
    i = 0
    padding = " " * 20
    for line in arr:
        lcd.cursor_pos = (i, 0)
        lcd.write_string(
            (
                line.format(
                    NAME=username,
                    CARD_HEX="{:08x}".format(uid).upper(),
                    CARD_DEC=uid,
                    REASON=REASON,
                    CREDIT_REMAINING=credit,
                    TIME_REMAINING=time_remaining,
                    PRICE_ONCE=(
                        price_once
                        if (int(price_once) != price_once)
                        else int(price_once)
                    ),
                    PRICE_MINUTE=(
                        price_minute
                        if (int(price_minute) != price_minute)
                        else int(price_minute)
                    ),
                )
                + padding
            )[:20]
        )
        i += 1
        if i == 4:  # Limit to display lines
            break
    for n in range(i, 4):
        lcd.cursor_pos = (n, 0)
        lcd.write_string(padding)  # Clear not defined lines


def run_callback(event, *args):
    """Keep the same handling of missing or outdated callbacks for every event."""
    callback = getattr(callbacks, event, None)
    if callback is None:
        logging.debug("No callback defined for event %s", event)
        return
    try:
        callback(*args)
    except NameError:
        logging.debug("No callback defined for event %s", event)
    except TypeError:
        logging.exception(
            "Your callback may be malformed or outdated as probably the parameters mismatch"
        )


def wait_for_power():
    makerspaceapi.api.flush_pending_ends()
    lock_machine()
    set_alarm(0)
    set_button_leds(False, False)
    if notify is not None:
        notify.setLoggedIn(False)
        notify.setRemaining(0)

    if not machine_is_on:
        if notify is not None:
            notify.setPower(False)
            notify.setState(False)
        lcd.backlight_enabled = False
        lcd.clear()
        display_text(lang.MACHINE_OFF)
        last_flush = 0
        while not machine_is_on:
            if makerspaceapi.api._pending_ends and time.time() - last_flush > 10:
                makerspaceapi.api.flush_pending_ends()
                last_flush = time.time()
            time.sleep(0.5)
        logging.info("Machine switched on")
        run_callback("machine_turn_on")
    if notify is not None:
        notify.setPower(True)


def wait_for_card():
    display_text(lang.MACHINE_READY)
    lcd.backlight_enabled = True
    while machine_is_on:
        read_uid = read_tag()
        if read_uid is not None:
            return read_uid
        time.sleep(0.05)
    return None


def check_access(session, access):
    """Explain a rejected card or prepare the prices for the login prompt."""
    global price_once, price_minute
    if username is None:
        logging.info("Card %d is unknown", uid)
        run_callback("card_unknown", uid)
        display_text(lang.CARD_UNKNOWN)
    elif access == "out_of_order":
        logging.info("Machine is out of order, card %d rejected", uid)
        run_callback("card_out_of_order", uid, username)
        display_text(lang.OUT_OF_ORDER, REASON=session.out_of_order_reason or "")
    elif access == "terms_required":
        logging.info("Card %d has not accepted the terms of use", uid)
        run_callback("card_terms_required", uid, username)
        display_text(lang.TERMS_REQUIRED)
    elif access != "authorized":
        logging.info("Card %d is unauthorized to use this machine", uid)
        run_callback("card_unauthorized", uid, username)
        display_text(lang.CARD_UNAUTHORIZED)
    else:
        run_callback("card_authorized", uid, username)
        price_once, price_minute = session.get_rate(PRICE_ONCE, PRICE_MINUTE)
        if price_once is None:
            price_once = PRICE_ONCE
        if price_minute is None:
            price_minute = PRICE_MINUTE
        if session.can_create_session():
            return True
        logging.info("Credit of %d is too low to use machine", uid)
        run_callback("credit_too_low", uid, username)
        display_text(lang.CREDIT_TOO_LOW)
    countdown(TIMEOUT_SEC)
    return False


def confirm_login(session):
    global do_cancel, do_confirm
    display_text(lang.LOGIN)
    do_cancel = False
    do_confirm = False
    set_button_leds(True, True)
    while machine_is_on:
        if do_cancel:
            logging.debug("Login was cancelled")
            return False
        if do_confirm:
            set_button_leds(False, True)
            if session.create_session(PRICE_ONCE, PRICE_MINUTE):
                return True
            run_callback("user_login_failed", uid, username)
            return False
        time.sleep(0.3)
    return False


def start_session():
    global job_started, job_active, last_state_change
    run_callback("user_login", uid, username)
    if notify is not None:
        notify.setLoggedIn(True)
    if job_is_running:
        if job_started == 0:
            job_started = time.time()
        if job_active:  # still set from last session
            run_callback("job_resume", uid, username)
    else:
        job_active = False
    logging.info("Machine is unlocked by %d", uid)
    unlock_machine()
    last_state_change = time.time()


def wait_for_login():
    """Return a confirmed session, or return to the locked cycle on power/API loss."""
    global uid, username, credit, job_is_running
    while machine_is_on and not session_active and not OVERRIDE:
        read_uid = wait_for_card()
        if read_uid is None or not machine_is_on:
            break
        uid = read_uid
        run_callback("card_scan", uid)
        makerspaceapi.api.flush_pending_ends()
        try:
            session = makerspaceapi.api(uid)
            username, credit = session.get_user_info()
            access = session.access_state()
        except Exception:
            # An unreachable API must never be shown as an unknown or rejected card.
            display_text(lang.DB_UNAVAILABLE)
            countdown(TIMEOUT_SEC)
            break
        try:
            job_is_running = GPIO.input(MACHINE_STATE) != INVERT_STATE
        except NameError:
            job_is_running = False  # No pin for machine state defined
        if notify is not None:
            notify.setState(job_is_running)
        if check_access(session, access) and confirm_login(session):
            start_session()
            return session
    return None


def update_remaining_time(session):
    global time_remaining, warning_sent
    if OVERRIDE:
        if time_remaining == -1:
            time_remaining = 999
            if notify is not None:
                notify.setRemaining(time_remaining)
            display_text(lang.LOGGED_IN)
        return

    remaining = session.get_remaining_time()
    if time_remaining == remaining:
        return
    if notify is not None:
        notify.setRemaining(remaining)
    time_remaining = remaining
    display_text(lang.LOGGED_IN)
    if time_remaining < 2:
        set_alarm(1)
    elif time_remaining <= 10:
        set_alarm(time.time() % 10 < 1)
    else:
        set_alarm(0)
    set_red_led((time_remaining < 10) & ((time.time() % 2) < 1))
    if time_remaining < LOW_CREDIT_MINUTES:
        if not warning_sent:
            run_callback("credit_low_warning", uid, username)
            warning_sent = True
    else:
        warning_sent = False


def update_job_state():
    global job_active, job_started, last_state_change
    if job_active == job_is_running:
        last_state_change = time.time()  # reset debounce timer
        time.sleep(0.3)  # Reduce CPU load by fewer executions
        return

    # The state signal may trigger when switching the machine off.
    if last_state_change + STATE_DEBOUNCE_TIME < time.time():
        job_active = not job_active
        if notify is not None:
            notify.setState(job_active)
        if job_active:
            logging.debug("Job started")
            job_started = time.time()
            run_callback("job_start", uid, username)
        else:
            logging.debug("Job ended")
            run_callback("job_end", uid, username, time.time() - job_started)
        last_state_change = time.time()


def monitor_session(session):
    global do_cancel, time_remaining
    # Don't log out immediately after a successful login.
    do_cancel = False
    if OVERRIDE and machine_is_on:
        unlock_machine()
    time_remaining = -1
    while (session_active or OVERRIDE) and machine_is_on:
        update_remaining_time(session)
        set_yellow_led(job_active & ((time.time() % 2) < 1))

        if not OVERRIDE and not session.extend_session():
            logging.debug("Could not extend session")
            session.end_session()
            lock_machine()
            if job_active:
                run_callback(
                    "credit_runout_interrupt", uid, username, time.time() - job_started
                )
            else:
                run_callback("credit_runout", uid, username)
        elif not machine_is_on:
            logging.debug("Logout due to turning off the machine")
            if not OVERRIDE:
                session.end_session()
            lock_machine()
            run_callback("machine_turn_off")
        elif do_cancel and not OVERRIDE:
            logging.debug("Manual logout triggered")
            session.end_session()
            lock_machine()
            run_callback("user_logout", uid, username)
        else:
            update_job_state()

    if session_active and not machine_is_on and not OVERRIDE:
        # Power may have dropped between iterations, before the in-loop check.
        logging.debug("Logout due to turning off the machine")
        session.end_session()
        run_callback("machine_turn_off")
    lock_machine()


while True:
    wait_for_power()
    session = wait_for_login()
    monitor_session(session)
