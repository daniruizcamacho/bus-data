import json
import unittest
from pathlib import Path

SITE = Path(__file__).parent / "site"
APP_PACKAGE = "com.infoceanic.app"


class SiteTest(unittest.TestCase):
    def test_asset_links_let_the_app_open_the_links(self):
        statements = json.loads((SITE / ".well-known" / "assetlinks.json").read_text(encoding="utf-8"))
        packages = [
            statement["target"]["package_name"]
            for statement in statements
            if "delegate_permission/common.handle_all_urls" in statement["relation"]
        ]
        self.assertEqual(packages, [APP_PACKAGE])

    def test_fallback_page_opens_the_app_or_its_store_listing(self):
        page = (SITE / "open.html").read_text(encoding="utf-8")
        self.assertIn(f"scheme=busandalucia;package={APP_PACKAGE};", page)
        self.assertIn(f"https://play.google.com/store/apps/details?id={APP_PACKAGE}", page)

    def test_fallback_page_puts_the_shared_target_in_the_play_referrer(self):
        page = (SITE / "open.html").read_text(encoding="utf-8")
        self.assertIn("['city', 'line', 'stop']", page)
        self.assertIn("&referrer=${encodeURIComponent(referrer.toString())}", page)


if __name__ == "__main__":
    unittest.main()
