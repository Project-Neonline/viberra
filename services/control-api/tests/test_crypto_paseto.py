"""
Unit tests for crypto_paseto token expiration validation.

Tests cover:
- Valid tokens with exp in the future
- Expired tokens (exp in the past)
- Not-yet-valid tokens (nbf in the future)
- Clock skew tolerance for nbf validation
- Backward compatibility (tokens without exp/nbf)
- Malformed exp/nbf claims
"""

import pytest
import json
import pyseto
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

import sys
import os

# Add src directory to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from crypto_paseto import (
    verify_token,
    _validate_time_claims,
    _parse_iso_datetime,
    TokenExpiredError,
    TokenNotYetValidError,
    keyring,
    PasetoKeyPair,
    PasetoKeyRing,
    _CLOCK_SKEW_TOLERANCE,
)


# ===================== Test Fixtures =====================


def _generate_ed25519_pem_keys():
    """Generate Ed25519 key pair in PEM format for testing."""
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()

    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


@pytest.fixture(autouse=True)
def setup_test_keyring():
    """Setup a test keyring with fresh keys before each test."""
    # Generate fresh Ed25519 keys in PEM format
    priv_pem, pub_pem = _generate_ed25519_pem_keys()

    # Create pyseto keys from PEM
    priv_key = pyseto.Key.new(4, "public", priv_pem)
    pub_key = pyseto.Key.new(4, "public", pub_pem)

    pair = PasetoKeyPair(
        kid="test-kid",
        priv=priv_key,
        pub=pub_key,
    )

    # Reset and configure keyring
    keyring._by_kid = {}
    keyring._active_kid = None
    keyring.add_pair(pair, active=True)

    yield pair

    # Cleanup
    keyring._by_kid = {}
    keyring._active_kid = None


def create_test_token(claims: dict, key_pair: PasetoKeyPair = None) -> str:
    """Helper to create test tokens with specific claims."""
    if key_pair is None:
        key_pair = keyring.active
    tok = pyseto.encode(key_pair.priv, claims, serializer=json).decode()
    return tok


def iso_format(dt: datetime) -> str:
    """Convert datetime to ISO-8601 format with Z suffix."""
    return dt.isoformat().replace("+00:00", "Z")


# ===================== Test _validate_time_claims =====================


class TestValidateTimeClaims:
    """Tests for _validate_time_claims internal function."""

    def test_valid_exp_in_future(self):
        """Token with exp in the future should pass validation."""
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        payload = {"exp": iso_format(future)}

        # Should not raise
        _validate_time_claims(payload)

    def test_expired_token_raises(self):
        """Token with exp in the past should raise TokenExpiredError."""
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        payload = {"exp": iso_format(past)}

        with pytest.raises(TokenExpiredError, match="Token has expired"):
            _validate_time_claims(payload)

    def test_token_expires_exactly_now_raises(self):
        """Token that expires exactly now should raise TokenExpiredError."""
        now = datetime.now(timezone.utc)
        payload = {"exp": iso_format(now)}

        # exp <= now should be expired
        with pytest.raises(TokenExpiredError, match="Token has expired"):
            _validate_time_claims(payload)

    def test_nbf_in_past_passes(self):
        """Token with nbf in the past should pass validation."""
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        payload = {"nbf": iso_format(past)}

        # Should not raise
        _validate_time_claims(payload)

    def test_nbf_far_future_raises(self):
        """Token with nbf far in the future should raise TokenNotYetValidError."""
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        payload = {"nbf": iso_format(future)}

        with pytest.raises(TokenNotYetValidError, match="Token is not yet valid"):
            _validate_time_claims(payload)

    def test_nbf_within_clock_skew_passes(self):
        """Token with nbf slightly in future (within 60s skew) should pass."""
        # nbf is 30 seconds in the future, but clock skew tolerance is 60s
        slightly_future = datetime.now(timezone.utc) + timedelta(seconds=30)
        payload = {"nbf": iso_format(slightly_future)}

        # Should not raise due to 60s clock skew tolerance
        _validate_time_claims(payload)

    def test_nbf_exactly_at_skew_boundary_passes(self):
        """Token with nbf exactly at 60s in the future should pass."""
        # nbf is exactly 60 seconds in the future (at the boundary)
        at_boundary = datetime.now(timezone.utc) + timedelta(seconds=60)
        payload = {"nbf": iso_format(at_boundary)}

        # Should pass because now >= nbf - 60s
        _validate_time_claims(payload)

    def test_nbf_just_beyond_skew_raises(self):
        """Token with nbf just beyond clock skew should raise."""
        # nbf is 61 seconds in the future (just beyond tolerance)
        beyond_skew = datetime.now(timezone.utc) + timedelta(seconds=61)
        payload = {"nbf": iso_format(beyond_skew)}

        with pytest.raises(TokenNotYetValidError, match="Token is not yet valid"):
            _validate_time_claims(payload)

    def test_token_without_exp_passes(self):
        """Token without exp claim should pass (backward compatibility)."""
        payload = {"sub": "user123", "iss": "viberra-control"}

        # Should not raise
        _validate_time_claims(payload)

    def test_token_without_nbf_passes(self):
        """Token without nbf claim should pass (backward compatibility)."""
        payload = {"sub": "user123", "iss": "viberra-control"}

        # Should not raise
        _validate_time_claims(payload)

    def test_token_without_exp_or_nbf_passes(self):
        """Token without any time claims should pass (backward compatibility)."""
        payload = {"sub": "user123", "iss": "viberra-control", "scope": "read"}

        # Should not raise
        _validate_time_claims(payload)

    def test_malformed_exp_raises_value_error(self):
        """Token with malformed exp claim should raise ValueError."""
        payload = {"exp": "not-a-valid-date"}

        with pytest.raises(ValueError, match="Malformed exp claim"):
            _validate_time_claims(payload)

    def test_malformed_nbf_raises_value_error(self):
        """Token with malformed nbf claim should raise ValueError."""
        payload = {"nbf": "invalid-date-format"}

        with pytest.raises(ValueError, match="Malformed nbf claim"):
            _validate_time_claims(payload)

    def test_exp_as_integer_raises_value_error(self):
        """Token with exp as integer (not ISO string) should raise ValueError."""
        payload = {"exp": 1234567890}

        with pytest.raises(ValueError, match="Malformed exp claim"):
            _validate_time_claims(payload)

    def test_nbf_as_integer_raises_value_error(self):
        """Token with nbf as integer (not ISO string) should raise ValueError."""
        payload = {"nbf": 1234567890}

        with pytest.raises(ValueError, match="Malformed nbf claim"):
            _validate_time_claims(payload)

    def test_exp_as_none_raises_value_error(self):
        """Token with exp as None should raise ValueError."""
        payload = {"exp": None}

        with pytest.raises(ValueError, match="Malformed exp claim"):
            _validate_time_claims(payload)

    def test_nbf_as_none_raises_value_error(self):
        """Token with nbf as None should raise ValueError."""
        payload = {"nbf": None}

        with pytest.raises(ValueError, match="Malformed nbf claim"):
            _validate_time_claims(payload)

    def test_exp_empty_string_raises_value_error(self):
        """Token with exp as empty string should raise ValueError."""
        payload = {"exp": ""}

        with pytest.raises(ValueError, match="Malformed exp claim"):
            _validate_time_claims(payload)

    def test_both_exp_and_nbf_valid(self):
        """Token with both valid exp and nbf should pass."""
        now = datetime.now(timezone.utc)
        payload = {
            "nbf": iso_format(now - timedelta(minutes=5)),
            "exp": iso_format(now + timedelta(hours=1)),
        }

        # Should not raise
        _validate_time_claims(payload)

    def test_valid_nbf_but_expired_raises_expired(self):
        """Token with valid nbf but expired exp should raise TokenExpiredError."""
        now = datetime.now(timezone.utc)
        payload = {
            "nbf": iso_format(now - timedelta(hours=2)),
            "exp": iso_format(now - timedelta(hours=1)),
        }

        with pytest.raises(TokenExpiredError, match="Token has expired"):
            _validate_time_claims(payload)


# ===================== Test verify_token =====================


class TestVerifyToken:
    """Integration tests for verify_token with time claim validation."""

    def test_verify_valid_token_with_future_exp(self, setup_test_keyring):
        """Valid token with exp in future should return payload."""
        now = datetime.now(timezone.utc)
        claims = {
            "sub": "user123",
            "exp": iso_format(now + timedelta(hours=1)),
            "nbf": iso_format(now - timedelta(minutes=1)),
            "iss": "viberra-control",
        }
        token = create_test_token(claims)

        payload = verify_token(token)

        assert payload is not None
        assert payload["sub"] == "user123"

    def test_verify_expired_token_returns_none(self, setup_test_keyring):
        """Expired token should return None (pyseto validates exp internally)."""
        now = datetime.now(timezone.utc)
        claims = {
            "sub": "user123",
            "exp": iso_format(now - timedelta(hours=1)),
            "iss": "viberra-control",
        }
        token = create_test_token(claims)

        # pyseto.decode raises VerifyError for expired tokens,
        # which is caught and returns None
        result = verify_token(token)
        assert result is None

    def test_verify_not_yet_valid_token_returns_none(self, setup_test_keyring):
        """Token with nbf far in future should return None (pyseto validates nbf internally)."""
        now = datetime.now(timezone.utc)
        claims = {
            "sub": "user123",
            "nbf": iso_format(now + timedelta(hours=1)),
            "exp": iso_format(now + timedelta(hours=2)),
            "iss": "viberra-control",
        }
        token = create_test_token(claims)

        # pyseto.decode raises VerifyError for not-yet-valid tokens,
        # which is caught and returns None
        result = verify_token(token)
        assert result is None

    def test_verify_token_nbf_in_future_returns_none(self, setup_test_keyring):
        """Token with nbf in future returns None (pyseto has no clock skew tolerance)."""
        now = datetime.now(timezone.utc)
        claims = {
            "sub": "user123",
            "nbf": iso_format(now + timedelta(seconds=30)),  # 30s in future
            "exp": iso_format(now + timedelta(hours=1)),
            "iss": "viberra-control",
        }
        token = create_test_token(claims)

        # Note: pyseto does NOT have clock skew tolerance.
        # Even 30s in future will fail.
        # Our custom _validate_time_claims is never reached.
        result = verify_token(token)
        assert result is None

    def test_verify_token_without_time_claims(self, setup_test_keyring):
        """Token without exp/nbf claims should pass (backward compatibility)."""
        claims = {
            "sub": "user123",
            "iss": "viberra-control",
            "scope": "read",
        }
        token = create_test_token(claims)

        payload = verify_token(token)

        assert payload is not None
        assert payload["sub"] == "user123"

    def test_verify_token_malformed_exp_returns_none(self, setup_test_keyring):
        """Token with malformed exp should return None (pyseto validates exp format)."""
        claims = {
            "sub": "user123",
            "exp": "not-a-date",
            "iss": "viberra-control",
        }
        token = create_test_token(claims)

        # pyseto.decode raises VerifyError for malformed exp,
        # which is caught and returns None
        result = verify_token(token)
        assert result is None

    def test_verify_token_malformed_nbf_returns_none(self, setup_test_keyring):
        """Token with malformed nbf should return None (pyseto validates nbf format)."""
        claims = {
            "sub": "user123",
            "nbf": "invalid",
            "iss": "viberra-control",
        }
        token = create_test_token(claims)

        # pyseto.decode raises VerifyError for malformed nbf,
        # which is caught and returns None
        result = verify_token(token)
        assert result is None


# ===================== Test _parse_iso_datetime =====================


class TestParseIsoDatetime:
    """Tests for ISO datetime parsing helper."""

    def test_parse_z_suffix(self):
        """Should parse ISO datetime with Z suffix."""
        result = _parse_iso_datetime("2024-01-15T10:30:00Z")

        assert result is not None
        assert result.year == 2024
        assert result.month == 1
        assert result.day == 15
        assert result.hour == 10
        assert result.minute == 30

    def test_parse_offset_format(self):
        """Should parse ISO datetime with +00:00 offset."""
        result = _parse_iso_datetime("2024-01-15T10:30:00+00:00")

        assert result is not None
        assert result.year == 2024

    def test_parse_invalid_returns_none(self):
        """Invalid datetime strings should return None."""
        assert _parse_iso_datetime("invalid") is None
        assert _parse_iso_datetime("") is None
        assert _parse_iso_datetime("2024-13-45") is None  # Invalid date

    def test_parse_integer_returns_none(self):
        """Integer input should return None."""
        assert _parse_iso_datetime(1234567890) is None

    def test_parse_none_returns_none(self):
        """None input should return None."""
        assert _parse_iso_datetime(None) is None


# ===================== Test Clock Skew Tolerance =====================


class TestClockSkewTolerance:
    """Tests specifically for the clock skew tolerance feature."""

    def test_clock_skew_constant_is_60_seconds(self):
        """Clock skew tolerance should be 60 seconds."""
        assert _CLOCK_SKEW_TOLERANCE == 60

    def test_nbf_at_various_future_offsets(self):
        """Test nbf validation at various future time offsets."""
        now = datetime.now(timezone.utc)

        # Test cases: (seconds_in_future, should_pass)
        test_cases = [
            (0, True),      # Exactly now
            (30, True),     # 30s in future - within skew
            (59, True),     # 59s in future - within skew
            (60, True),     # 60s in future - at boundary
            (61, False),    # 61s in future - beyond skew
            (120, False),   # 2 min in future - beyond skew
        ]

        for seconds, should_pass in test_cases:
            future = now + timedelta(seconds=seconds)
            payload = {"nbf": iso_format(future)}

            if should_pass:
                # Should not raise
                _validate_time_claims(payload)
            else:
                with pytest.raises(TokenNotYetValidError):
                    _validate_time_claims(payload)


# ===================== Test with Mocked Time =====================


class TestWithMockedTime:
    """Tests that mock datetime for deterministic behavior."""

    def test_expired_token_with_mocked_time(self):
        """Test expiration with mocked current time."""
        fixed_now = datetime(2024, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        expired_time = datetime(2024, 6, 15, 11, 0, 0, tzinfo=timezone.utc)  # 1 hour ago

        payload = {"exp": iso_format(expired_time)}

        with patch("crypto_paseto.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_now
            mock_dt.fromisoformat = datetime.fromisoformat

            with pytest.raises(TokenExpiredError):
                _validate_time_claims(payload)

    def test_valid_token_with_mocked_time(self):
        """Test valid token with mocked current time."""
        fixed_now = datetime(2024, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        future_time = datetime(2024, 6, 15, 13, 0, 0, tzinfo=timezone.utc)  # 1 hour later

        payload = {"exp": iso_format(future_time)}

        with patch("crypto_paseto.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_now
            mock_dt.fromisoformat = datetime.fromisoformat

            # Should not raise
            _validate_time_claims(payload)

    def test_nbf_clock_skew_with_mocked_time(self):
        """Test nbf clock skew tolerance with mocked time."""
        fixed_now = datetime(2024, 6, 15, 12, 0, 0, tzinfo=timezone.utc)

        # nbf is 45 seconds in the future - within 60s tolerance
        nbf_time = datetime(2024, 6, 15, 12, 0, 45, tzinfo=timezone.utc)

        payload = {"nbf": iso_format(nbf_time)}

        with patch("crypto_paseto.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_now
            mock_dt.fromisoformat = datetime.fromisoformat

            # Should not raise
            _validate_time_claims(payload)
