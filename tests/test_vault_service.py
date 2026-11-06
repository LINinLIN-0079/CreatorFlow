"""加密存档的单元测试：只测密码学与打包这两个硬事实。"""

from __future__ import annotations

import pytest

from services import vault_service as vault
from services.vault_service import VaultError

PASS = "本机离线也敢留底的九个字"


def test_roundtrip_bytes():
    payload = "甲方市场部：2026 年预算 120 万，联系人 13800001111".encode("utf-8")
    blob = vault.encrypt_bytes(payload, PASS)

    assert blob.startswith(vault.MAGIC)
    assert payload not in blob  # 明文不该出现在密文里
    assert vault.decrypt_bytes(blob, PASS) == payload


def test_same_input_produces_different_ciphertext():
    payload = b"same bytes"
    first = vault.encrypt_bytes(payload, PASS)
    second = vault.encrypt_bytes(payload, PASS)

    assert first != second  # 每次随机盐 + 随机 nonce
    assert vault.decrypt_bytes(first, PASS) == vault.decrypt_bytes(second, PASS) == payload


def test_wrong_passphrase_is_rejected():
    blob = vault.encrypt_bytes(b"secret", PASS)

    with pytest.raises(VaultError, match="口令不对"):
        vault.decrypt_bytes(blob, "完全不一样的another口令")


def test_tampering_is_detected():
    blob = bytearray(vault.encrypt_bytes(b"secret plan", PASS))
    blob[-1] ^= 0x01  # 改密文最后一个字节

    with pytest.raises(VaultError, match="口令不对"):
        vault.decrypt_bytes(bytes(blob), PASS)


def test_short_passphrase_refused():
    with pytest.raises(VaultError, match="口令太短"):
        vault.encrypt_bytes(b"x", "1234567")


def test_not_a_vault():
    with pytest.raises(VaultError, match="不是 CreatorFlow 的加密存档"):
        vault.decrypt_bytes(b"not a vault at all", PASS)


def test_vault_roundtrip_with_files():
    files = {
        "prj_demo_v1.md": "# 交付物\n正文".encode("utf-8"),
        "prj_demo_v1.映射表.txt": "〔手机1〕 -> 13800001111".encode("utf-8"),
    }
    blob = vault.build_vault(files, PASS)
    restored = vault.open_vault(blob, PASS)

    assert set(restored) == set(files)
    assert restored["prj_demo_v1.md"] == files["prj_demo_v1.md"]


def test_collect_export_files_skips_missing(tmp_path):
    real = tmp_path / "a.md"
    real.write_text("hello", encoding="utf-8")

    files = vault.collect_export_files([real, tmp_path / "nope.md"])

    assert files == {"a.md": b"hello"}
