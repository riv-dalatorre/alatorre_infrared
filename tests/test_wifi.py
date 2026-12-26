import time
import unittest
from typing import Dict, Optional
from unittest import mock

from infrared_camera import wifi
from infrared_camera.wifi import Network, Wifi, WifiPhase, WifiStatus
from tests.fake_wpa_supplicant import AccessPoint, FakeWpaSupplicant

SETTLE_TIMEOUT = 5.0  # s for a scan, connect or forget to end
CONNECT_TIMEOUT = 2.0  # s, patched in as wifi._CONNECT_TIMEOUT
HOME, HOTSPOT, DROP_ZONE, CABIN = "Home", "Hotspot", "Drop zone", "Cabin"
HOTSPOT_PASSPHRASE = "hotspot passphrase"
ACCESS_POINTS = {
    HOME: AccessPoint(-50, "[WPA2-PSK-CCMP][ESS]", "home passphrase", "192.168.1.87"),
    HOTSPOT: AccessPoint(-60, "[WPA2-PSK-CCMP][ESS]", HOTSPOT_PASSPHRASE, "172.20.10.2"),
    DROP_ZONE: AccessPoint(-70, "[ESS]", None, "10.0.0.5"),
}
SAVED: Dict[str, Optional[str]] = {HOME: "home passphrase", CABIN: "cabin passphrase"}  # the cabin is out of range


def settled(camera_wifi: Wifi) -> WifiStatus:
    """Waits for camera_wifi's scan, connect or forget to end and returns its status."""
    deadline = time.monotonic() + SETTLE_TIMEOUT
    status = camera_wifi.status()
    while status.phase in (WifiPhase.SCANNING, WifiPhase.CONNECTING):
        if time.monotonic() > deadline:
            raise AssertionError("still %s after %d s" % (status.phase.name, SETTLE_TIMEOUT))
        time.sleep(0.01)
        status = camera_wifi.status()
    return status


class WifiTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(wifi, "_CONNECT_TIMEOUT", CONNECT_TIMEOUT)
        patcher.start()
        self.addCleanup(patcher.stop)

    def start(self, access_points: Dict[str, AccessPoint], saved: Dict[str, Optional[str]]) -> FakeWpaSupplicant:
        supplicant = FakeWpaSupplicant(access_points, saved)
        self.addCleanup(supplicant.close)
        self.wifi = Wifi(supplicant.path)
        return supplicant

    def scanned(self, ssid: str) -> Network:
        """Scans and returns the network named ssid."""
        self.wifi.scan()
        return next(network for network in settled(self.wifi).networks if network.ssid == ssid)

    def test_lists_the_networks_in_range_strongest_first_then_the_saved_ones_out_of_range_when_scanning(self) -> None:
        self.start(ACCESS_POINTS, SAVED)

        self.wifi.scan()

        self.assertEqual(settled(self.wifi).networks, (
            Network(HOME, -50, secured=True, saved=True), Network(HOTSPOT, -60, secured=True, saved=False),
            Network(DROP_ZONE, -70, secured=False, saved=False), Network(CABIN, None, secured=False, saved=True)))

    def test_leaves_out_networks_that_need_more_than_a_passphrase_when_scanning(self) -> None:
        self.start({**ACCESS_POINTS,
                    "Office": AccessPoint(-40, "[WPA2-EAP-CCMP][ESS]", None, ""),
                    "WPA3 only": AccessPoint(-45, "[WPA2-SAE-CCMP][ESS]", None, ""),
                    "\\x00\\x00\\x00": AccessPoint(-55, "[WPA2-PSK-CCMP][ESS]", None, "")}, SAVED)  # hidden

        self.wifi.scan()

        self.assertEqual([network.ssid for network in settled(self.wifi).networks], [HOME, HOTSPOT, DROP_ZONE, CABIN])

    def test_reports_the_address_on_a_new_network_when_connected_with_its_passphrase(self) -> None:
        self.start(ACCESS_POINTS, SAVED)

        self.wifi.connect(self.scanned(HOTSPOT), HOTSPOT_PASSPHRASE)

        status = settled(self.wifi)
        self.assertEqual((status.phase, status.connected, status.address), (WifiPhase.CONNECTED, HOTSPOT, "172.20.10.2"))

    def test_saves_a_new_network_with_its_passphrase_when_connected_to_it(self) -> None:
        supplicant = self.start(ACCESS_POINTS, SAVED)

        self.wifi.connect(self.scanned(HOTSPOT), HOTSPOT_PASSPHRASE)

        settled(self.wifi)
        self.assertIn({"ssid": HOTSPOT, "psk": '"%s"' % HOTSPOT_PASSPHRASE}, supplicant.saved_config)

    def test_saves_an_open_network_without_a_passphrase_when_connected_to_it(self) -> None:
        supplicant = self.start(ACCESS_POINTS, SAVED)

        self.wifi.connect(self.scanned(DROP_ZONE))

        settled(self.wifi)
        self.assertIn({"ssid": DROP_ZONE, "key_mgmt": "NONE"}, supplicant.saved_config)

    def test_reports_a_failure_while_the_old_address_lingers_when_the_passphrase_is_wrong(self) -> None:
        self.start(ACCESS_POINTS, SAVED)

        self.wifi.connect(self.scanned(HOTSPOT), "wrong passphrase")

        self.assertEqual(settled(self.wifi).phase, WifiPhase.FAILED)

    def test_saves_nothing_when_the_passphrase_is_wrong(self) -> None:
        supplicant = self.start(ACCESS_POINTS, SAVED)
        saved_before = list(supplicant.saved_config)

        self.wifi.connect(self.scanned(HOTSPOT), "wrong passphrase")

        settled(self.wifi)
        self.assertEqual(supplicant.saved_config, saved_before)

    def test_leaves_a_network_out_of_later_saves_when_its_passphrase_was_wrong(self) -> None:
        supplicant = self.start(ACCESS_POINTS, SAVED)
        self.wifi.connect(self.scanned(HOTSPOT), "wrong passphrase")
        settled(self.wifi)

        self.wifi.connect(self.scanned(DROP_ZONE))

        settled(self.wifi)
        self.assertEqual([fields["ssid"] for fields in supplicant.saved_config], [HOME, CABIN, DROP_ZONE])

    def test_goes_back_to_the_network_it_was_on_when_the_passphrase_is_wrong(self) -> None:
        self.start(ACCESS_POINTS, SAVED)

        self.wifi.connect(self.scanned(HOTSPOT), "wrong passphrase")

        self.assertEqual(settled(self.wifi).connected, HOME)

    def test_enables_every_saved_network_again_when_connected_to_another_saved_one(self) -> None:
        supplicant = self.start(ACCESS_POINTS, {**SAVED, HOTSPOT: HOTSPOT_PASSPHRASE})

        self.wifi.connect(self.scanned(HOTSPOT))

        settled(self.wifi)
        self.assertEqual(supplicant.disabled, set())

    def test_reports_connected_when_connecting_to_the_network_it_is_on(self) -> None:
        self.start(ACCESS_POINTS, SAVED)

        self.wifi.connect(self.scanned(HOME))

        self.assertEqual(settled(self.wifi).phase, WifiPhase.CONNECTED)

    def test_removes_a_saved_network_from_the_configuration_when_forgetting_it(self) -> None:
        supplicant = self.start(ACCESS_POINTS, SAVED)

        self.wifi.forget(self.scanned(CABIN))

        settled(self.wifi)
        self.assertEqual([fields["ssid"] for fields in supplicant.saved_config], [HOME])

    def test_refuses_a_new_network_when_its_passphrase_is_too_short_for_wpa(self) -> None:
        self.start(ACCESS_POINTS, SAVED)
        hotspot = self.scanned(HOTSPOT)

        with self.assertRaises(ValueError):
            self.wifi.connect(hotspot, "7 chars")


class SsidTextTest(unittest.TestCase):
    def test_reads_escaped_utf8_bytes_quotes_and_backslashes_when_showing_an_ssid(self) -> None:
        printed = r'Dee\xe2\x80\x99s \"iPhone\" \\ 2'  # as wpa_supplicant prints an iPhone's curly apostrophe

        self.assertEqual(wifi.ssid_text(printed), 'Dee\u2019s "iPhone" \\ 2')


if __name__ == "__main__":
    unittest.main()
