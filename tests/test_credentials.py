"""密钥持久化：默认不存在、写入可读、关闭即删、坏文件当没有。

这一组测的是"承诺"：界面上说默认不落盘，就必须真的不落盘；
说关掉会删除，就必须删掉——安全相关的文案不能只是文案。
"""

from __future__ import annotations

import json

from services import credentials


def test_nothing_saved_by_default(tmp_path):
    assert credentials.load(tmp_path) is None
    assert credentials.exists(tmp_path) is False


def test_save_then_load(tmp_path):
    saved = credentials.save(tmp_path, "  sk-test-1234567890  ")
    assert saved is not None
    assert saved.api_key == "sk-test-1234567890"  # 两端空白被去掉

    loaded = credentials.load(tmp_path)
    assert loaded is not None
    assert loaded.api_key == "sk-test-1234567890"
    assert loaded.saved_at
    assert credentials.exists(tmp_path)


def test_file_is_plain_json_with_one_secret_field(tmp_path):
    credentials.save(tmp_path, "sk-test-abcdef")
    raw = json.loads(credentials.credentials_path(tmp_path).read_text(encoding="utf-8"))
    assert raw["api_key"] == "sk-test-abcdef"
    assert "warning" in raw  # 文件自己写着"这是明文"


def test_clear_removes_file(tmp_path):
    credentials.save(tmp_path, "sk-test-abcdef")
    assert credentials.clear(tmp_path) is True
    assert credentials.load(tmp_path) is None
    assert credentials.exists(tmp_path) is False
    # 再删一次不算错，只是没删到东西
    assert credentials.clear(tmp_path) is False


def test_saving_empty_key_means_clear(tmp_path):
    credentials.save(tmp_path, "sk-test-abcdef")
    assert credentials.save(tmp_path, "   ") is None
    assert credentials.load(tmp_path) is None


def test_corrupted_file_is_ignored(tmp_path):
    path = credentials.credentials_path(tmp_path)
    path.write_text("{oops", encoding="utf-8")
    assert credentials.load(tmp_path) is None


def test_empty_field_is_ignored(tmp_path):
    path = credentials.credentials_path(tmp_path)
    path.write_text(json.dumps({"api_key": "  "}), encoding="utf-8")
    assert credentials.load(tmp_path) is None


def test_mask_never_shows_full_key():
    masked = credentials.mask("sk-1234567890abcdef")
    assert masked.startswith("sk-1")
    assert masked.endswith("cdef")
    assert "234567890abc" not in masked


def test_mask_short_key():
    assert credentials.mask("abc") == "ab…"
    assert credentials.mask("") == "（空）"
