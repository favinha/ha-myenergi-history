"""Private Cognito SRP sign-in. No password, code or SRP object is persisted."""
import math
import re
import time
from dataclasses import dataclass, field

import boto3
import jwt
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pycognito.aws_srp import AWSSRP

from .portal import COGNITO_ORIGIN, CognitoTokens, PortalAuthError, PortalError, PortalRateLimitError

# Service-wide public application configuration, observed in the portal bundle.
# These identify myenergi's application, not a user's AWS/myenergi account.
POOL_ID = "eu-west-2_E57cCJB20"
CLIENT_ID = "2fup0dhufn5vurmprjkj599041"
ISSUER = COGNITO_ORIGIN.rstrip("/") + "/" + POOL_ID
_JWKS = jwt.PyJWKClient(ISSUER + "/.well-known/jwks.json", timeout=10)


class UnsupportedSignIn(PortalError):
    """Security setup or an unsupported sign-in method is required."""


class InvalidCode(PortalAuthError):
    """Retry the code within the same transient challenge."""


@dataclass(frozen=True)
class PortalSession:
    subject: str = field(repr=False)
    tokens: CognitoTokens = field(repr=False)


@dataclass(frozen=True)
class LoginChallenge:
    kind: str = field(repr=False)
    username: str = field(repr=False)
    session: str = field(repr=False)
    expires_at: float = field(repr=False)


def _client():
    # Public, unsigned authentication: do not discover IAM credentials or obey
    # an environment-provided alternate endpoint. No automatic request retries.
    return boto3.client("cognito-idp", region_name="eu-west-2", endpoint_url=COGNITO_ORIGIN,
                        aws_access_key_id="unused", aws_secret_access_key="unused",
                        config=Config(signature_version=UNSIGNED, connect_timeout=10,
                                      read_timeout=20, retries={"total_max_attempts": 1}))


def _verified_claims(token):
    try:
        key = _JWKS.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=CLIENT_ID, issuer=ISSUER,
                            options={"require": ["sub", "exp", "iss", "aud", "token_use"]})
        if claims["token_use"] != "id" or not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError
        return claims
    except Exception:
        raise PortalAuthError("Unable to verify the private portal session") from None


def _result(response, username, started):
    if not isinstance(response, dict):
        raise PortalError("Invalid sign-in response")
    kind = response.get("ChallengeName")
    if kind:
        if kind not in ("SMS_MFA", "SOFTWARE_TOKEN_MFA"):
            raise UnsupportedSignIn("Complete account security setup in the official portal")
        session = response.get("Session")
        if not isinstance(session, str) or not session:
            raise PortalError("Invalid sign-in challenge")
        return LoginChallenge(kind, username, session, time.time() + 180)
    auth = response.get("AuthenticationResult")
    if not isinstance(auth, dict):
        raise PortalError("Incomplete sign-in response")
    ttl = auth.get("ExpiresIn")
    if type(ttl) not in (int, float) or not math.isfinite(ttl) or ttl <= 0:
        raise PortalError("Invalid sign-in lifetime")
    try:
        tokens = CognitoTokens(auth.get("IdToken"), auth.get("RefreshToken"), started + ttl)
        claims = _verified_claims(tokens.id_token)
        tokens = CognitoTokens(tokens.id_token, tokens.refresh_token, min(tokens.expires_at, claims["exp"]))
        if tokens.expires_at <= time.time():
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise PortalAuthError("Invalid private portal session") from None
    # NewDeviceMetadata describes an unconfirmed device. Do not register it or
    # send its key as a remembered device on future requests.
    return PortalSession(claims["sub"], tokens)


def _translate(error):
    code = error.response.get("Error", {}).get("Code")
    if code == "CodeMismatchException":
        raise InvalidCode("Invalid verification code") from None
    if code == "TooManyRequestsException":
        raise PortalRateLimitError("Sign-in rate limit reached; try again later") from None
    if code in {"NotAuthorizedException", "UserNotFoundException", "ExpiredCodeException"}:
        raise PortalAuthError("Private sign-in required") from None
    if code in {"PasswordResetRequiredException", "UserNotConfirmedException"}:
        raise UnsupportedSignIn("Complete account security setup in the official portal") from None
    raise PortalError("Portal sign-in failed") from None


def sign_in(username, password):
    """Run entirely in HA's executor; discard password/SRP before returning MFA."""
    if not isinstance(username, str) or not username.strip() or not isinstance(password, str) or not password:
        raise PortalAuthError("Enter your portal sign-in details")
    client = srp = None
    started = time.time()
    try:
        client = _client()
        srp = AWSSRP(username=username.strip(), password=password, pool_id=POOL_ID,
                     client_id=CLIENT_ID, client=client)
        params = srp.get_auth_params()
        response = client.initiate_auth(AuthFlow="USER_SRP_AUTH", AuthParameters=params, ClientId=CLIENT_ID)
        if response.get("ChallengeName") != "PASSWORD_VERIFIER":
            raise UnsupportedSignIn("Unsupported portal sign-in challenge")
        answers = srp.process_challenge(response["ChallengeParameters"], params)
        username = answers["USERNAME"]  # Cognito's canonical username, not an alias.
        response = client.respond_to_auth_challenge(
            ClientId=CLIENT_ID, ChallengeName="PASSWORD_VERIFIER", ChallengeResponses=answers,
            **({"Session": response["Session"]} if response.get("Session") else {}))
        return _result(response, username, started)
    except ClientError as error:
        _translate(error)
    except (BotoCoreError, OSError):
        raise PortalError("Portal sign-in connection failed") from None
    except PortalError:
        raise
    except Exception:
        raise PortalError("Portal sign-in failed") from None
    finally:
        if srp is not None:
            srp.password = None
        password = None  # Drop references; Python cannot guarantee memory erasure.
        if client is not None:
            client.close()


def answer_challenge(challenge, code):
    """Continue SMS/TOTP with transient session + code; no retained password."""
    if (not isinstance(challenge, LoginChallenge) or challenge.expires_at <= time.time()
            or challenge.kind not in ("SMS_MFA", "SOFTWARE_TOKEN_MFA")):
        raise PortalAuthError("Sign-in challenge expired")
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        raise InvalidCode("Enter the six-digit verification code")
    client = None
    started = time.time()
    try:
        client = _client()
        key = "SMS_MFA_CODE" if challenge.kind == "SMS_MFA" else "SOFTWARE_TOKEN_MFA_CODE"
        response = client.respond_to_auth_challenge(
            ClientId=CLIENT_ID, ChallengeName=challenge.kind, Session=challenge.session,
            ChallengeResponses={"USERNAME": challenge.username, key: code})
        return _result(response, challenge.username, started)
    except ClientError as error:
        _translate(error)
    except (BotoCoreError, OSError):
        raise PortalError("Portal sign-in connection failed") from None
    except PortalError:
        raise
    except Exception:
        raise PortalError("Portal sign-in failed") from None
    finally:
        if client is not None:
            client.close()
