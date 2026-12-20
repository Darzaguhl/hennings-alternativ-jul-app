"""When the file storage (the bucket) can't be reached or refuses us: say so, and put the reason in the log."""

import contextlib
import logging

from botocore.exceptions import BotoCoreError, ClientError
from rest_framework.exceptions import APIException

log = logging.getLogger(__name__)


class StorageUnavailable(APIException):
    status_code = 503
    default_detail = "Kunne ikke lagre bildet akkurat nå. Si fra til en ansvarlig hvis det varer."
    default_code = "storage_unavailable"


@contextlib.contextmanager
def storing():
    """Wrap a step that writes a file."""
    try:
        yield
    except (BotoCoreError, ClientError, OSError) as err:
        log.exception("Could not store a file")
        raise StorageUnavailable() from err
