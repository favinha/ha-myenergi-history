"""Synthetic SRP exchanges + genuine RSA/JWT validation, no external requests."""
import base64
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import pytest

from custom_components.myenergi_history import auth
from custom_components.myenergi_history.portal import PortalAuthError, PortalError, PortalRateLimitError

@pytest.fixture(scope='module')
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)

def id_token(key, **changes):
    claims = {'sub':'synthetic-account-a', 'aud':auth.CLIENT_ID, 'iss':auth.ISSUER,
              'exp':int(time.time())+3600,'token_use':'id'}
    claims.update(changes)
    return jwt.encode(claims, key, algorithm='RS256', headers={'kid':'synthetic-key'})

def success(key):
    return {'AuthenticationResult':{'IdToken':id_token(key), 'RefreshToken':'synthetic-refresh',
                                    'ExpiresIn':3600, 'TokenType':'Bearer',
                                    'NewDeviceMetadata':{'DeviceKey':'unconfirmed-device'}}}

def first_challenge():
    return {'ChallengeName':'PASSWORD_VERIFIER','Session':'synthetic-first-session',
            'ChallengeParameters':{'USERNAME':'synthetic-canonical','USER_ID_FOR_SRP':'synthetic-canonical',
                                   'SRP_B':'2','SALT':'1234567890abcdef',
                                   'SECRET_BLOCK':base64.b64encode(b'synthetic-block').decode()}}

def client_fixture(result):
    client = MagicMock()
    client.initiate_auth.return_value = first_challenge()
    client.respond_to_auth_challenge.return_value = result
    return client

def test_real_srp_helpers_and_session_propagation(signing_key):
    client = client_fixture(success(signing_key))
    with patch.object(auth, '_client', return_value=client), patch.object(auth._JWKS, 'get_signing_key_from_jwt', return_value=SimpleNamespace(key=signing_key.public_key())):
        result = auth.sign_in('synthetic-alias@example.test','synthetic-password')
    assert result.subject == 'synthetic-account-a'
    assert result.tokens.device_key is None  # No silent device registration/remembering.
    assert result.tokens.refresh_token == 'synthetic-refresh'
    initial = client.initiate_auth.call_args.kwargs
    assert initial['AuthFlow'] == 'USER_SRP_AUTH'
    assert 'SRP_A' in initial['AuthParameters']
    assert 'PASSWORD' not in initial['AuthParameters']
    answer = client.respond_to_auth_challenge.call_args.kwargs
    assert answer['Session'] == 'synthetic-first-session'
    assert answer['ChallengeResponses']['USERNAME'] == 'synthetic-canonical'
    assert 'PASSWORD_CLAIM_SIGNATURE' in answer['ChallengeResponses']
    assert 'synthetic-password' not in repr(answer)
    assert repr(result) == 'PortalSession()'
    client.close.assert_called_once()

@pytest.mark.parametrize('kind,code_key',[('SMS_MFA','SMS_MFA_CODE'),('SOFTWARE_TOKEN_MFA','SOFTWARE_TOKEN_MFA_CODE')])
def test_mfa_does_not_retain_or_resubmit_password(signing_key, kind, code_key):
    client = client_fixture({'ChallengeName':kind,'Session':'synthetic-mfa-session'})
    objects=[]
    real_srp=auth.AWSSRP
    def srp(*args,**kwargs):
        value=real_srp(*args,**kwargs); objects.append(value); return value
    with patch.object(auth,'_client',return_value=client), patch.object(auth,'AWSSRP',side_effect=srp):
        challenge=auth.sign_in('synthetic-alias@example.test','synthetic-password')
    assert isinstance(challenge,auth.LoginChallenge)
    assert objects[0].password is None
    assert repr(challenge)=='LoginChallenge()'
    client.respond_to_auth_challenge.return_value=success(signing_key)
    with patch.object(auth,'_client',return_value=client), patch.object(auth._JWKS,'get_signing_key_from_jwt',return_value=SimpleNamespace(key=signing_key.public_key())):
        result=auth.answer_challenge(challenge,'012345')
    assert result.subject=='synthetic-account-a'
    assert client.respond_to_auth_challenge.call_args.kwargs['ChallengeResponses']=={
        'USERNAME':'synthetic-canonical',code_key:'012345'}
    assert client.respond_to_auth_challenge.call_args.kwargs['Session']=='synthetic-mfa-session'

@pytest.mark.parametrize('changes',[{'aud':'wrong-client'},{'iss':'https://wrong.example.test'},
                                    {'exp':1},{'token_use':'access'},{'sub':''}])
def test_jwt_account_and_purpose_are_verified(signing_key,changes):
    with patch.object(auth._JWKS,'get_signing_key_from_jwt',return_value=SimpleNamespace(key=signing_key.public_key())):
        with pytest.raises(PortalAuthError):
            auth._verified_claims(id_token(signing_key,**changes))

def test_jwt_signature_is_not_skipped(signing_key):
    other=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    with patch.object(auth._JWKS,'get_signing_key_from_jwt',return_value=SimpleNamespace(key=other.public_key())):
        with pytest.raises(PortalAuthError):
            auth._verified_claims(id_token(signing_key))

@pytest.mark.parametrize('kind',['NEW_PASSWORD_REQUIRED','MFA_SETUP','CUSTOM_CHALLENGE','DEVICE_SRP_AUTH'])
def test_unsupported_security_challenges_fail_closed(kind):
    client=client_fixture({'ChallengeName':kind,'Session':'synthetic-session'})
    with patch.object(auth,'_client',return_value=client):
        with pytest.raises(auth.UnsupportedSignIn):
            auth.sign_in('synthetic@example.test','synthetic-password')

@pytest.mark.parametrize('code,expected',[('NotAuthorizedException',PortalAuthError),
    ('UserNotFoundException',PortalAuthError),('CodeMismatchException',auth.InvalidCode),
    ('TooManyRequestsException',PortalRateLimitError),('PasswordResetRequiredException',auth.UnsupportedSignIn)])
def test_remote_errors_are_redacted(code,expected):
    client=client_fixture(None)
    client.initiate_auth.side_effect=ClientError({'Error':{'Code':code,'Message':'synthetic-private-error'}},'InitiateAuth')
    with patch.object(auth,'_client',return_value=client), pytest.raises(expected) as raised:
        auth.sign_in('synthetic@example.test','synthetic-password')
    assert 'synthetic-private-error' not in str(raised.value)
    client.close.assert_called_once()

def test_expired_or_invalid_code_never_contacts_service():
    with patch.object(auth,'_client') as client:
        with pytest.raises(PortalAuthError):
            auth.answer_challenge(auth.LoginChallenge('SMS_MFA','synthetic-user','synthetic-session',1),'012345')
        with pytest.raises(auth.InvalidCode):
            auth.answer_challenge(auth.LoginChallenge('SMS_MFA','synthetic-user','synthetic-session',time.time()+180),'123')
        client.assert_not_called()

def test_unexpected_failure_is_redacted_and_password_reference_dropped():
    client=client_fixture(None)
    client.respond_to_auth_challenge.side_effect=ValueError('synthetic-password')
    objects=[]; real_srp=auth.AWSSRP
    def srp(*args,**kwargs):
        value=real_srp(*args,**kwargs);objects.append(value);return value
    with patch.object(auth,'_client',return_value=client),patch.object(auth,'AWSSRP',side_effect=srp):
        with pytest.raises(PortalError) as raised:
            auth.sign_in('synthetic@example.test','synthetic-password')
    assert 'synthetic-password' not in str(raised.value)
    assert objects[0].password is None
