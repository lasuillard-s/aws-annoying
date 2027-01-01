import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import boto3

from aws_annoying.utils.platform import is_windows

from .errors import PluginNotInstalledError

logger = logging.getLogger(__name__)

# Minimum Session Manager plugin version that signs OpenDataChannel requests with SigV4 for every kind of profile.
# AWS requires 1.2.764.0, but that version only signs reliably with credentials it can read locally (e.g. static keys):
#   - `aws login` profiles are supported since 1.2.804.0
#   - Before 1.2.814.0, requests to fetch credentials (e.g. SSO, assumed roles) are sent to the SSM endpoint and fail
# In both cases the plugin silently falls back to an unsigned request.
MIN_PLUGIN_VERSION = (1, 2, 814, 0)
MIN_PLUGIN_VERSION_STR = ".".join(str(part) for part in MIN_PLUGIN_VERSION)


class SessionManager:
    """AWS Session Manager plugin manager."""

    def __init__(self, *, session: boto3.session.Session | None = None) -> None:
        """Initialize SessionManager.

        Args:
            session: Boto3 session to use for AWS operations. The Session Manager plugin resolves credentials on
                its own, from the environment variables or the profile of this session, and they must be the same
                credentials as this session uses. Credentials passed directly to the session are not forwarded.
        """
        self.session = session or boto3.session.Session()

    def verify_installation(self) -> tuple[bool, Path | None, str | None]:
        """Verify installation of AWS Session Manager plugin.

        Returns:
            3-tuple of boolean flag indicating whether plugin installed, binary path and version string.
        """
        # Find plugin binary
        if not (binary_path := self._get_binary_path()):
            return False, None, None

        # Check version
        result_bytes = subprocess.run(  # noqa: S603
            [str(binary_path), "--version"],
            check=True,
            capture_output=True,
        )
        result = result_bytes.stdout.decode().strip()
        if _parse_version(result) is None:
            return False, binary_path, result

        return True, binary_path, result

    def _get_binary_path(self) -> Path | None:
        """Get the path to the session-manager-plugin binary."""
        binary_path_str = shutil.which("session-manager-plugin")
        if not binary_path_str:
            if is_windows():
                # Windows: use the default installation path
                binary_path = (
                    Path(os.environ["ProgramFiles"])  # noqa: SIM112
                    / "Amazon"
                    / "SessionManagerPlugin"
                    / "bin"
                    / "session-manager-plugin.exe"
                )
                if binary_path.is_file():
                    return binary_path.absolute()

            return None

        return Path(binary_path_str).absolute()

    # ------------------------------------------------------------------------
    # Command
    # ------------------------------------------------------------------------
    def build_command(
        self,
        target: str,
        document_name: str,
        parameters: dict[str, Any],
        reason: str | None = None,
    ) -> list[str]:
        """Build command for starting a session.

        Args:
            target: The target instance ID.
            document_name: The SSM document name to use for the session.
            parameters: The parameters to pass to the SSM document.
            reason: The reason for starting the session.

        Returns:
            The command to start the session.

        Required IAM Permissions:

        - `ssm:StartSession`
        - `ssmmessages:OpenDataChannel` (on `arn:aws:ssm:*:*:session/*`)
        """
        is_installed, binary_path, version = self.verify_installation()
        if not is_installed:
            msg = "Session Manager plugin is not installed."
            raise PluginNotInstalledError(msg)

        if version is not None and not _is_supported_version(version):
            logger.warning(
                "Installed Session Manager plugin version %s is older than %s. "
                "Please upgrade the plugin to ensure OpenDataChannel requests are signed with SigV4 "
                "for all types of AWS credentials (required starting May 28, 2027).",
                version,
                MIN_PLUGIN_VERSION_STR,
            )

        ssm = self.session.client("ssm")
        response = ssm.start_session(
            Target=target,
            DocumentName=document_name,
            Parameters=parameters,
            # ? Reason is optional but it doesn't allow empty string or `None`
            **({"Reason": reason} if reason else {}),
        )

        region = self.session.region_name
        return [
            str(binary_path),
            json.dumps(response),
            region,
            "StartSession",
            self._get_profile_name(),
            json.dumps({"Target": target}),
            f"https://ssm.{region}.amazonaws.com",
        ]

    def _get_profile_name(self) -> str:
        """Return the AWS profile name the plugin should use, or an empty string to use its default lookup."""
        session = self.session._session  # noqa: SLF001
        explicit_profile: str | None = session.instance_variables().get("profile")
        if explicit_profile:
            return explicit_profile

        # Boto3 prefers access keys in environment variables over the profile in `AWS_PROFILE`, but the plugin does
        # the opposite once it is given a profile. Leave it out so that both use the same credentials.
        if os.environ.get("AWS_ACCESS_KEY_ID"):
            return ""

        # Avoid boto3's fallback to "default", which forces session-manager-plugin to load a
        # [default] shared config profile and fail SigV4 signing in env-var/IAM-role environments.
        profile: str | None = session.profile
        return profile or ""


def _parse_version(version: str) -> tuple[int, ...] | None:
    """Parse a dot-separated numeric version string into a tuple of integers."""
    stripped = version.strip()
    if not re.fullmatch(r"\d+(?:\.\d+)*", stripped):
        return None

    return tuple(int(part) for part in stripped.split("."))


def _is_supported_version(version: str, *, min_version: tuple[int, ...] = MIN_PLUGIN_VERSION) -> bool:
    """Check whether the installed plugin version meets the minimum required version."""
    parsed = _parse_version(version)
    if parsed is None:
        return False

    length = max(len(parsed), len(min_version))
    padded_parsed = parsed + (0,) * (length - len(parsed))
    padded_min = min_version + (0,) * (length - len(min_version))
    return padded_parsed >= padded_min
