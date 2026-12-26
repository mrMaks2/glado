import os
from unittest.mock import patch

from django.test import SimpleTestCase

from .wb_transport import EFFECT_NAMES, WRITE_EFFECTS, wb_access, wb_operation, wb_transport_url, write_effect


class WriteEffectTests(SimpleTestCase):
    @patch.dict(os.environ, WB_SIMULATOR_URL="", GLADO_WB_READ="true", GLADO_WB_WRITE="true")
    def test_explicit_real_opt_in_and_emergency_stop(self):
        for name in EFFECT_NAMES:
            os.environ.pop("GLADO_WB_WRITE_" + name.upper(), None)
        for name in EFFECT_NAMES:
            with self.subTest(effect=name):
                self.assertFalse(wb_access(effect=name))
                with patch.dict(os.environ, {"GLADO_WB_WRITE_" + name.upper(): "true"}):
                    self.assertTrue(wb_access(effect=name))
                    for other in EFFECT_NAMES - {name}:
                        self.assertFalse(wb_access(effect=other))
                    with patch.dict(os.environ, GLADO_WB_WRITE="false"):
                        self.assertFalse(wb_access(effect=name))
                        self.assertTrue(wb_access())

    @patch.dict(os.environ, WB_SIMULATOR_URL="http://127.0.0.1:8195", GLADO_PRODUCTION="0")
    def test_simulator_rechecks_after_revocation_including_get_and_shared_endpoints(self):
        for url, name in WRITE_EFFECTS.items():
            with self.subTest(name=name), patch.dict(os.environ, {"GLADO_WB_WRITE_" + name.upper(): "false"}):
                self.assertEqual(write_effect(url + "?id=1"), name)
                with self.assertRaises(ValueError):
                    wb_transport_url(url + "?id=1")
        for name, ordinary in (("price_rollback", "price"), ("ab_restore", "photo_order"),
                               ("ab_change", "photo_order"), ("ab_change", "media_upload"),
                               ("joint_plan", "price"), ("joint_plan", "bid")):
            url = next(url for url, value in WRITE_EFFECTS.items() if value == ordinary)
            with self.subTest(name=name), patch.dict(os.environ, {"GLADO_WB_WRITE_" + name.upper(): "false"}):
                with wb_operation(name), self.assertRaises(ValueError):
                    wb_transport_url(url)
                self.assertTrue(wb_transport_url(url).startswith("http://127.0.0.1:8195/wb/"))

