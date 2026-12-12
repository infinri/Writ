"""Exercise the provider-neutral verifier with an isolated authorization-code token endpoint."""

import hashlib
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
import json

from authlib.jose import JsonWebToken, JoseError
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption
from enterprise_oidc import ApprovalBinding, PendingLogin, Profile
import base64


class ProviderTest(unittest.TestCase):
    def test_begin_commits_only_a_browser_bound_challenge(self):
        binding = ApprovalBinding("tenant", "project", "source", "staged", 1,
                                  "op", "enrollment", "request", "display", "approved")
        db = MagicMock()
        with self.assertRaisesRegex(ValueError, "binding missing"):
            binding.begin(db, MagicMock(), "")
        db.execute.assert_not_called()

        db.execute.return_value.fetchone.return_value = ("nonce",)
        with patch.object(PendingLogin, "begin", side_effect=ValueError("issuance failed")):
            with self.assertRaisesRegex(ValueError, "issuance failed"):
                binding.begin(db, MagicMock(), "session")
        self.assertIs(db.transaction.return_value.__exit__.call_args.args[0], ValueError)

    def test_callback_commits_only_the_bound_database_review(self):
        binding = ApprovalBinding("tenant", "project", "source", "staged", 1,
                                  "operation", "enrollment", "request", "display", "approved")
        login = MagicMock(nonce="nonce")
        login.finish.return_value = dict(issuer="issuer", audience="client", subject="human",
            credential="key", acr="step-up", amr=["mfa"], authenticated=10, expires=20,
            token_digest="digest")
        expected = ("approved", "request", "display", "issuer", "human", "key", "nonce")
        for row in (expected, None, ("denied", *expected[1:])):
            with self.subTest(row=row):
                db = MagicMock()
                db.execute.return_value.fetchone.side_effect = [(True,), row]
                args = (db, login, "session", "callback", "state", "code")
                if row == expected:
                    self.assertEqual(binding.finish(*args), "digest")
                    db.transaction.return_value.__exit__.assert_called_once_with(None, None, None)
                else:
                    with self.assertRaisesRegex(ValueError, "review binding refused"):
                        binding.finish(*args)
                    self.assertIs(db.transaction.return_value.__exit__.call_args.args[0], ValueError)

    def test_code_exchange_and_refusals(self):
        key = rsa.generate_private_key(public_exponent=65537,key_size=2048)
        private = key.private_bytes(Encoding.PEM,PrivateFormat.PKCS8,NoEncryption())
        public = key.public_key().public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo)
        jwt = JsonWebToken(["RS256"])
        def signed(claims):
            return jwt.encode({"alg":"RS256","kid":"enrolled"},claims,private).decode("ascii")

        with tempfile.TemporaryDirectory() as scratch:
            cert,keyfile = (str(Path(scratch)/name) for name in ("cert.pem","tls.pem"))
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                "-subj","/CN=localhost","-addext","subjectAltName=DNS:localhost","-keyout",keyfile,"-out",cert],
                check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            used = []
            class Handler(BaseHTTPRequestHandler):
                def log_message(self,*args): pass

                def do_POST(self):
                    params = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode("ascii"),strict_parsing=True)
                    pkce = base64.urlsafe_b64encode(hashlib.sha256(params["code_verifier"][0].encode()).digest()).decode().rstrip("=")
                    if (used or self.path!="/token" or params["code"]!=[code] or params["grant_type"]!=["authorization_code"]
                            or params["redirect_uri"]!=[profile.redirect_uri] or params["client_id"]!=[profile.client_id]
                            or pkce!=query["code_challenge"][0]):
                        self.send_error(400)
                        return
                    used.append(True)
                    self.send_response(200)
                    self.send_header("Content-Type","application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"id_token":signed(claims)}).encode())

            with HTTPServer(("127.0.0.1",0),Handler) as endpoint:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(cert,keyfile)
                endpoint.socket = context.wrap_socket(endpoint.socket,server_side=True)
                issuer = "https://localhost:"+str(endpoint.server_port)
                profile = Profile(issuer,issuer+"/authorize",issuer+"/token","app","https://management.invalid/callback",
                    "step-up",("mfa",),60,"credential_id","enrolled",public)
                login,url = PendingLogin.begin(profile,"independent-browser-session","one-use-nonce")
                query = parse_qs(urlsplit(url).query)
                self.assertEqual(query["code_challenge_method"],["S256"])
                self.assertEqual(query["max_age"],["0"])
                code = secrets.token_urlsafe(24)
                now = int(time.time())
                claims = dict(iss=issuer,aud="app",sub="alice",acr="step-up",amr=["mfa"],auth_time=now,iat=now,
                              exp=now+60,nonce=login.nonce,credential_id="key-1")
                ca = ssl.create_default_context(cafile=cert)
                ca.minimum_version = ssl.TLSVersion.TLSv1_2
                thread = threading.Thread(target=endpoint.serve_forever)
                thread.start()
                try:
                    for browser,state in (("other-browser",login.state),(login.browser_session,"wrong-state")):
                        with self.assertRaises(ValueError):
                            login.finish(browser,profile.redirect_uri,state,code,tls_context=ca)
                    weak = ssl.create_default_context(cafile=cert)
                    weak.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
                    with self.assertRaisesRegex(ValueError, "requires authenticated TLS"):
                        login.finish(login.browser_session,profile.redirect_uri,login.state,code,tls_context=weak)
                    with patch.dict(os.environ, {"SSL_CERT_FILE": cert}):
                        result = login.finish(login.browser_session,profile.redirect_uri,login.state,code)
                    self.assertEqual((result["subject"],result["credential"]),("alice","key-1"))
                    with self.assertRaises(HTTPError) as replay:
                        login.finish(login.browser_session,profile.redirect_uri,login.state,code,tls_context=ca)
                    self.assertEqual(replay.exception.code, 400)
                    self.assertEqual(len(used),1)
                finally:
                    endpoint.shutdown()
                    thread.join()
                for changes in ({"iss":"https://other.invalid"},{"aud":["app","other"]},{"azp":"other"},
                        {"nonce":"wrong"},{"acr":"password"},{"amr":[]},{"auth_time":login.issued-1},{"exp":now},
                        {"iat":now+3},{"credential_id":""}):
                    with self.subTest(changes=changes), self.assertRaises((ValueError,JoseError)):
                        login.verify({"id_token":signed({**claims,**changes})},now)
                token = signed(claims)
                parts = token.split(".")
                parts[2] = ("A" if parts[2][0]!="A" else "B")+parts[2][1:]
                with self.assertRaises(JoseError):
                    login.verify({"id_token":".".join(parts)},now)


if __name__ == "__main__":
    unittest.main()
