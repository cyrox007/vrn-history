"""Переход между нагрузочной фазой и проверкой ограничения размера документа."""
import unittest
from unittest.mock import patch
from scientific_export_load_profile import oversize_probe


class ScientificExportAdmissionTests(unittest.TestCase):
    def test_only_confirmed_nginx_limit_retried(self):
        rejected={"status":503,"admission_status":"REJECTED","retry_after_s":10}
        oversized={"status":422,"admission_status":None,"retry_after_s":None}
        with patch("scientific_export_load_profile.fetch",side_effect=[rejected,oversized]) as fetch, patch("scientific_export_load_profile.sleep") as sleep:
            row=oversize_probe("http://test","docx",1)
            self.assertEqual(row["status"],422)
            self.assertEqual(row["admission_retries"],[rejected])
            self.assertEqual(fetch.call_count,2)
            sleep.assert_called_once_with(10)

    def test_backend_or_persistent_admission_failure_not_accepted(self):
        for status in ("PASSED",None):
            with patch("scientific_export_load_profile.fetch",return_value={"status":503,"admission_status":status,"retry_after_s":10}) as fetch:
                self.assertEqual(oversize_probe("http://test","pdf",1)["status"],503)
                self.assertEqual(fetch.call_count,1)
        with patch("scientific_export_load_profile.fetch",side_effect=lambda *args:{"status":503,"admission_status":"REJECTED","retry_after_s":10}) as fetch, patch("scientific_export_load_profile.sleep") as sleep:
            self.assertEqual(oversize_probe("http://test","docx",1)["status"],503)
            self.assertEqual(fetch.call_count,3)
            self.assertEqual(sleep.call_count,2)
