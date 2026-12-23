"""Checkpoint encryption: AES-256-GCM bound to the tenant, no plaintext loads (ADR-048)."""

from __future__ import annotations

import base64
import os

import pytest

from src.core.errors import Forbidden
from src.core.tenancy import tenant_scope
from src.db.checkpointer import (
    Checkpointer,
    StrictEncryptedSerializer,
    TenantBoundCipher,
    decode_key,
)

T1, T2 = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01", "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a02"
KEY = os.urandom(32)


def _serde() -> StrictEncryptedSerializer:
    return StrictEncryptedSerializer(TenantBoundCipher(KEY))


def test_round_trip_in_the_same_tenant_and_ciphertext_hides_the_data() -> None:
    serde = _serde()
    value = {"question": "rebalance PF-A", "orders": [{"ticker": "NVTK", "qty": 10}]}
    with tenant_scope(T1):
        typ, blob = serde.dumps_typed(value)
        assert typ.endswith("+aes-256-gcm") and b"NVTK" not in blob
        assert serde.loads_typed((typ, blob)) == value


def test_another_tenant_cannot_decrypt_a_copied_row() -> None:
    serde = _serde()
    with tenant_scope(T1):
        data = serde.dumps_typed({"secret": "tenant one"})
    with tenant_scope(T2), pytest.raises(Forbidden):
        serde.loads_typed(data)


def test_tampered_ciphertext_is_refused() -> None:
    serde = _serde()
    with tenant_scope(T1):
        typ, blob = serde.dumps_typed("value")
        with pytest.raises(Forbidden):
            serde.loads_typed((typ, blob[:-1] + bytes([blob[-1] ^ 1])))


def test_unencrypted_data_is_never_loaded() -> None:
    plain = StrictEncryptedSerializer(TenantBoundCipher(KEY)).serde.dumps_typed({"x": 1})
    with tenant_scope(T1), pytest.raises(ValueError, match="unencrypted"):
        _serde().loads_typed(plain)


def test_no_tenant_no_checkpoint_io() -> None:
    with pytest.raises(Forbidden):
        _serde().dumps_typed("value")


def test_key_must_be_base64_aes_256() -> None:
    assert decode_key(base64.b64encode(KEY).decode()) == KEY
    with pytest.raises(ValueError, match="32 bytes"):
        decode_key(base64.b64encode(b"short").decode())
    with pytest.raises(ValueError, match="base64"):
        decode_key("not base64 !!")


def test_checkpointer_refuses_to_start_without_a_key() -> None:
    with pytest.raises(RuntimeError, match="CHECKPOINT_ENCRYPTION_KEY"):
        Checkpointer("postgresql://localhost/x", encryption_key=None)
