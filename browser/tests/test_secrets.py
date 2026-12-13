"""The ERP login and the grant key may come from files (`<NAME>_FILE`, Compose file secrets)."""

from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import erp

import main

_READERS: list[Callable[[str], str]] = [main.secret, erp.secret]


@pytest.mark.parametrize("secret", _READERS, ids=["browser", "erp"])
def test_a_secret_is_read_from_its_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, secret: Callable[[str], str]
) -> None:
    monkeypatch.delenv("ERP_PASSWORD", raising=False)
    monkeypatch.delenv("ERP_PASSWORD_FILE", raising=False)
    assert secret("ERP_PASSWORD") == ""
    monkeypatch.setenv("ERP_PASSWORD", "from-env")
    assert secret("ERP_PASSWORD") == "from-env"
    path = tmp_path / "erp_password"
    path.write_text("from-file\n")
    monkeypatch.setenv("ERP_PASSWORD_FILE", str(path))
    with pytest.raises(ValueError, match="both set") as refused:
        secret("ERP_PASSWORD")
    assert "from-" not in str(refused.value)
    monkeypatch.setenv("ERP_PASSWORD", "")
    assert secret("ERP_PASSWORD") == "from-file"
    monkeypatch.setenv("ERP_PASSWORD_FILE", str(tmp_path / "gone"))
    with pytest.raises(OSError):
        secret("ERP_PASSWORD")


def test_the_browser_service_takes_both_secrets_from_files_and_refuses_empty_ones(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("ERP_PASSWORD", "BROWSER_SERVICE_KEY"):
        monkeypatch.delenv(name, raising=False)
        (tmp_path / name).write_text("s" * 40)
        monkeypatch.setenv(f"{name}_FILE", str(tmp_path / name))
    monkeypatch.setenv("ERP_USERNAME", "robot")
    config = main.config_from_env()
    assert config.key == config.erp.password == "s" * 40
    (tmp_path / "BROWSER_SERVICE_KEY").write_text("")
    with pytest.raises(ValueError, match="BROWSER_SERVICE_KEY"):
        main.config_from_env()
    (tmp_path / "BROWSER_SERVICE_KEY").write_text("s" * 40)
    (tmp_path / "ERP_PASSWORD").write_text("\n")
    with pytest.raises(ValueError, match="ERP_PASSWORD"):
        main.config_from_env()


def test_the_erp_refuses_to_start_with_an_empty_password_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "password").write_text("")
    monkeypatch.delenv("ERP_PASSWORD", raising=False)
    monkeypatch.setenv("ERP_PASSWORD_FILE", str(tmp_path / "password"))
    monkeypatch.setenv("ERP_USERNAME", "robot")
    monkeypatch.setenv("ERP_PORT", "0")
    with pytest.raises(ValueError, match="must be set"):
        erp.main()
