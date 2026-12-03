import pytest
from agent_runtime.assets.signing import (
    AssetTokenError,
    derive_signing_key,
    sign_asset_token,
    sniff_image_mime,
    verify_asset_token,
)


def test_token_roundtrip():
    key = derive_signing_key("jwt-secret")
    token = sign_asset_token({"uid": 7}, key, 60)
    assert verify_asset_token(token, key)["uid"] == 7


def test_tampered_token_rejected():
    key = derive_signing_key("jwt-secret")
    token = sign_asset_token({"uid": 7}, key, 60)
    with pytest.raises(AssetTokenError) as exc:
        verify_asset_token(token[:-2] + "xx", key)
    assert exc.value.reason == "bad_signature"


def test_expired_token_rejected():
    key = derive_signing_key("jwt-secret")
    token = sign_asset_token({"uid": 7}, key, -1)
    with pytest.raises(AssetTokenError) as exc:
        verify_asset_token(token, key)
    assert exc.value.reason == "expired"


def test_sniff_image_mime_accepts_known_formats():
    assert sniff_image_mime(b"\x89PNG\r\n\x1a\n" + b"0") == "image/png"
    assert sniff_image_mime(b"\xff\xd8\xff\xe0" + b"0") == "image/jpeg"
    assert sniff_image_mime(b"GIF89a" + b"0") == "image/gif"
    assert sniff_image_mime(b"RIFF\x00\x00\x00\x00WEBP" + b"0") == "image/webp"


def test_sniff_image_mime_rejects_svg_html_text():
    assert sniff_image_mime(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>") is None
    assert sniff_image_mime(b"<html></html>") is None
    assert sniff_image_mime(b"hello") is None
