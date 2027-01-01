import json
import logging
import subprocess
from pathlib import Path
from unittest import mock

import boto3
import pytest

from aws_annoying.session_manager.errors import PluginNotInstalledError
from aws_annoying.session_manager.session_manager import (
    MIN_PLUGIN_VERSION_STR,
    SessionManager,
    _is_supported_version,
    _parse_version,
)

pytestmark = [
    pytest.mark.unit,
]


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("1.2.764.0", (1, 2, 764, 0)),
        ("1.2.896.0\n", (1, 2, 896, 0)),
        ("1.2.764", (1, 2, 764)),
        ("", None),
        ("not-a-version", None),
        ("1.2.764-beta", None),
    ],
)
def test_parse_version(version: str, expected: tuple[int, ...] | None) -> None:
    assert _parse_version(version) == expected


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("1.2.814.0", True),
        ("1.2.896.0", True),
        ("1.3.0.0", True),
        ("2.0.0.0", True),
        ("1.2.814", True),
        ("1.2.804.0", False),
        ("1.2.804", False),
        ("1.2.764.0", False),
        ("1.2.500.0", False),
        ("1.1.999.0", False),
        ("invalid", False),
    ],
)
def test_is_supported_version(version: str, *, expected: bool) -> None:
    assert _is_supported_version(version) is expected


class TestVerifyInstallation:
    def test_returns_false_when_binary_not_found(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Arrange
        monkeypatch.setattr("shutil.which", mock.MagicMock(return_value=None))
        monkeypatch.setattr(
            "aws_annoying.session_manager.session_manager.is_windows", mock.MagicMock(return_value=False)
        )
        session_manager = SessionManager()

        # Act
        is_installed, binary_path, version = session_manager.verify_installation()

        # Assert
        assert is_installed is False
        assert binary_path is None
        assert version is None

    def test_returns_true_with_valid_version(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        # Arrange
        plugin_path = tmp_path / "session-manager-plugin"
        monkeypatch.setattr("shutil.which", mock.MagicMock(return_value=str(plugin_path)))
        monkeypatch.setattr(
            subprocess,
            "run",
            mock.MagicMock(return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout=b"1.2.896.0\n")),
        )
        session_manager = SessionManager()

        # Act
        is_installed, binary_path, version = session_manager.verify_installation()

        # Assert
        assert is_installed is True
        assert binary_path == plugin_path.absolute()
        assert version == "1.2.896.0"

    def test_returns_false_with_invalid_version_output(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        # Arrange
        plugin_path = tmp_path / "session-manager-plugin"
        monkeypatch.setattr("shutil.which", mock.MagicMock(return_value=str(plugin_path)))
        monkeypatch.setattr(
            subprocess,
            "run",
            mock.MagicMock(return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout=b"unexpected\n")),
        )
        session_manager = SessionManager()

        # Act
        is_installed, binary_path, version = session_manager.verify_installation()

        # Assert
        assert is_installed is False
        assert binary_path == plugin_path.absolute()
        assert version == "unexpected"


class TestGetProfileName:
    @pytest.fixture(autouse=True)
    def _aws_env(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
            monkeypatch.delenv(name, raising=False)

        # Boto3 raises an error for a profile that doesn't exist
        config_file = tmp_path / "config"
        config_file.write_text("[profile mfa]\nregion = us-east-1\n")
        monkeypatch.setenv("AWS_CONFIG_FILE", str(config_file))
        monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))

    def test_returns_empty_when_not_configured(self) -> None:
        assert SessionManager()._get_profile_name() == ""

    @pytest.mark.parametrize("env_name", ["AWS_PROFILE", "AWS_DEFAULT_PROFILE"])
    def test_returns_profile_from_env(self, monkeypatch: pytest.MonkeyPatch, env_name: str) -> None:
        monkeypatch.setenv(env_name, "mfa")

        assert SessionManager()._get_profile_name() == "mfa"

    def test_returns_empty_when_access_key_in_env_takes_precedence(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AWS_PROFILE", "mfa")
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")

        assert SessionManager()._get_profile_name() == ""

    def test_prefers_explicit_profile_over_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AWS_PROFILE", "mfa")
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
        session = mock.MagicMock()
        session._session.instance_variables.return_value = {"profile": "explicit"}

        assert SessionManager(session=session)._get_profile_name() == "explicit"


class TestBuildCommand:
    def test_raises_when_plugin_not_installed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Arrange
        session_manager = SessionManager()
        monkeypatch.setattr(
            session_manager,
            "verify_installation",
            mock.MagicMock(return_value=(False, None, None)),
        )

        # Act & Assert
        with pytest.raises(PluginNotInstalledError):
            session_manager.build_command(
                target="i-1234567890abcdef0",
                document_name="SSM-SessionManagerRunShell",
                parameters={},
            )

    def test_passes_empty_profile_when_no_explicit_profile_configured(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Arrange
        monkeypatch.delenv("AWS_PROFILE", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)

        session = boto3.session.Session(region_name="ap-northeast-2")
        assert session.profile_name == "default"

        ssm_response = {
            "SessionId": "session-123",
            "TokenValue": "token-abc",
            "StreamUrl": "wss://ssmmessages.ap-northeast-2.amazonaws.com/v1/data-channel/session-123",
        }
        mock_ssm = mock.MagicMock()
        mock_ssm.start_session.return_value = ssm_response
        monkeypatch.setattr(session, "client", mock.MagicMock(return_value=mock_ssm))

        session_manager = SessionManager(session=session)
        monkeypatch.setattr(
            session_manager,
            "verify_installation",
            mock.MagicMock(return_value=(True, Path("/usr/local/bin/session-manager-plugin"), "1.2.896.0")),
        )

        # Act
        with caplog.at_level(logging.WARNING):
            command = session_manager.build_command(
                target="i-1234567890abcdef0",
                document_name="SSM-SessionManagerRunShell",
                parameters={},
            )

        # Assert
        mock_ssm.start_session.assert_called_once_with(
            Target="i-1234567890abcdef0",
            DocumentName="SSM-SessionManagerRunShell",
            Parameters={},
        )
        assert command == [
            str(Path("/usr/local/bin/session-manager-plugin")),
            json.dumps(ssm_response),
            "ap-northeast-2",
            "StartSession",
            "",
            json.dumps({"Target": "i-1234567890abcdef0"}),
            "https://ssm.ap-northeast-2.amazonaws.com",
        ]
        assert caplog.records == []

    def test_passes_explicit_profile_name_when_configured(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Arrange
        monkeypatch.setenv("AWS_PROFILE", "default")
        session = boto3.session.Session(profile_name="default", region_name="us-east-1")

        ssm_response = {"SessionId": "session-456", "TokenValue": "token-def", "StreamUrl": "wss://example.com"}
        mock_ssm = mock.MagicMock()
        mock_ssm.start_session.return_value = ssm_response
        monkeypatch.setattr(session, "client", mock.MagicMock(return_value=mock_ssm))

        session_manager = SessionManager(session=session)
        monkeypatch.setattr(
            session_manager,
            "verify_installation",
            mock.MagicMock(return_value=(True, Path("/usr/local/bin/session-manager-plugin"), "1.2.814.0")),
        )

        # Act
        command = session_manager.build_command(
            target="i-1234567890abcdef0",
            document_name="SSM-SessionManagerRunShell",
            parameters={},
            reason="maintenance",
        )

        # Assert
        mock_ssm.start_session.assert_called_once_with(
            Target="i-1234567890abcdef0",
            DocumentName="SSM-SessionManagerRunShell",
            Parameters={},
            Reason="maintenance",
        )
        assert command[4] == "default"

    def test_warns_when_plugin_version_is_older_than_minimum(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Arrange
        session = boto3.session.Session(region_name="us-east-1")
        mock_ssm = mock.MagicMock()
        mock_ssm.start_session.return_value = {"SessionId": "session-789"}
        monkeypatch.setattr(session, "client", mock.MagicMock(return_value=mock_ssm))

        session_manager = SessionManager(session=session)
        monkeypatch.setattr(
            session_manager,
            "verify_installation",
            mock.MagicMock(return_value=(True, Path("/usr/local/bin/session-manager-plugin"), "1.2.804.0")),
        )

        # Act
        with caplog.at_level(logging.WARNING):
            session_manager.build_command(
                target="i-1234567890abcdef0",
                document_name="SSM-SessionManagerRunShell",
                parameters={},
            )

        # Assert
        assert len(caplog.records) == 1
        assert "1.2.804.0" in caplog.records[0].message
        assert MIN_PLUGIN_VERSION_STR in caplog.records[0].message
