"""The Wi-Fi menu: choosing a network to join, typing a new one's passphrase, and forgetting saved ones."""
from __future__ import annotations

import enum
import logging
from typing import List, Optional

from . import icons
from .animation import Tween
from .screen import ACCENT, GREEN, RED, EditorView, NetworkRow, NetworksView, Screen, TextEntryView
from .text_entry import TextEntry
from .wifi import PASSPHRASE_LENGTHS, Network, Wifi, WifiPhase, WifiStatus, ssid_text

logger = logging.getLogger(__name__)

_SLIDE_TIME = 0.18  # s the list or a wheel takes to follow a turn, as the menu's
_BAR_SIGNALS = (-75, -65, -55)  # dBm a network's signal reaches for its second, third and fourth bar
_BACK, _CONNECT, _FORGET = "Back", "Connect", "Forget"


class _Page(enum.Enum):
    LIST = enum.auto()  # the networks
    OPTIONS = enum.auto()  # for a saved network: Back, Connect and Forget
    PASSPHRASE = enum.auto()  # typing a new secured network's passphrase
    CONNECTING = enum.auto()  # and then whether it worked


class WifiMenu:
    """The Wi-Fi menu, from opening on the networks nearby and saved until going back from them.

    Pressing a saved network offers connecting to it and forgetting it; pressing an open one connects to it, and a
    secured one asks for its passphrase. While typing it, turning chooses a character, turning with the button held
    chooses a group of characters or finishing, pressing types the character or finishes, and going back deletes
    the last character. A passphrase that fails to connect comes back to correct.
    """

    def __init__(self, wifi: Wifi) -> None:
        self._wifi = wifi
        self._page = _Page.LIST
        self._scroll = Tween(0, _SLIDE_TIME)  # target: the chosen network's index
        self._wheel = Tween(0, _SLIDE_TIME)  # target: the chosen option's index, or the chosen character's, unwrapped
        self._network: Optional[Network] = None  # the one last pressed in the list
        self._options: List[str] = []  # offered for it, fixed when offered so the wheel can't shift under the knob
        # Typed for the network, and kept through connecting with it; None when connecting without one.
        self._entry: Optional[TextEntry] = None

    def open(self) -> None:
        logger.info("Wi-Fi opened")
        self._page = _Page.LIST
        self._scroll.jump(0)
        self._wifi.scan()

    @property
    def waiting(self) -> bool:
        """Whether scanning, connecting or forgetting is under way."""
        return self._wifi.status().phase in (WifiPhase.SCANNING, WifiPhase.CONNECTING)

    @property
    def typing(self) -> bool:
        return self._shown_page() is _Page.PASSPHRASE

    def moving(self, now: float) -> bool:
        return self._scroll.moving(now) or self._wheel.moving(now)

    def turn(self, detents: int, now: float) -> None:
        self._settle_page()
        if self._page is _Page.LIST:
            last = len(self._wifi.status().networks) - 1
            self._scroll.set(max(0, min(last, round(self._scroll.target) + detents)), now)
        elif self._page is _Page.OPTIONS:
            self._wheel.set(max(0, min(len(self._options) - 1, round(self._wheel.target) + detents)), now)
        elif self._page is _Page.PASSPHRASE and self._entry is not None:
            self._entry.turn(detents)
            if not self._entry.at_done:
                self._wheel.set(self._wheel.target + detents, now)

    def turn_held(self, detents: int, now: float) -> None:
        """Acts on a turn made with the button held: chooses the group of characters while typing."""
        self._settle_page()
        if self._page is _Page.PASSPHRASE and self._entry is not None:
            self._entry.switch_group(detents)
            self._wheel.jump(self._entry.position)

    def press(self) -> None:
        self._settle_page()
        if self._page is _Page.LIST:
            self._press_network()
        elif self._page is _Page.OPTIONS:
            self._press_option()
        elif self._page is _Page.PASSPHRASE:
            self._press_character()
        elif not self.waiting:  # on what connecting came to
            self._back_to_list()

    def back(self) -> bool:
        """Acts on a long press: goes back a step, or deletes a character typed; returns False if that leaves the menu."""
        self._settle_page()
        if self._page is _Page.LIST:
            return False
        if self._page is _Page.PASSPHRASE and self._entry is not None and self._entry.text:
            self._entry.delete()
        elif self._page is _Page.PASSPHRASE or self._page is _Page.OPTIONS:
            self._page = _Page.LIST
        elif not self.waiting:  # connecting can't be left
            self._back_to_list()
        return True

    def show(self, screen: Screen, now: float, hold: float) -> None:
        """Draws the page shown; hold is the progress of a hold on the button towards going back, from 0 to 1."""
        status = self._wifi.status()
        page = self._shown_page()
        if page is _Page.LIST:
            self._show_list(screen, status, now, hold)
        elif page is _Page.OPTIONS and self._network is not None:
            forget = self._options[round(self._wheel.target)] == _FORGET
            screen.show_editor(EditorView(
                title=ssid_text(self._network.ssid), icon="wifi", values=self._options, position=self._wheel.value(now),
                accent=RED if forget else ACCENT, preview=False, frame=None, hold=hold))
        elif page is _Page.PASSPHRASE and self._network is not None and self._entry is not None:
            screen.show_text_entry(TextEntryView(
                title=ssid_text(self._network.ssid), icon="wifi",
                notice="Couldn't connect" if self._page is _Page.CONNECTING else "",
                text=self._entry.text, characters=self._entry.characters, position=self._wheel.value(now),
                groups=TextEntry.GROUP_NAMES, group=self._entry.group, finish=_CONNECT,
                can_finish=len(self._entry.text) in PASSPHRASE_LENGTHS, hold=hold))
        elif self._network is not None:
            self._show_connecting(screen, status, ssid_text(self._network.ssid), now)

    def _show_list(self, screen: Screen, status: WifiStatus, now: float, hold: float) -> None:
        scanning = status.phase is WifiPhase.SCANNING
        if not status.networks:
            if scanning:
                screen.show_message(["Wi-Fi", "Scanning"], spinner_step=icons.spinner_step(now))
            else:
                screen.show_message(["No networks"], icon="wifi")
            return
        screen.show_networks(NetworksView(
            title=ssid_text(status.connected) or "Not connected", connected=bool(status.connected),
            rows=[NetworkRow(ssid_text(network.ssid), _bars(network.signal), network.secured, network.saved)
                  for network in status.networks],
            position=min(self._scroll.value(now), len(status.networks) - 1),
            spinner_step=icons.spinner_step(now) if scanning else None, hold=hold))

    def _show_connecting(self, screen: Screen, status: WifiStatus, ssid: str, now: float) -> None:
        if status.phase is WifiPhase.CONNECTED:
            screen.show_message(["Connected", ssid, status.address], GREEN, icon="wifi")
        elif status.phase is WifiPhase.FAILED:
            screen.show_message(["Couldn't connect", ssid], RED, icon="wifi")
        else:
            screen.show_message(["Connecting", ssid], spinner_step=icons.spinner_step(now))

    def _press_network(self) -> None:
        status = self._wifi.status()
        if status.phase is WifiPhase.SCANNING:
            return  # the list is about to change
        if not status.networks:
            self._wifi.scan()
            return
        network = status.networks[min(round(self._scroll.target), len(status.networks) - 1)]
        self._network = network
        if network.saved:
            joinable = network.signal is not None and network.ssid != status.connected
            self._options = [_BACK, _CONNECT, _FORGET] if joinable else [_BACK, _FORGET]
            self._wheel.jump(0)
            self._page = _Page.OPTIONS
        elif network.secured:
            logger.info("Typing the passphrase for %s", network.ssid)
            self._entry = TextEntry(max(PASSPHRASE_LENGTHS))
            self._wheel.jump(0)
            self._page = _Page.PASSPHRASE
        else:
            self._connect(None)

    def _press_option(self) -> None:
        option = self._options[round(self._wheel.target)]
        if option == _CONNECT:
            self._connect(None)
        elif option == _FORGET and self._network is not None:
            logger.info("Forgetting %s", self._network.ssid)
            self._wifi.forget(self._network)
            self._page = _Page.LIST
        else:
            self._page = _Page.LIST

    def _press_character(self) -> None:
        if self._entry is None:
            return
        if not self._entry.at_done:
            self._entry.type()
        elif len(self._entry.text) in PASSPHRASE_LENGTHS:
            self._connect(self._entry)

    def _connect(self, entry: Optional[TextEntry]) -> None:
        """Starts connecting to the network pressed, with entry's passphrase unless it is None."""
        if self._network is None:
            return
        logger.info("Connecting to %s", self._network.ssid)
        self._entry = entry
        self._wifi.connect(self._network, entry.text if entry is not None else "")
        self._page = _Page.CONNECTING

    def _back_to_list(self) -> None:
        self._page = _Page.LIST
        self._wifi.scan()  # what connecting changed

    def _shown_page(self) -> _Page:
        """The page to show: the page itself, except that a passphrase that failed to connect comes back to correct."""
        if (self._page is _Page.CONNECTING and self._entry is not None
                and self._wifi.status().phase is WifiPhase.FAILED):
            return _Page.PASSPHRASE
        return self._page

    def _settle_page(self) -> None:
        """Makes the page shown the page, as input acts on it, which also clears why a passphrase came back."""
        self._page = self._shown_page()


def _bars(signal: Optional[int]) -> int:
    """How many of four bars a network's signal fills; none when out of range."""
    if signal is None:
        return 0
    return 1 + sum(signal >= threshold for threshold in _BAR_SIGNALS)
