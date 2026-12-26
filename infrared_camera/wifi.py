"""Wi-Fi: the networks nearby and saved, connecting to one, and forgetting saved ones, through wpa_supplicant."""
from __future__ import annotations

import collections
import contextlib
import dataclasses
import enum
import itertools
import logging
import os
import re
import socket
import tempfile
import threading
import time
from typing import Callable, Deque, Dict, List, Optional, Set, Tuple

from .logs import LoggedThread

logger = logging.getLogger(__name__)

CONTROL_PATH = "/var/run/wpa_supplicant/wlan0"  # wpa_supplicant's control socket, open to the netdev group
PASSPHRASE_LENGTHS = range(8, 64)  # WPA's, in characters
_REPLY_TIMEOUT = 5.0  # s
_SCAN_TIMEOUT = 15.0  # s
# s to be on a network with an address of its own there, DHCP included; the Pi took 7 s to get one back on a home
# network.
_CONNECT_TIMEOUT = 30.0
_POLL_INTERVAL = 0.25  # s between status checks while connecting
_MESSAGE_BYTES = 65536  # a datagram longer than this would be cut short; scan results are the longest
_ESCAPED = {b"e": b"\x1b", b"n": b"\n", b"r": b"\r", b"t": b"\t"}  # what an SSID's letter escapes stand for
_local_numbers = itertools.count()


class WifiPhase(enum.Enum):
    IDLE = enum.auto()  # nothing under way
    SCANNING = enum.auto()  # updating the networks, as after forgetting one
    CONNECTING = enum.auto()
    CONNECTED = enum.auto()  # the last connect worked
    FAILED = enum.auto()  # the last connect didn't; the camera is going back to whatever saved network it can join


@dataclasses.dataclass(frozen=True)
class Network:
    ssid: str  # as wpa_supplicant prints it, with unprintable bytes, backslashes and quotes escaped
    signal: Optional[int]  # dBm in the last scan; None for a saved network out of range
    secured: bool  # needs a passphrase; False for a saved network out of range, as unknown
    saved: bool


@dataclasses.dataclass(frozen=True)
class WifiStatus:
    phase: WifiPhase
    connected: str  # SSID of the network the camera is on; "" for none
    address: str  # the camera's IPv4 address on it; "" for none
    networks: Tuple[Network, ...]  # in range, strongest first, then the saved ones out of range, by name


class WifiError(Exception):
    """wpa_supplicant refused a request, or didn't answer it."""


class Wifi:
    """Lists the Wi-Fi networks nearby and saved, connects to one, and forgets saved ones, through wpa_supplicant.

    Each of scan, connect and forget runs on a thread of its own and is ignored while another runs; status says
    how it is going. Only networks that are open or take a WPA passphrase are listed. A new network is saved to
    wpa_supplicant's configuration once the camera has an address on it, so a failed attempt leaves what a restart
    joins as it was.
    """

    def __init__(self, control_path: str = CONTROL_PATH) -> None:
        self._control_path = control_path
        self._lock = threading.Lock()  # guards the fields below, which the operations' threads change
        self._phase = WifiPhase.IDLE
        self._connected = ""
        self._address = ""
        self._networks: Tuple[Network, ...] = ()

    def scan(self) -> None:
        """Starts updating the networks and the connection."""
        self._start(WifiPhase.SCANNING, self._scan, WifiPhase.IDLE)

    def connect(self, network: Network, passphrase: str = "") -> None:
        """Starts connecting to network: as saved, as open, or with passphrase for a new secured one.

        The camera leaves the network it is on meanwhile, and goes back to it if this fails. Raises ValueError,
        starting nothing, if a new secured network's passphrase isn't one of PASSPHRASE_LENGTHS long.
        """
        if network.secured and not network.saved and len(passphrase) not in PASSPHRASE_LENGTHS:
            raise ValueError("a WPA passphrase has 8 to 63 characters, not %d" % len(passphrase))
        self._start(WifiPhase.CONNECTING, lambda: self._connect(network, passphrase), WifiPhase.FAILED)

    def forget(self, network: Network) -> None:
        """Starts removing network from the saved ones, leaving it if the camera is on it, then updating the networks."""
        self._start(WifiPhase.SCANNING, lambda: self._forget(network), WifiPhase.IDLE)

    def status(self) -> WifiStatus:
        with self._lock:
            return WifiStatus(self._phase, self._connected, self._address, self._networks)

    def _start(self, phase: WifiPhase, job: Callable[[], None], failed_phase: WifiPhase) -> None:
        with self._lock:
            if self._phase in (WifiPhase.SCANNING, WifiPhase.CONNECTING):
                return
            self._phase = phase
        LoggedThread(target=self._run, args=(job, failed_phase), name="wifi", daemon=True).start()

    def _run(self, job: Callable[[], None], failed_phase: WifiPhase) -> None:
        try:
            job()
        except Exception:  # such as wpa_supplicant not running: ended so the screen isn't stuck
            logger.exception("Wi-Fi failed")
            with self._lock:
                self._phase = failed_phase

    def _scan(self) -> None:
        with _Control(self._control_path) as control:
            self._list(control)
        with self._lock:
            self._phase = WifiPhase.IDLE

    def _connect(self, network: Network, passphrase: str) -> None:
        with _Control(self._control_path) as control:
            before = control.status()
            # Selecting the network the camera is on changes nothing, so it would never get a new address there.
            joined = _connection(before)[0] == network.ssid or _join(control, network, passphrase, before)
            connected, address = _connection(control.status())
        logger.info("Wi-Fi: %s %s", "connected to" if joined else "couldn't connect to", network.ssid)
        with self._lock:
            self._phase = WifiPhase.CONNECTED if joined else WifiPhase.FAILED
            self._connected, self._address = connected, address

    def _forget(self, network: Network) -> None:
        with _Control(self._control_path) as control:
            for network_id, ssid in _saved(control):
                if ssid == network.ssid:
                    control.command("REMOVE_NETWORK " + network_id)
            control.command("SAVE_CONFIG")
            logger.info("Wi-Fi: forgot %s", network.ssid)
            self._list(control)
        with self._lock:
            self._phase = WifiPhase.IDLE

    def _list(self, control: _Control) -> None:
        """Scans, then updates the networks and the connection."""
        reply = control.request("SCAN")
        if reply not in ("OK", "FAIL-BUSY"):  # FAIL-BUSY: a scan is under way already, whose results will do
            raise WifiError("SCAN: " + reply)
        if not control.wait_for("CTRL-EVENT-SCAN-RESULTS", _SCAN_TIMEOUT):
            logger.warning("Wi-Fi: no scan results in %g s; listing the last ones", _SCAN_TIMEOUT)
        networks = _networks(control.request("SCAN_RESULTS"), {ssid for _, ssid in _saved(control)})
        connected, address = _connection(control.status())
        logger.info("Wi-Fi: %d networks, on %s", len(networks), connected or "none")
        with self._lock:
            self._networks = networks
            self._connected, self._address = connected, address


def ssid_text(ssid: str) -> str:
    """An SSID as wpa_supplicant escapes it, as text to show: its bytes unescaped and read as UTF-8."""
    def unescape(match: re.Match[bytes]) -> bytes:
        code = match.group(1)
        return bytes([int(code[1:], 16)]) if code.startswith(b"x") else _ESCAPED.get(code, code)

    return re.sub(rb"\\(x[0-9a-fA-F]{2}|.)", unescape, ssid.encode()).decode(errors="replace")


class _Control:
    """A connection to wpa_supplicant's control socket, attached to receive its events as well as its replies."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._local = os.path.join(tempfile.gettempdir(), "infrared-wifi-%d-%d" % (os.getpid(), next(_local_numbers)))
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self._events: Deque[str] = collections.deque()  # that came while waiting for a reply

    def __enter__(self) -> _Control:
        try:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self._local)  # left by an earlier process with this one's number
            self._socket.bind(self._local)
            self._socket.connect(self._path)
            self.command("ATTACH")
        except (OSError, WifiError):
            self._close()
            raise
        return self

    def __exit__(self, *details: object) -> None:
        with contextlib.suppress(OSError, WifiError):
            self.command("DETACH")
        self._close()

    def request(self, command: str) -> str:
        """Sends command and returns wpa_supplicant's reply, stripped. Raises WifiError if none comes."""
        self._socket.send(command.encode())
        deadline = time.monotonic() + _REPLY_TIMEOUT
        while True:
            message = self._receive(deadline - time.monotonic())
            if message is None:
                raise WifiError("no reply to " + _name(command))
            if not message.startswith("<"):  # events start with their level, such as "<3>"
                return message.strip()
            self._events.append(message)

    def command(self, command: str) -> None:
        """Sends command; raises WifiError unless wpa_supplicant replies OK."""
        reply = self.request(command)
        if reply != "OK":
            raise WifiError("%s: %s" % (_name(command), reply))

    def status(self) -> Dict[str, str]:
        """wpa_supplicant's STATUS, such as wpa_state, id, ssid and ip_address."""
        return dict(line.split("=", 1) for line in self.request("STATUS").splitlines() if "=" in line)

    def wait_for(self, event: str, timeout: float) -> bool:
        """Waits up to timeout for an event containing `event`, dropping any other; returns whether one came."""
        deadline = time.monotonic() + timeout
        while True:
            if self._events:
                message: Optional[str] = self._events.popleft()
            else:
                remaining = deadline - time.monotonic()
                message = self._receive(remaining) if remaining > 0 else None
                if message is None:
                    return False
            if event in message:
                return True

    def _receive(self, timeout: float) -> Optional[str]:
        self._socket.settimeout(max(0.001, timeout))
        try:
            return self._socket.recv(_MESSAGE_BYTES).decode(errors="replace")
        except socket.timeout:
            return None

    def _close(self) -> None:
        self._socket.close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self._local)


def _join(control: _Control, network: Network, passphrase: str, before: Dict[str, str]) -> bool:
    """Connects to network, adding it first if it isn't saved, and returns whether the camera got an address on it.

    A new network is saved if it did, and removed if it didn't. Every saved network is enabled again after, as
    selecting one disables the rest.
    """
    network_id = next((saved_id for saved_id, ssid in _saved(control) if ssid == network.ssid), None)
    new = network_id is None
    if network_id is None:
        network_id = control.request("ADD_NETWORK")
        if not network_id.isdigit():
            raise WifiError("ADD_NETWORK: " + network_id)
    joined = False
    try:
        if new:
            _configure(control, network_id, network, passphrase)
        control.command("SELECT_NETWORK " + network_id)
        joined = _await_address(control, network_id, before.get("ip_address", ""))
    finally:
        if new and not joined:
            control.command("REMOVE_NETWORK " + network_id)
        control.command("ENABLE_NETWORK all")
    if new and joined:
        control.command("SAVE_CONFIG")
    return joined


def _configure(control: _Control, network_id: str, network: Network, passphrase: str) -> None:
    # P"..." takes the SSID escaped as SCAN_RESULTS prints it.
    control.command('SET_NETWORK %s ssid P"%s"' % (network_id, network.ssid))
    if network.secured:
        # Quotes inside the passphrase are fine: wpa_supplicant ends it at the last one.
        control.command('SET_NETWORK %s psk "%s"' % (network_id, passphrase))
    else:
        control.command("SET_NETWORK %s key_mgmt NONE" % network_id)


def _await_address(control: _Control, network_id: str, old_address: str) -> bool:
    """Waits until the camera is on network_id with an address of its own there; returns False if wpa_supplicant
    gives up on the network or _CONNECT_TIMEOUT passes first.

    The Pi's Wi-Fi checks the passphrase itself after wpa_supplicant reports the connection complete, so only an
    address shows it was right; and the old network's address stays a second or two after leaving it, so an
    address counts only once that one has gone or changed.
    """
    gave_up = "CTRL-EVENT-SSID-TEMP-DISABLED id=%s " % network_id
    deadline = time.monotonic() + _CONNECT_TIMEOUT
    old_gone = not old_address
    while time.monotonic() < deadline:
        if control.wait_for(gave_up, _POLL_INTERVAL):
            return False
        state = control.status()
        address = state.get("ip_address", "")
        old_gone = old_gone or address != old_address
        if state.get("wpa_state") == "COMPLETED" and state.get("id") == network_id and address and old_gone:
            return True
    return False


def _saved(control: _Control) -> List[Tuple[str, str]]:
    """The saved networks' (id, SSID)."""
    rows = [line.split("\t") for line in control.request("LIST_NETWORKS").splitlines()[1:]]  # after the header
    return [(row[0], row[1]) for row in rows if len(row) > 1]


def _connection(state: Dict[str, str]) -> Tuple[str, str]:
    """The SSID of the network a STATUS says the camera is on, and its address there; empty when on none."""
    if state.get("wpa_state") != "COMPLETED":
        return "", ""
    return state.get("ssid", ""), state.get("ip_address", "")


def _networks(scan_results: str, saved: Set[str]) -> Tuple[Network, ...]:
    """The networks that can be joined in a SCAN_RESULTS reply, strongest first, then the saved ones out of range."""
    found: Dict[str, Tuple[int, str]] = {}  # SSID: (signal, flags) of its strongest access point
    for line in scan_results.splitlines()[1:]:  # after the header
        fields = line.split("\t")
        if len(fields) != 5:
            continue
        _, _, signal, flags, ssid = fields
        if not ssid.replace("\\x00", "") or (_secured(flags) and "PSK" not in flags):
            continue  # hidden; or enterprise, WPA3-only or WEP
        if ssid not in found or int(signal) > found[ssid][0]:
            found[ssid] = (int(signal), flags)
    in_range = [Network(ssid, signal, _secured(flags), ssid in saved)
                for ssid, (signal, flags) in sorted(found.items(), key=lambda item: (-item[1][0], item[0]))]
    out_of_range = [Network(ssid, None, secured=False, saved=True) for ssid in sorted(saved - found.keys())]
    return tuple(in_range + out_of_range)


def _secured(flags: str) -> bool:
    return any(kind in flags for kind in ("WPA", "RSN", "WEP"))


def _name(command: str) -> str:
    """The command's name alone, so that a passphrase in it never reaches a log or error."""
    return command.split(" ", 1)[0]
