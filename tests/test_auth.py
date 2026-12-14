import json

import pytest

from shorts_scheduler import auth, config


def test_install_client_secret_accepts_desktop_client(tmp_path):
    src = tmp_path / "client.json"
    src.write_text(json.dumps({"installed": {"client_id": "placeholder", "client_secret": "placeholder"}}))
    assert not auth.has_client_secret()
    auth.install_client_secret(src)
    assert auth.has_client_secret()
    assert config.paths().client_secret_path.exists()


def test_install_client_secret_rejects_web_client(tmp_path):
    src = tmp_path / "client.json"
    src.write_text(json.dumps({"web": {"client_id": "placeholder"}}))
    with pytest.raises(ValueError, match="Desktop app"):
        auth.install_client_secret(src)
    assert not auth.has_client_secret()


def test_install_client_secret_rejects_garbage(tmp_path):
    src = tmp_path / "client.json"
    src.write_text("not json")
    with pytest.raises(ValueError, match="Cannot read"):
        auth.install_client_secret(src)


def test_missing_token_requires_sign_in(tmp_path):
    with pytest.raises(auth.ReauthRequired):
        auth.load_credentials(str(tmp_path / "missing.json"))
