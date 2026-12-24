"""Non-secret, opaque installation identity shared by the local observer and its feed."""
import hashlib
import os
from pathlib import Path


def checkout_scope(root=None):
    root = Path(__file__).resolve().parents[2] if root is None else Path(root).resolve()
    return hashlib.sha256(os.fsencode(root)).hexdigest()[:32]
