"""视觉能力：读图 → 资料。全部用 MockTransport，不联网。"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from config.settings import load_settings
from services.vision_service import (
    IMAGE_MAX_BYTES,
    VisionError,
    analyze_image,
    guess_title,
)

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _live_settings(tmp_path: Path, **over):
    env = {
        "base_url": "https://api.example.com/v1",
        "api_key": "sk-test-1234567890",
        "llm_mode": "live",
        "model": "deepseek-chat",
        "vision_model": "",
    }
    env.update(over)
    base = load_settings(dotenv="")
    from dataclasses import replace

    return replace(base, **env)


def _png(tmp_path: Path, name: str = "label.png", size: int | None = None) -> Path:
    path = tmp_path / name
    data = PNG_1PX if size is None else b"0" * size
    path.write_bytes(data)
    return path


def _transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def test_图片以_data_url_发给视觉模型(tmp_path):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen["body"] = body
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "## 关键信息\n- 价格 39 元"}}
                ]
            },
        )

    settings = _live_settings(tmp_path, vision_model="deepseek-vl-flash")
    result = analyze_image(settings, image_path=_png(tmp_path), transport=_transport(handler))

    assert seen["body"]["model"] == "deepseek-vl-flash"
    content = seen["body"]["messages"][1]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert seen["auth"] == "Bearer sk-test-1234567890"
    assert "39 元" in result.text
    assert result.model == "deepseek-vl-flash"


def test_没单独配视觉模型时跟随主模型(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "model": body["model"]})

    settings = _live_settings(tmp_path)
    result = analyze_image(settings, image_path=_png(tmp_path), transport=_transport(handler))
    assert result.model == "deepseek-chat"


def test_离线模式拒绝读图并说明怎么办(tmp_path):
    settings = load_settings(dotenv="")
    with pytest.raises(VisionError) as exc:
        analyze_image(settings, image_path=_png(tmp_path))
    assert "模型连接" in exc.value.message_zh


def test_图片过大直接拒绝(tmp_path):
    settings = _live_settings(tmp_path)
    big = _png(tmp_path, "big.png", size=IMAGE_MAX_BYTES + 1)
    with pytest.raises(VisionError) as exc:
        analyze_image(settings, image_path=big)
    assert "超过" in exc.value.message_zh


def test_空文件被拒(tmp_path):
    settings = _live_settings(tmp_path)
    empty = tmp_path / "empty.png"
    empty.write_bytes(b"")
    with pytest.raises(VisionError) as exc:
        analyze_image(settings, image_path=empty)
    assert "空文件" in exc.value.message_zh


def test_404_提示换成支持图片的模型(tmp_path):
    settings = _live_settings(tmp_path, vision_model="deepseek-chat")
    transport = _transport(lambda request: httpx.Response(404, json={"error": "not found"}))
    with pytest.raises(VisionError) as exc:
        analyze_image(settings, image_path=_png(tmp_path), transport=transport)
    assert "视觉" in exc.value.message_zh
    assert "deepseek-chat" in exc.value.message_zh


def test_401_报密钥问题(tmp_path):
    settings = _live_settings(tmp_path)
    transport = _transport(lambda request: httpx.Response(401, json={"error": "bad key"}))
    with pytest.raises(VisionError) as exc:
        analyze_image(settings, image_path=_png(tmp_path), transport=transport)
    assert "密钥" in exc.value.message_zh


def test_返回空内容时指出模型不支持图片(tmp_path):
    settings = _live_settings(tmp_path)
    transport = _transport(
        lambda request: httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})
    )
    with pytest.raises(VisionError) as exc:
        analyze_image(settings, image_path=_png(tmp_path), transport=transport)
    assert "不支持图片" in exc.value.message_zh


def test_网络错误被翻译成中文(tmp_path):
    settings = _live_settings(tmp_path)

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(VisionError) as exc:
        analyze_image(settings, image_path=_png(tmp_path), transport=_transport(boom))
    assert "无法连接" in exc.value.message_zh


def test_错误文案里不带明文密钥(tmp_path):
    settings = _live_settings(tmp_path)
    transport = _transport(
        lambda request: httpx.Response(400, text="bad request with sk-test-1234567890 inside")
    )
    with pytest.raises(VisionError) as exc:
        analyze_image(settings, image_path=_png(tmp_path), transport=transport)
    assert "sk-test-1234567890" not in exc.value.message_zh


def test_guess_title_用文件名去扩展名():
    assert guess_title("门店价签.png") == "门店价签"
    assert guess_title("photo.jpg") == "photo"
    assert guess_title("!!!.png") == "!!!"


def test_上传在写盘前就拒绝空文件与超限与错误后缀():
    """S-05：检查必须发生在 write_bytes 之前，否则失败一次就留一个孤儿文件。"""
    from services.vision_service import IMAGE_MAX_BYTES, validate_image_upload

    with pytest.raises(VisionError, match="空文件"):
        validate_image_upload("空.png", b"")
    with pytest.raises(VisionError, match="超过 5 MB"):
        validate_image_upload("大.png", b"x" * (IMAGE_MAX_BYTES + 1))
    with pytest.raises(VisionError, match="只支持 png / jpg / webp"):
        validate_image_upload("说明.txt", b"abc")
    # 正常图片不抛
    validate_image_upload("价签.JPG", b"x" * 1024)
