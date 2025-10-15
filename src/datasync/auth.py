"""Credential resolution chain for datasync backends.

Credentials are resolved in the following order:

1. Explicit values passed to :class:`Credentials` constructor.
2. Environment variables (``AWS_ACCESS_KEY_ID`` / ``AWS_SECRET_ACCESS_KEY``
   / ``AWS_SESSION_TOKEN`` / ``AWS_PROFILE``).
3. IAM instance profile / ECS task role (delegated to boto3's default chain).

For GCS, the library relies on ``GOOGLE_APPLICATION_CREDENTIALS`` env var or
the Application Default Credentials (ADC) chain.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# Environment variable names
_ENV_ACCESS_KEY = "AWS_ACCESS_KEY_ID"
_ENV_SECRET_KEY = "AWS_SECRET_ACCESS_KEY"
_ENV_SESSION_TOKEN = "AWS_SESSION_TOKEN"
_ENV_PROFILE = "AWS_PROFILE"
_ENV_REGION = "AWS_DEFAULT_REGION"
_ENV_ENDPOINT = "AWS_ENDPOINT_URL"


@dataclass
class Credentials:
    """Credential container for storage backends.

    Supports three resolution modes:

    * **Explicit**: pass ``access_key`` and ``secret_key`` directly.
    * **Environment**: set ``AWS_ACCESS_KEY_ID`` / ``AWS_SECRET_ACCESS_KEY``
      (and optionally ``AWS_SESSION_TOKEN``).
    * **IAM / ADC**: leave all fields as ``None``; boto3 / google-auth will
      walk their own credential chains (instance profile, ECS task role, etc.).

    Args:
        access_key: AWS access key ID.  When ``None``, falls back to env.
        secret_key: AWS secret access key.  When ``None``, falls back to env.
        session_token: Optional AWS session token for temporary credentials.
        profile: AWS named profile (``~/.aws/credentials``).  Ignored when
            explicit keys are provided.
        region: AWS region name.  Defaults to ``"us-east-1"`` when not set
            anywhere in the environment.
        endpoint_url: Override the S3 endpoint URL.  Useful for local testing
            with MinIO or LocalStack.

    Example — explicit keys::

        creds = Credentials(
            access_key="AKIAIOSFODNN7EXAMPLE",
            secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        )

    Example — environment variables (no constructor args needed)::

        # Set in shell:
        # export AWS_ACCESS_KEY_ID=...
        # export AWS_SECRET_ACCESS_KEY=...
        creds = Credentials.from_env()

    Example — IAM role (EC2 / ECS / Lambda)::

        creds = Credentials()   # boto3 handles the rest
    """

    access_key: str | None = field(default=None, repr=False)
    secret_key: str | None = field(default=None, repr=False)
    session_token: str | None = field(default=None, repr=False)
    profile: str | None = None
    region: str | None = None
    endpoint_url: str | None = field(default=None, repr=False)

    # Resolved values (populated by __post_init__)
    _resolved_access_key: str | None = field(default=None, init=False, repr=False)
    _resolved_secret_key: str | None = field(default=None, init=False, repr=False)
    _resolved_session_token: str | None = field(default=None, init=False, repr=False)
    _resolved_region: str = field(default="us-east-1", init=False, repr=False)

    def __post_init__(self) -> None:
        self._resolve()

    def _resolve(self) -> None:
        """Walk the credential chain and populate resolved fields."""
        # Explicit keys take top priority
        if self.access_key and self.secret_key:
            self._resolved_access_key = self.access_key
            self._resolved_secret_key = self.secret_key
            self._resolved_session_token = self.session_token
            logger.debug("Credentials: using explicit access key %s***", self.access_key[:4])
        else:
            # Try environment variables
            env_access = os.environ.get(_ENV_ACCESS_KEY)
            env_secret = os.environ.get(_ENV_SECRET_KEY)
            if env_access and env_secret:
                self._resolved_access_key = env_access
                self._resolved_secret_key = env_secret
                self._resolved_session_token = os.environ.get(_ENV_SESSION_TOKEN)
                logger.debug("Credentials: using environment variables")
            else:
                # Fall through to boto3's built-in chain (IAM / profile / etc.)
                logger.debug("Credentials: delegating to boto3 credential chain")

        # Resolve region
        self._resolved_region = (
            self.region
            or os.environ.get(_ENV_REGION)
            or "us-east-1"
        )

        # Profile is passed through; don't resolve here
        if self.profile:
            logger.debug("Credentials: using AWS profile %r", self.profile)

    @classmethod
    def from_env(cls) -> "Credentials":
        """Create credentials from environment variables.

        Raises:
            EnvironmentError: If ``AWS_ACCESS_KEY_ID`` or
                ``AWS_SECRET_ACCESS_KEY`` is not set.

        Returns:
            A :class:`Credentials` instance backed by env vars.
        """
        access = os.environ.get(_ENV_ACCESS_KEY)
        secret = os.environ.get(_ENV_SECRET_KEY)
        if not access or not secret:
            raise EnvironmentError(
                f"Missing required environment variables: "
                f"{_ENV_ACCESS_KEY} and/or {_ENV_SECRET_KEY}"
            )
        return cls(
            access_key=access,
            secret_key=secret,
            session_token=os.environ.get(_ENV_SESSION_TOKEN),
            region=os.environ.get(_ENV_REGION),
        )

    @classmethod
    def from_profile(cls, profile: str, region: str | None = None) -> "Credentials":
        """Create credentials from a named AWS profile.

        Args:
            profile: AWS profile name from ``~/.aws/credentials``.
            region: Optional region override.

        Returns:
            A :class:`Credentials` instance backed by the named profile.
        """
        return cls(profile=profile, region=region)

    def to_boto3_kwargs(self) -> dict[str, str | None]:
        """Return kwargs suitable for ``boto3.Session(**kwargs)``.

        Values that are ``None`` are excluded so boto3 can fill them from
        its own chain.

        Returns:
            Dict with keys: ``aws_access_key_id``, ``aws_secret_access_key``,
            ``aws_session_token``, ``region_name``, ``profile_name``.
        """
        kwargs: dict[str, str | None] = {
            "region_name": self._resolved_region,
        }
        if self._resolved_access_key:
            kwargs["aws_access_key_id"] = self._resolved_access_key
        if self._resolved_secret_key:
            kwargs["aws_secret_access_key"] = self._resolved_secret_key
        if self._resolved_session_token:
            kwargs["aws_session_token"] = self._resolved_session_token
        if self.profile and not self._resolved_access_key:
            kwargs["profile_name"] = self.profile
        return kwargs

    @property
    def is_anonymous(self) -> bool:
        """Return ``True`` if no credentials are configured at all."""
        return (
            not self._resolved_access_key
            and not self._resolved_secret_key
            and not self.profile
            and _ENV_ACCESS_KEY not in os.environ
        )

    def __repr__(self) -> str:
        key_hint = f"{self._resolved_access_key[:4]}***" if self._resolved_access_key else "None"
        return (
            f"Credentials(access_key={key_hint!r}, "
            f"region={self._resolved_region!r}, "
            f"profile={self.profile!r})"
        )
