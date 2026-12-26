"""A stand-in for wpa_supplicant's control socket, in a temporary directory."""
import dataclasses
import itertools
import os
import socket
import tempfile
import threading
from typing import Callable, Dict, List, Optional, Set


@dataclasses.dataclass(frozen=True)
class AccessPoint:
    signal: int  # dBm
    flags: str  # as SCAN_RESULTS shows them, such as "[WPA2-PSK-CCMP][ESS]"
    passphrase: Optional[str]  # the one it takes; None for an open network
    address: str  # the camera's there, from DHCP


class FakeWpaSupplicant:
    """Answers wpa_supplicant's control commands for some access points in range and some saved networks, the first of
    which the camera starts on, and sends events to attached clients.

    Like the Pi's Wi-Fi, which checks the passphrase itself, selecting a network with the wrong passphrase reports the
    connection complete, keeping the old network's address, until GIVE_UP_TIME later, when it gives up on it; as it
    does on a network out of range. Enabling every network then goes back to the first saved one in range.
    """

    GIVE_UP_TIME = 0.5  # s

    def __init__(self, access_points: Dict[str, AccessPoint], saved: Dict[str, Optional[str]]) -> None:
        """saved: SSID: passphrase, or None for an open network."""
        self.access_points = access_points
        self._ids = itertools.count()
        self.networks: Dict[int, Dict[str, str]] = {next(self._ids): _fields(ssid, passphrase)
                                                    for ssid, passphrase in saved.items()}
        self.saved_config = [dict(fields) for fields in self.networks.values()]  # as of the last SAVE_CONFIG
        self.disabled: Set[int] = set()
        self._lock = threading.Lock()  # guards the state, which commands and timers change
        self._state = "DISCONNECTED"
        self._current: Optional[int] = None
        self._address = ""
        self._rejoin()
        self._monitors: Set[str] = set()  # attached clients' socket paths
        self._timers: List[threading.Timer] = []
        self._directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._directory.name, "wlan0")
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self._socket.bind(self.path)
        self._socket.settimeout(0.05)
        self._running = True
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._running = False
        self._thread.join()
        for timer in self._timers:
            timer.cancel()
        self._socket.close()
        self._directory.cleanup()

    def _serve(self) -> None:
        while self._running:
            try:
                data, client = self._socket.recvfrom(4096)
            except socket.timeout:
                continue
            with self._lock:
                reply = self._reply(data.decode(), client)
            self._socket.sendto((reply + "\n").encode(), client)

    def _reply(self, command: str, client: str) -> str:
        name, _, argument = command.partition(" ")
        if name == "ATTACH":
            self._monitors.add(client)
        elif name == "DETACH":
            self._monitors.discard(client)
        elif name == "SCAN":
            self._send_later(0.05, "CTRL-EVENT-SCAN-STARTED ", "CTRL-EVENT-SCAN-RESULTS ")
        elif name == "SCAN_RESULTS":
            return "\n".join(["bssid / frequency / signal level / flags / ssid"] + [
                "02:00:00:00:00:%02x\t2412\t%d\t%s\t%s" % (index, point.signal, point.flags, ssid)
                for index, (ssid, point) in enumerate(self.access_points.items())])
        elif name == "LIST_NETWORKS":
            return "\n".join(["network id / ssid / bssid / flags"] + [
                "%d\t%s\tany\t%s" % (network_id, fields["ssid"], "[CURRENT]" if network_id == self._current else "")
                for network_id, fields in self.networks.items()])
        elif name == "STATUS":
            return self._status()
        elif name == "ADD_NETWORK":
            network_id = next(self._ids)
            self.networks[network_id] = {}
            self.disabled.add(network_id)
            return str(network_id)
        elif name == "SET_NETWORK":
            network_id, field, value = argument.split(" ", 2)
            return self._set(int(network_id), field, value)
        elif name == "SELECT_NETWORK":
            self._select(int(argument))
        elif name == "ENABLE_NETWORK" and argument == "all":
            self.disabled.clear()
            if self._state != "COMPLETED":
                self._rejoin()
        elif name == "REMOVE_NETWORK":
            del self.networks[int(argument)]
            if self._current == int(argument):
                self._leave()
        elif name == "SAVE_CONFIG":
            self.saved_config = [dict(fields) for fields in self.networks.values()]
        else:
            return "UNKNOWN COMMAND"
        return "OK"

    def _status(self) -> str:
        lines = ["wpa_state=" + self._state]
        if self._current is not None:
            lines += ["id=%d" % self._current, "ssid=" + self.networks[self._current]["ssid"]]
        if self._address:
            lines.append("ip_address=" + self._address)
        return "\n".join(lines)

    def _set(self, network_id: int, field: str, value: str) -> str:
        if field == "ssid":
            value = value[2:-1] if value.startswith('P"') else value[1:-1]
        elif field == "psk" and not 8 <= len(value) - 2 <= 63:
            return "FAIL"
        self.networks[network_id][field] = value
        return "OK"

    def _select(self, network_id: int) -> None:
        self.disabled = set(self.networks) - {network_id}
        fields = self.networks[network_id]
        point = self.access_points.get(fields["ssid"])
        if point is None:
            self._state, self._current = "SCANNING", None  # the old address lingers a while
            self._give_up_later(network_id)
            return
        self._state, self._current = "COMPLETED", network_id
        self._send("CTRL-EVENT-CONNECTED - Connection to 02:00:00:00:00:00 completed [id=%d id_str=]" % network_id)
        if _accepts(point, fields):
            self._address = point.address
        else:
            self._give_up_later(network_id)

    def _give_up_later(self, network_id: int) -> None:
        def give_up() -> None:
            with self._lock:
                self._leave()
                self._send('CTRL-EVENT-SSID-TEMP-DISABLED id=%d ssid="%s" auth_failures=1 duration=10 reason=CONN_FAILED'
                           % (network_id, self.networks.get(network_id, {}).get("ssid", "")))

        self._start_timer(self.GIVE_UP_TIME, give_up)

    def _leave(self) -> None:
        self._state, self._current, self._address = "DISCONNECTED", None, ""

    def _rejoin(self) -> None:
        """Joins the first saved network in range that takes its saved passphrase, if any."""
        for network_id, fields in self.networks.items():
            point = self.access_points.get(fields.get("ssid", ""))
            if point is not None and _accepts(point, fields) and network_id not in self.disabled:
                self._state, self._current, self._address = "COMPLETED", network_id, point.address
                return

    def _send_later(self, delay: float, *events: str) -> None:
        def send() -> None:
            with self._lock:
                for event in events:
                    self._send(event)

        self._start_timer(delay, send)

    def _start_timer(self, delay: float, action: Callable[[], None]) -> None:
        timer = threading.Timer(delay, action)
        timer.daemon = True
        self._timers.append(timer)
        timer.start()

    def _send(self, event: str) -> None:
        for monitor in list(self._monitors):
            try:
                self._socket.sendto(("<3>" + event).encode(), monitor)
            except OSError:  # the client has gone
                self._monitors.discard(monitor)


def _fields(ssid: str, passphrase: Optional[str]) -> Dict[str, str]:
    return {"ssid": ssid, "key_mgmt": "NONE"} if passphrase is None else {"ssid": ssid, "psk": '"%s"' % passphrase}


def _accepts(point: AccessPoint, fields: Dict[str, str]) -> bool:
    if point.passphrase is None:
        return fields.get("key_mgmt") == "NONE"
    return fields.get("psk") == '"%s"' % point.passphrase
