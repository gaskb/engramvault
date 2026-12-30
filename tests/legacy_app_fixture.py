"""Existing-version fixture: an explicitly migrated LAN vault with a legacy credential."""

from engramvault.db.engine import Database
from engramvault.web.app import create_app

LEGACY_TOKEN = "test-existing-legacy-admin-credential"
ADMIN_HEADERS = {"Authorization": f"Bearer {LEGACY_TOKEN}"}


def create_legacy_app(db_path):
    db = Database(db_path)
    db.set_setting("security_access_policy", "legacy")
    if not db.get_setting("security_api_token"):
        db.set_setting("security_api_token", LEGACY_TOKEN)
    return create_app(db_path)
