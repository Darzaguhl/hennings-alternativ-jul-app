"""A bucket that refuses us gives a message and a line in the log, not a bare server error."""
from unittest import mock

from botocore.exceptions import ClientError
from django.core.files.storage import FileSystemStorage

from .models import InventoryCategory, InventoryItem
from .tests_leder import Base
from .tests_photos import picture

REFUSED = ClientError({"Error": {"Code": "AccessDenied", "Message": "nope"}}, "PutObject")


class StorageDownTests(Base):
    def failing(self):
        return mock.patch.object(FileSystemStorage, "_save", side_effect=REFUSED)

    def test_a_profile_picture(self):
        with self.failing(), self.assertLogs("api.storage_errors", level="ERROR") as logged:
            reply = self.as_(self.leder).post(f"/api/users/{self.leder.id}/photo/", {"photo": picture()}, format="multipart")
        self.assertEqual(reply.status_code, 503)
        self.assertIn("AccessDenied", "\n".join(logged.output))
        self.leder.refresh_from_db()
        self.assertFalse(self.leder.avatar)

    def test_a_stock_photo(self):
        category, _ = InventoryCategory.objects.get_or_create(name="Testkategori")
        body = {"event": self.event.id, "category": category.id, "quantity": 1, "direction": "in", "photo": picture()}
        with self.failing(), self.assertLogs("api.storage_errors", level="ERROR"):
            reply = self.as_(self.leder).post("/api/inventory-items/", body, format="multipart")
        self.assertEqual(reply.status_code, 503)
        self.assertFalse(InventoryItem.objects.exists())
