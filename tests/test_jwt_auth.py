from datetime import datetime
from datetime import timezone
import asyncio
import importlib
import os
import sys
import unittest
from unittest.mock import MagicMock
from unittest.mock import patch
from uuid import UUID

from fastapi import HTTPException
from jose import jwt

TEST_SECRET = "K9x!mP2vQ7rT4wZ8bN1cF6hJ3kL5nR0s"  # 32-byte dummy test secret
OTHER_SECRET = "Z1y@nQ4wM8eP2rU6tC9vB3xD7fG0jK5s"
TEST_DATABASE_URL = "postgresql://testuser:testpass@db:5432/testdb"
TEST_REDIS_URL = "redis://redis:6379/0"


def _load_auth_utils(
    secret: str = TEST_SECRET,
    algorithm: str = "HS256",
    expire_minutes: str = "15",
):
    env = {
        "JWT_SECRET_KEY": secret,
        "JWT_ALGORITHM": algorithm,
        "ACCESS_TOKEN_EXPIRE_MINUTES": expire_minutes,
    }
    sys.modules.pop("app.auth_utils", None)
    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ):
        return importlib.import_module("app.auth_utils")


def _load_dependencies(auth_utils_module):
    env = {
        "DATABASE_URL": TEST_DATABASE_URL,
        "REDIS_URL": TEST_REDIS_URL,
    }
    sys.modules["app.auth_utils"] = auth_utils_module
    sys.modules.pop("app.api_abuse", None)
    sys.modules.pop("app.crud.api_keys", None)
    sys.modules.pop("app.database", None)
    sys.modules.pop("app.dependencies", None)
    with patch("dotenv.load_dotenv", return_value=False), patch.dict(
        os.environ, env, clear=True
    ):
        return importlib.import_module("app.dependencies")


class TestJWTAuthHardening(unittest.TestCase):
    def setUp(self):
        self.auth = _load_auth_utils(expire_minutes="15")

    def _encode(self, claims: dict, secret: str = TEST_SECRET, algorithm: str = "HS256") -> str:
        return jwt.encode(claims, secret, algorithm=algorithm)

    def _base_claims(self, **overrides) -> dict:
        now_ts = int(datetime.now(timezone.utc).timestamp())
        claims = {
            "sub": "alice",
            "iat": now_ts,
            "nbf": now_ts,
            "exp": now_ts + 900,
            "jti": "11111111-1111-4111-8111-111111111111",
            "type": "access",
        }
        claims.update(overrides)
        return claims

    def test_valid_token_creation_and_verification(self):
        token = self.auth.create_access_token({"sub": "alice"})
        self.assertEqual(self.auth.verify_access_token(token), "alice")

    def test_required_claims_present_and_accurate(self):
        before = int(datetime.now(timezone.utc).timestamp())
        token = self.auth.create_access_token({"sub": "alice"})
        after = int(datetime.now(timezone.utc).timestamp())

        payload = jwt.decode(
            token,
            TEST_SECRET,
            algorithms=["HS256"],
        )
        self.assertEqual(payload["sub"], "alice")
        self.assertEqual(payload["type"], "access")
        self.assertTrue(before <= payload["iat"] <= after)
        self.assertEqual(payload["nbf"], payload["iat"])
        self.assertEqual(payload["exp"], payload["iat"] + 15 * 60)

        parsed_jti = UUID(payload["jti"])
        self.assertEqual(parsed_jti.version, 4)

        second_payload = jwt.decode(
            self.auth.create_access_token({"sub": "alice"}),
            TEST_SECRET,
            algorithms=["HS256"],
        )
        self.assertNotEqual(payload["jti"], second_payload["jti"])

    def test_caller_dict_not_mutated_and_reserved_claims_enforced(self):
        original = {"sub": "alice", "role": "viewer", "type": "refresh", "exp": 1}
        snapshot = original.copy()
        token = self.auth.create_access_token(original)

        self.assertEqual(original, snapshot)
        payload = jwt.decode(token, TEST_SECRET, algorithms=["HS256"])
        self.assertEqual(payload["type"], "access")
        self.assertEqual(payload["role"], "viewer")
        self.assertGreater(payload["exp"], 1)

    def test_create_rejects_invalid_sub(self):
        for bad in ({}, {"sub": ""}, {"sub": "   "}, {"sub": 123}, {"sub": None}):
            with self.subTest(data=bad):
                with self.assertRaises(ValueError):
                    self.auth.create_access_token(bad)

    def test_rejects_expired_token(self):
        now_ts = int(datetime.now(timezone.utc).timestamp())
        token = self._encode(
            self._base_claims(iat=now_ts - 600, nbf=now_ts - 600, exp=now_ts - 60)
        )
        self.assertIsNone(self.auth.verify_access_token(token))

    def test_rejects_missing_required_claims(self):
        for claim in ("exp", "iat", "sub"):
            with self.subTest(missing=claim):
                claims = self._base_claims()
                del claims[claim]
                token = self._encode(claims)
                self.assertIsNone(self.auth.verify_access_token(token))

    def test_rejects_invalid_sub_claim_values(self):
        for bad_sub in ("", "   ", 42, None, ["alice"]):
            with self.subTest(sub=bad_sub):
                token = self._encode(self._base_claims(sub=bad_sub))
                self.assertIsNone(self.auth.verify_access_token(token))

    def test_rejects_missing_or_wrong_type(self):
        claims_no_type = self._base_claims()
        del claims_no_type["type"]
        self.assertIsNone(self.auth.verify_access_token(self._encode(claims_no_type)))

        for bad_type in ("refresh", "ACCESS", "", None, 123):
            with self.subTest(token_type=bad_type):
                token = self._encode(self._base_claims(type=bad_type))
                self.assertIsNone(self.auth.verify_access_token(token))

    def test_rejects_future_nbf_and_iat(self):
        now_ts = int(datetime.now(timezone.utc).timestamp())

        future_nbf = self._encode(self._base_claims(nbf=now_ts + 300))
        self.assertIsNone(self.auth.verify_access_token(future_nbf))

        future_iat = self._encode(self._base_claims(iat=now_ts + 300))
        self.assertIsNone(self.auth.verify_access_token(future_iat))

        bool_iat = self._encode(self._base_claims(iat=True))
        self.assertIsNone(self.auth.verify_access_token(bool_iat))

    def test_rejects_wrong_secret_and_tampered_signature(self):
        wrong_secret_token = self._encode(self._base_claims(), secret=OTHER_SECRET)
        self.assertIsNone(self.auth.verify_access_token(wrong_secret_token))

        valid = self.auth.create_access_token({"sub": "alice"})
        header, body, sig = valid.split(".")
        flipped = ("A" if sig[0] != "A" else "B") + sig[1:]
        tampered = f"{header}.{body}.{flipped}"
        self.assertIsNone(self.auth.verify_access_token(tampered))

    def test_rejects_malformed_tokens(self):
        for bad in ("", "   ", "not-a-jwt", "a.b", "a.b.c", None):
            with self.subTest(token=bad):
                self.assertIsNone(self.auth.verify_access_token(bad))

    def test_rejects_unsupported_algorithm(self):
        hs512_token = self._encode(self._base_claims(), algorithm="HS512")
        self.assertIsNone(self.auth.verify_access_token(hs512_token))

        # Forged alg=none unsigned token
        import base64
        import json

        header = base64.urlsafe_b64encode(
            json.dumps({"alg": "none", "typ": "JWT"}).encode()
        ).rstrip(b"=")
        body = base64.urlsafe_b64encode(
            json.dumps(self._base_claims()).encode()
        ).rstrip(b"=")
        none_token = f"{header.decode()}.{body.decode()}."
        self.assertIsNone(self.auth.verify_access_token(none_token))

    def test_dependencies_standardized_401_and_no_raw_token_in_logs(self):
        deps = _load_dependencies(self.auth)
        db = MagicMock()
        request = MagicMock()
        request.state = MagicMock()

        # Invalid token
        with self.assertLogs("app.auth_utils", level="WARNING") as cm:
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(
                    deps.get_current_user(
                        request=request,
                        token="bad.token.value",
                        db=db,
                    )
                )

        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.detail, "Could not validate credentials")
        self.assertEqual(ctx.exception.headers, {"WWW-Authenticate": "Bearer"})
        self.assertTrue(all("bad.token.value" not in line for line in cm.output))

        # Valid token referencing deleted / non-existent user
        valid_token = self.auth.create_access_token({"sub": "deleted_user"})
        with patch.object(deps, "get_user_by_username", return_value=None):
            with self.assertLogs("app.dependencies", level="WARNING") as cm:
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(
                        deps.get_current_user(
                            request=request,
                            token=valid_token,
                            db=db,
                        )
                    )

        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.detail, "Could not validate credentials")
        self.assertEqual(ctx.exception.headers, {"WWW-Authenticate": "Bearer"})
        self.assertTrue(all(valid_token not in line for line in cm.output))
        self.assertTrue(all("deleted_user" not in line for line in cm.output))


if __name__ == "__main__":
    unittest.main()
