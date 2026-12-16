import unittest
from unittest.mock import Mock, patch
from deskbar.razer import RazerKeyboard, RazerMouse, RazerTimeoutError, packet


class NativeRazerTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock()
        self.requests = []
        def send(data):
            self.requests.append(data)
            return len(data)
        def receive(*unused):
            response = bytearray(self.requests[-1])
            response[1] = 2
            return bytes(response)
        self.device.send_feature_report.side_effect = send
        self.device.get_feature_report.side_effect = receive
        self.sleep = patch('deskbar.razer.time.sleep')
        self.sleep.start()
        self.addCleanup(self.sleep.stop)
        self.keyboard = RazerKeyboard(self.device)
        self.requests.clear()

    def test_uniform_color_uses_full_matrix_custom_frames(self):
        self.keyboard.send([[(0,0,255)]*16]*5)
        self.assertEqual(len(self.requests), 6)
        for row, data in enumerate(self.requests[:5]):
            self.assertEqual(data[6:14], bytes((0x47,15,3,0,0,row,0,15)))
            self.assertEqual(data[14:62], bytes((0,0,255))*16)
        self.assertEqual(self.requests[-1][6:12], bytes((12,15,2,0,0,8)))
        self.device.get_feature_report.assert_called_with(0,91)

    def test_wave_covers_exact_keyboard_matrix_then_commits(self):
        self.keyboard.send([[(r,c,20) for c in range(16)] for r in range(5)])
        self.assertEqual(len(self.requests), 6)
        for row, data in enumerate(self.requests[:5]):
            self.assertEqual(data[6:14], bytes((0x47,15,3,0,0,row,0,15)))
        self.assertEqual(self.requests[-1][6:12], bytes((12,15,2,0,0,8)))

    def test_firmware_rejection_does_not_count_as_a_sent_frame(self):
        def rejected(*unused):
            response = bytearray(self.requests[-1])
            response[1] = 5
            return response
        self.device.get_feature_report.side_effect = rejected
        with self.assertRaisesRegex(OSError, 'rejected'):
            self.keyboard.send([[(255,0,0)]*16]*5)
        self.assertEqual(len(self.requests),4)
        self.assertIsNone(self.keyboard.last_frame)

    def test_mismatched_and_corrupt_acknowledgments_are_rejected(self):
        self.device.get_feature_report.side_effect = lambda *args: bytes(91)
        with self.assertRaisesRegex(OSError,'did not match'):
            self.keyboard.send([[(255,0,0)]*16]*5)

    def test_wrong_matrix_is_rejected_before_usb_write(self):
        with self.assertRaises(ValueError):
            self.keyboard.send([[(255,0,0)]*14]*5)
        self.assertFalse(self.requests)

    def test_release_uses_volatile_backlight_spectrum(self):
        self.keyboard.release()
        self.assertEqual(self.requests[0][6:12],bytes((6,15,2,0,5,3)))

    def test_packet_checksum_and_declared_size(self):
        data = packet(15,2,9,[0,5,1,0,0,1,255,0,0])
        self.assertEqual(len(data),91)
        crc = 0
        for value in data[3:89]:
            crc ^= value
        self.assertEqual(crc,data[89])
        with self.assertRaises(ValueError):
            packet(15,2,1,[0,0])


class NativeRazerMouseTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock()
        self.requests = []

        def send(data):
            self.requests.append(data)
            return len(data)

        def receive(*unused):
            response = bytearray(self.requests[-1])
            response[1] = 2
            return bytes(response)

        self.device.send_feature_report.side_effect = send
        self.device.get_feature_report.side_effect = receive
        self.sleep = patch("deskbar.razer.time.sleep")
        self.sleep.start()
        self.addCleanup(self.sleep.stop)
        self.mouse = RazerMouse(self.device)
        self.requests.clear()

    def test_uniform_and_multicolor_use_13_led_custom_frame_size_47(self):
        self.assertTrue(self.mouse.send([(255, 40, 10)] * 13))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0][6:14], bytes((0x47, 15, 3, 0, 0, 0, 0, 12)))
        self.assertEqual(self.requests[0][14:53], bytes((255, 40, 10)) * 13)
        self.assertEqual(self.requests[1][6:12], bytes((12, 15, 2, 0, 0, 8)))

        self.requests.clear()
        self.assertTrue(self.mouse.send([(i * 10, 20, 30) for i in range(13)], force=True))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0][6:14], bytes((0x47, 15, 3, 0, 0, 0, 0, 12)))
        self.assertEqual(self.requests[1][6:12], bytes((12, 15, 2, 0, 0, 8)))

    def test_rate_limit_skips_too_frequent_updates_unless_forced(self):
        with patch("deskbar.razer.time.monotonic", side_effect=[10.0, 10.0, 10.01, 10.08, 10.08]):
            self.assertTrue(self.mouse.send([(10, 20, 30)] * 13))
            self.assertFalse(self.mouse.send([(40, 50, 60)] * 13))
            self.assertEqual(len(self.requests), 2)
            self.assertTrue(self.mouse.send([(40, 50, 60)] * 13))
            self.assertEqual(len(self.requests), 4)

    def test_timeout_status_raises_immediately_and_busy_retries(self):
        replies = iter([0x04])

        def timeout_recv(*unused):
            resp = bytearray(self.requests[-1])
            resp[1] = next(replies, 0x04)
            return bytes(resp)

        self.device.get_feature_report.side_effect = timeout_recv
        with self.assertRaises(RazerTimeoutError):
            self.mouse.send([(1, 2, 3)] * 13, force=True)
        self.assertEqual(len(self.requests), 1)

        self.requests.clear()
        busy_replies = iter([0x01, 0x02, 0x02])

        def busy_then_ok(*unused):
            resp = bytearray(self.requests[-1])
            resp[1] = next(busy_replies, 0x02)
            return bytes(resp)

        self.device.get_feature_report.side_effect = busy_then_ok
        self.assertTrue(self.mouse.send([(4, 5, 6)] * 13, force=True))
        self.assertEqual(len(self.requests), 3)

    def test_wrong_led_count_rejected_before_usb_write(self):
        with self.assertRaises(ValueError):
            self.mouse.send([(0, 0, 0)] * 5)
        self.assertFalse(self.requests)

    def test_release_uses_volatile_spectrum(self):
        self.mouse.release()
        self.assertEqual(self.requests[0][6:12], bytes((6, 15, 2, 0, 0, 3)))
