"""加密存档：把一次导出的文件打成一个口令保护的 .vault。

为什么不用 AES：本机离线、装不上 `cryptography`，而自己实现 AES 是拿交付
质量开玩笑。这里用的是**只用标准库**的 encrypt-then-MAC 构造：

    k_enc, k_mac = PBKDF2-HMAC-SHA256(口令, 盐, 600_000 次, 64 字节)
    密钥流       = HMAC-SHA256(k_enc, nonce || counter)   （CTR 式，32 字节一块）
    密文         = 明文 XOR 密钥流
    标签         = HMAC-SHA256(k_mac, 头部 || 密文)[:32]

这不是自创密码学：PRF 是 HMAC-SHA256，用法是标准的「密钥流 + 认证标签」，
错口令 / 改过文件都会在验标签这一步失败，不会解出半截明文。

文件格式（全部大端、定长）：

    magic(8) "CFVAULT1" | salt(16) | nonce(16) | tag(32) | ciphertext(*)
"""

from __future__ import annotations

import hashlib
import hmac
import io
import secrets
import zipfile
from pathlib import Path

MAGIC = b"CFVAULT1"
SALT_LEN = 16
NONCE_LEN = 16
TAG_LEN = 32
BLOCK = 32
KDF_ITERATIONS = 600_000
MIN_PASSPHRASE = 8


class VaultError(Exception):
    """存档相关的中文错误（口令错、文件被动过、依赖缺失等）。"""


def _kdf(passphrase: str, salt: bytes) -> tuple[bytes, bytes]:
    if len(passphrase) < MIN_PASSPHRASE:
        raise VaultError(f"口令太短：至少 {MIN_PASSPHRASE} 位，建议用一句你能记住的话。")
    material = hashlib.pbkdf2_hmac(
        "sha256",
        passphrase.encode("utf-8"),
        salt,
        KDF_ITERATIONS,
        dklen=64,
    )
    return material[:32], material[32:]


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def _tag(key: bytes, header: bytes, ciphertext: bytes) -> bytes:
    return hmac.new(key, header + ciphertext, hashlib.sha256).digest()[:TAG_LEN]


def encrypt_bytes(data: bytes, passphrase: str) -> bytes:
    """加密任意字节串，返回可以整块写盘的内容。"""
    salt = secrets.token_bytes(SALT_LEN)
    nonce = secrets.token_bytes(NONCE_LEN)
    k_enc, k_mac = _kdf(passphrase, salt)
    ciphertext = bytes(a ^ b for a, b in zip(data, _keystream(k_enc, nonce, len(data))))
    header = MAGIC + salt + nonce
    return header + _tag(k_mac, header, ciphertext) + ciphertext


def decrypt_bytes(blob: bytes, passphrase: str) -> bytes:
    """解开 encrypt_bytes 的结果；口令错或文件被改过都抛 VaultError。"""
    head = len(MAGIC) + SALT_LEN + NONCE_LEN
    if len(blob) < head + TAG_LEN or not blob.startswith(MAGIC):
        raise VaultError("这不是 CreatorFlow 的加密存档，或者文件已经损坏。")
    salt = blob[len(MAGIC) : len(MAGIC) + SALT_LEN]
    nonce = blob[len(MAGIC) + SALT_LEN : head]
    tag = blob[head : head + TAG_LEN]
    ciphertext = blob[head + TAG_LEN :]
    k_enc, k_mac = _kdf(passphrase, salt)
    expected = _tag(k_mac, blob[:head], ciphertext)
    if not hmac.compare_digest(tag, expected):
        raise VaultError("口令不对，或者这个文件被人改过。")
    return bytes(a ^ b for a, b in zip(ciphertext, _keystream(k_enc, nonce, len(ciphertext))))


def pack(files: dict[str, bytes]) -> bytes:
    """把 {文件名: 内容} 打成 zip（不落任何临时文件）。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, payload in files.items():
            zf.writestr(name, payload)
    return buffer.getvalue()


def unpack(data: bytes) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return {item.filename: zf.read(item) for item in zf.infolist() if not item.is_dir()}
    except zipfile.BadZipFile as exc:  # pragma: no cover - 正常路径不会走到
        raise VaultError("存档解压失败：内容不是有效的打包文件。") from exc


def build_vault(files: dict[str, bytes], passphrase: str) -> bytes:
    """打包 + 加密，一步到位。"""
    return encrypt_bytes(pack(files), passphrase)


def open_vault(blob: bytes, passphrase: str) -> dict[str, bytes]:
    """解密 + 解包。"""
    return unpack(decrypt_bytes(blob, passphrase))


def write_file(path: Path | str, blob: bytes) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(blob)
    return target


def collect_export_files(paths: list[Path]) -> dict[str, bytes]:
    """把导出目录里刚生成的文件读成 {文件名: 字节}，同名只留一个。"""
    files: dict[str, bytes] = {}
    for item in paths:
        path = Path(item)
        if path.is_file():
            files[path.name] = path.read_bytes()
    return files
