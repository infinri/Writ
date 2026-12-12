"""OIDC code/PKCE verifier for a separately provisioned enterprise approval channel."""

import base64
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re
import secrets
import ssl
import time
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPSHandler, HTTPRedirectHandler, Request

from authlib.jose import JsonWebToken
from authlib.oidc.core import CodeIDToken
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

try:
    from joserfc.errors import JoseError as ClaimValidationError
except ModuleNotFoundError as error:
    if error.name != "joserfc":
        raise
    from authlib.jose import JoseError as ClaimValidationError


def https_endpoint(value):
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment or not value.isascii()
            or any(c.isspace() or c == "\\" for c in value)):
        raise ValueError("invalid enterprise endpoint")
    return value


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate enterprise response field")
    return result


def decode_segment(value):
    raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    return json.loads(raw.decode("utf8"), object_pairs_hook=unique_object)


@dataclass(frozen=True)
class Profile:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    client_id: str
    redirect_uri: str
    acr: str
    amr: tuple[str, ...]
    max_age_seconds: int
    credential_claim: str
    kid: str
    signing_key: bytes = field(repr=False)

    def __post_init__(self):
        for uri in (self.issuer, self.authorization_endpoint, self.token_endpoint, self.redirect_uri):
            https_endpoint(uri)
        if (not self.client_id or not self.acr or not self.kid or self.max_age_seconds <= 0
                or not self.amr or any(not isinstance(m,str) or not m for m in self.amr)
                or not self.credential_claim or self.credential_claim in CodeIDToken.REGISTERED_CLAIMS):
            raise ValueError("incomplete enterprise identity profile")
        key = load_pem_public_key(self.signing_key)
        if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
            raise ValueError("invalid enterprise signing key")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class PendingLogin:
    """Server-held state. Keep it private and bound to the original browser session."""
    profile: Profile
    browser_session: str = field(repr=False)
    nonce: str
    state: str = field(repr=False)
    verifier: str = field(repr=False)
    issued: int

    @classmethod
    def begin(cls, profile, browser_session, nonce):
        if not browser_session or not nonce:
            raise ValueError("enterprise challenge binding missing")
        login = cls(profile, browser_session, nonce, secrets.token_urlsafe(32), secrets.token_urlsafe(48), int(time.time()))
        pkce = base64.urlsafe_b64encode(hashlib.sha256(login.verifier.encode("ascii")).digest()).decode().rstrip("=")
        params = {"response_type":"code", "scope":"openid", "client_id":profile.client_id,
                  "redirect_uri":profile.redirect_uri, "nonce":nonce, "state":login.state,
                  "max_age":"0", "acr_values":profile.acr, "code_challenge_method":"S256", "code_challenge":pkce}
        return login, profile.authorization_endpoint + "?" + urlencode(params)

    def finish(self, browser_session, callback_uri, state, code, *, tls_context=None):
        profile = self.profile
        now = int(time.time())
        if (not hmac.compare_digest(self.browser_session, browser_session)
                or callback_uri != profile.redirect_uri or not hmac.compare_digest(self.state, state)
                or not code or len(code) > 8192 or not self.issued <= now < self.issued + profile.max_age_seconds):
            raise ValueError("enterprise callback refused")
        request = Request(profile.token_endpoint, method="POST", headers={"Accept":"application/json"},
            data=urlencode({"grant_type":"authorization_code","client_id":profile.client_id,
                "redirect_uri":profile.redirect_uri,"code":code,"code_verifier":self.verifier}).encode("ascii"))
        if tls_context is None:
            tls_context = ssl.create_default_context()
            if tls_context.minimum_version < ssl.TLSVersion.TLSv1_2:
                tls_context.minimum_version = ssl.TLSVersion.TLSv1_2
        if (tls_context.verify_mode != ssl.CERT_REQUIRED or not tls_context.check_hostname
                or tls_context.minimum_version < ssl.TLSVersion.TLSv1_2):
            raise ValueError("enterprise token transport requires authenticated TLS")
        opener = build_opener(NoRedirect(), HTTPSHandler(context=tls_context))
        with opener.open(request, timeout=10) as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                raise ValueError("invalid enterprise token response")
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("enterprise token response too large")
        return self.verify(json.loads(raw.decode("utf8"), object_pairs_hook=unique_object), int(time.time()))

    def verify(self, response, now):
        profile = self.profile
        token = response["id_token"]
        if (not isinstance(token, str) or len(token)>32768 or
                not re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+",token)):
            raise ValueError("invalid enterprise ID token")
        header, payload, _ = token.split(".")
        protected = decode_segment(header)
        if (not isinstance(protected,dict) or set(protected)-{"typ","alg","kid"}
                or protected.get("alg")!="RS256" or protected.get("kid")!=profile.kid
                or protected.get("typ","JWT")!="JWT"):
            raise ValueError("unrecognized enterprise signing profile")
        decode_segment(payload)  # Refuse ambiguous claims before library decoding.
        claims = JsonWebToken(["RS256"]).decode(token,profile.signing_key,claims_cls=CodeIDToken,
            claims_options={"iss":{"essential":True,"value":profile.issuer},
                            "aud":{"essential":True,"value":profile.client_id}},
            claims_params={"client_id":profile.client_id,"nonce":self.nonce,"access_token":response.get("access_token")})
        try:
            claims.validate(now=now,leeway=0)
        except ClaimValidationError as error:
            raise ValueError("enterprise ID token claims refused") from error
        methods = claims.get("amr")
        if (claims["aud"] not in (profile.client_id,[profile.client_id]) or claims.get("acr")!=profile.acr
                or not isinstance(methods,list) or not all(isinstance(x,str) and x for x in methods)
                or not set(profile.amr).issubset(methods) or not isinstance(claims["sub"],str) or not claims["sub"]
                or not isinstance(claims.get(profile.credential_claim),str) or not claims[profile.credential_claim]
                or any(type(claims.get(k)) is not int for k in ("iat","auth_time","exp"))
                or not self.issued <= claims["auth_time"] <= claims["iat"] <= now < claims["exp"]
                or now>=self.issued+profile.max_age_seconds):
            raise ValueError("enterprise authentication requirements differ")
        return dict(issuer=claims["iss"],audience=profile.client_id,subject=claims["sub"],
                    credential=claims[profile.credential_claim],acr=profile.acr,amr=methods,
                    authenticated=claims["auth_time"],expires=claims["exp"],
                    token_digest="sha256:"+hashlib.sha256(token.encode("ascii")).hexdigest())


@dataclass(frozen=True)
class ApprovalBinding:
    tenant: str
    project: str
    source: str
    staged: str
    epoch: int
    operation: str
    enrollment: str
    request_id: str
    display_digest: str
    verdict: str

    def scope(self):
        return (self.tenant,self.project,self.source,self.staged,self.epoch)

    def begin(self, verifier_connection, profile, browser_session):
        """The caller supplies its separately authenticated verifier connection."""
        if not browser_session:
            raise ValueError("enterprise challenge binding missing")
        with verifier_connection.transaction():
            nonce = verifier_connection.execute(
                "SELECT writ_ledger.begin_enterprise_review(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (*self.scope(),self.operation,self.enrollment,self.request_id,self.display_digest,self.verdict)
            ).fetchone()[0]
            if nonce is None:
                raise ValueError("enterprise approval unavailable")
            return PendingLogin.begin(profile,browser_session,str(nonce))

    def finish(self, verifier_connection, login, browser_session, callback_uri, state, code, *, tls_context=None):
        claims = login.finish(browser_session,callback_uri,state,code,tls_context=tls_context)
        with verifier_connection.transaction():
            accepted = verifier_connection.execute(
                "SELECT writ_ledger.verify_enterprise_challenge(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (*self.scope(),self.operation,login.nonce,claims["issuer"],claims["audience"],claims["subject"],
                 claims["credential"],claims["acr"],claims["amr"],claims["authenticated"],claims["expires"],
                 claims["token_digest"])).fetchone()[0]
            if accepted is not True:
                raise ValueError("enterprise approval evidence refused")
            review = verifier_connection.execute(
                "SELECT verdict, request_id, display_digest, issuer, subject_id, credential, nonce::text "
                "FROM writ_ledger.read_enterprise_review(%s,%s,%s,%s,%s,%s,%s)",
                (*self.scope(), self.operation, claims["token_digest"])
            ).fetchone()
            expected = (self.verdict, self.request_id, self.display_digest, claims["issuer"],
                        claims["subject"], claims["credential"], login.nonce)
            if review != expected:
                raise ValueError("enterprise review binding refused")
        return claims["token_digest"]
