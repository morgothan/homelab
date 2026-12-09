"""JSON persistence primitives used by web and worker processes."""

import json
import logging
import os
import tempfile
from typing import Any
from privacy import redact_data


log = logging.getLogger(__name__)


def load_json(path: str) -> Any | None:
    """Load JSON from PATH, returning ``None`` when it is absent or invalid."""
    try:
        with open(path, encoding="utf-8") as source:
            return json.load(source)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        log.warning("Failed to load %s: %s", path, error)
        return None


def _atomic_write(path: str, mode: str, writer) -> bool:
    """Replace PATH via a same-directory temp file, logging suppressed failures.

    Shared by JSON and binary persistence so both get identical durability
    semantics; WRITER receives the open destination handle.
    """
    temporary_path = None
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        descriptor, temporary_path = tempfile.mkstemp(
            dir=parent or ".", prefix=f".{os.path.basename(path)}.", suffix=".tmp")
        destination = (os.fdopen(descriptor, mode) if "b" in mode
                       else os.fdopen(descriptor, mode, encoding="utf-8"))
        with destination as handle:
            writer(handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_path, 0o644)
        os.replace(temporary_path, path)
        return True
    except (OSError, TypeError, ValueError) as error:
        log.warning("Failed to save %s: %s", path, error)
        if temporary_path:
            try:
                os.unlink(temporary_path)
            except FileNotFoundError:
                pass
            except OSError as cleanup_error:
                log.debug("Failed to remove temporary file %s: %s", temporary_path, cleanup_error)
    return False


def save_json(path: str, data: Any) -> bool:
    """Atomically replace PATH with a UTF-8 JSON representation of DATA.

    Errors are logged and suppressed for compatibility with the historical worker
    behavior: a transient persistence failure must not terminate a long-running
    collector process. Returns True once the file was replaced, False when the
    save failed and was suppressed.
    """
    return _atomic_write(
        path, "w",
        lambda handle: json.dump(redact_data(data), handle, ensure_ascii=False))


def save_bytes(path: str, data: bytes) -> bool:
    """Atomically replace PATH with DATA, creating parents as needed.

    Story images are written through this helper so a reader never observes a
    partially written file. Failure semantics match save_json: logged, suppressed,
    False returned.
    """
    return _atomic_write(path, "wb", lambda handle: handle.write(data))
