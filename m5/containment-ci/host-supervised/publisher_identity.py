"""Read the publisher identity on its protected host. Outputs public metadata only."""
import base64
import http.client
import json
import os
from pathlib import Path
import subprocess
import time

SLUG = "infinri-writ-containment"
REPO = "infinri/Writ"
PERMISSIONS = {"metadata": "read", "statuses": "write"}


class GitHubError(RuntimeError):
    def __init__(self, status, method, path):
        super().__init__(f"GitHub returned HTTP {status} for {method} {path}")
        self.status = status


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def api(method, path, token, body=None):
    conn = http.client.HTTPSConnection("api.github.com", timeout=15)
    headers = {"User-Agent": "writ-m5a12", "Accept": "application/vnd.github+json",
               "Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    try:
        conn.request(method, path, body, headers)
        response = conn.getresponse()
        if response.status not in (200,201,204):
            raise GitHubError(response.status, method, path)
        data = response.read(65537)
        if len(data)>65536:
            raise ValueError("oversized GitHub response")
        return json.loads(data) if data else None
    finally:
        conn.close()


def attest(app, install, repos):
    if (app["slug"] != SLUG or app["owner"]["login"] != "infinri" or
        app["html_url"] != "https://github.com/apps/"+SLUG or app["permissions"] != PERMISSIONS or app["events"]):
        raise ValueError("wrong App or excessive App permissions")
    if (install["app_id"] != app["id"] or install["account"]["login"] != "infinri" or
        install["repository_selection"] != "selected" or install["permissions"] != PERMISSIONS or
        install["suspended_at"] is not None or repos["total_count"] != 1 or
        [repo["full_name"] for repo in repos["repositories"]] != [REPO]):
        raise ValueError("wrong installation scope")
    return {"app_url":app["html_url"],"app_id":app["id"],"installation_id":install["id"],
            "repository":REPO,"permissions":PERMISSIONS}


def app_jwt(directory):
    # The operator installs the public client ID and private PEM as service credentials.
    issuer = (directory/"publisher-client-id").read_text().strip()
    now = int(time.time())
    parts = [b64(b'{"alg":"RS256","typ":"JWT"}'), b64(json.dumps(
        {"iss":issuer,"iat":now-60,"exp":now+300}).encode())]
    message = b".".join(parts)
    signed = subprocess.run(["/usr/bin/openssl","dgst","-sha256","-sign",directory/"publisher.pem"],
                            input=message,capture_output=True,check=True,timeout=10)
    return (message+b"."+b64(signed.stdout)).decode()


def identity(jwt, request=api):
    app = request("GET","/app",jwt)
    installation = request("GET","/repos/"+REPO+"/installation",jwt)
    # Deliberately enumerate the full installation, without a repository filter.
    short = request("POST",f"/app/installations/{installation['id']}/access_tokens",jwt,b'{"permissions":{"metadata":"read"}}')["token"]
    try:
        result = attest(app, installation, request("GET","/installation/repositories?per_page=2",short))
    finally:
        request("DELETE","/installation/token",short)
    return result


def main():
    print(json.dumps(identity(app_jwt(Path(os.environ["CREDENTIALS_DIRECTORY"]))), indent=2))


if __name__ == "__main__":
    main()
