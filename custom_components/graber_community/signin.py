"""One-shot authentication. No cookies, redirects, HTTP debug output or token storage."""
import hashlib
import http.client
import json
from pathlib import Path
from urllib.parse import quote, urlencode
import uuid

class ProfileUnavailable(Exception):
    pass

def app_profile(hass):
    path = Path(hass.config.path(".storage", "graber_community.app_profile.json"))
    try:
        if path.is_symlink() or path.stat().st_size > 8192:
            raise ValueError
        profile = json.loads(path.read_text(encoding="utf8"))
        if set(profile) != {"app_key", "seed", "application_id"} or not all(
                isinstance(v, str) and v.strip() and v.isprintable() for v in profile.values()):
            raise ValueError
        return profile
    except (OSError, ValueError, TypeError, AttributeError):
        raise ProfileUnavailable from None

def _get(host, path, headers):
    conn = http.client.HTTPSConnection(host, timeout=15)
    conn.set_debuglevel(0)
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError
        body = response.read(262145)
        if len(body)>262144:
            raise ValueError
        return json.loads(body)
    finally:
        conn.close()

def authenticate(hass, username, password):
    """Use the vendor's existing OEM exchange. Never propagate URL-bearing errors."""
    try:
        profile = app_profile(hass)
        username = username.strip()
        if not username or not password or not username.isprintable():
            raise ValueError
        def digest(login):
            return hashlib.sha1((login + password + profile["seed"]).encode()).hexdigest()
        query = urlencode({"SHA1Password":digest(username.lower()),"SHA1PasswordCS":digest(username),
                           "PK_Oem":"73","AppKey":profile["app_key"],"TokenVersion":"2"})
        auth = _get("swf-us-oem-autha1.mios.com",
                    "/autha/auth/username/"+quote(username,safe="")+"?"+query, {})
        headers = {"MMSAuth":auth["Identity"],"MMSAuthSig":auth["IdentitySignature"],
                   "X-App":profile["application_id"]}
        if not all(isinstance(s,str) and s and s.isprintable() for s in headers.values()):
            raise ValueError
        result = _get("cloud.ezlo.com","/mca-router/token/exchange/legacy-to-cloud/",headers)
        token = result.get("token") or result.get("data",{}).get("token")
        if not isinstance(token,str) or not token.strip() or not token.isprintable():
            raise ValueError
        return token, profile["application_id"]
    except ProfileUnavailable:
        raise
    except Exception:
        return None

def preview(doc, records, now):
    from .account import import_cloud
    # Match only this response, never old cloud membership or a display name.
    if not isinstance(records,list) or not records:
        raise ValueError
    inventory, _ = import_cloud(doc, records, now)
    current = {"cloud:"+str(uuid.UUID(str(r["uuid"]))) for r in records
               if isinstance(r,dict) and isinstance(r.get("meta"),dict)
               and r["meta"].get("peripheralName")}
    matched = {sid for sid,s in inventory["shades"].items() if current.intersection(s["sources"])}
    enrolled = {sid for sid,s in doc["shades"].items() if s["enrolled"]}
    if not matched or (enrolled and not matched.intersection(enrolled)):
        raise ValueError
    return inventory, dict(found=len(matched),matched=len(matched & enrolled),
                           missing=sorted(enrolled-matched),extra=len(matched-enrolled))
