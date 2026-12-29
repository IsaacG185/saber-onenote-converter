"""Sign in to Microsoft and create OneNote pages through Microsoft Graph."""

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

from . import onenote

API = "https://graph.microsoft.com/v1.0/me/onenote"
SCOPES = ["Notes.ReadWrite"]
CONFIG_DIR = Path.home() / ".saber2onenote"


class GraphError(Exception):
    pass


class SignInExpired(GraphError):
    pass


def write_private(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(temporary, path)


# --- signing in ---------------------------------------------------------------


class _Login:
    def __init__(self, client_id, tenant="common"):
        import msal

        self.cache_file = CONFIG_DIR / "login.json"
        self.cache = msal.SerializableTokenCache()
        try:
            self.cache.deserialize(self.cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass  # nothing saved yet, or unreadable: just sign in again
        try:
            self.app = msal.PublicClientApplication(
                client_id,
                authority=f"https://login.microsoftonline.com/{tenant}",
                token_cache=self.cache,
            )
        except (ValueError, requests.RequestException) as e:
            raise GraphError(f"could not reach Microsoft's sign-in service: {e}") from e

    @property
    def account(self):
        """The signed-in user's address, or None."""
        accounts = self.app.get_accounts()
        return accounts[0].get("username") or "Microsoft account" if accounts else None

    def silent(self):
        """A token without asking the user anything, or None."""
        accounts = self.app.get_accounts()
        result = self.app.acquire_token_silent(SCOPES, account=accounts[0]) if accounts else None
        if not result or "access_token" not in result:
            return None
        self._save()
        return result["access_token"]

    def _finish(self, result):
        if not result:
            raise GraphError("sign-in took too long; please try again")
        if "access_token" not in result:
            reason = result.get("error_description") or result.get("error") or result
            raise GraphError(f"sign-in failed: {reason}")
        self._save()
        return result["access_token"]

    def _save(self):
        if self.cache.has_state_changed:
            write_private(self.cache_file, self.cache.serialize())
            self.cache.has_state_changed = False


class DeviceLogin(_Login):
    """Sign in by typing a short code into a web page; for the command line."""

    def __init__(self, client_id, tenant="common", show=print):
        super().__init__(client_id, tenant)
        self.show = show

    def __call__(self):
        token = self.silent()
        if token:
            return token
        flow = self.app.initiate_device_flow(scopes=SCOPES)
        if "user_code" not in flow:
            raise GraphError(f"sign-in could not start: {flow.get('error_description', flow)}")
        self.show(flow["message"])
        return self._finish(self.app.acquire_token_by_device_flow(flow))


class BrowserLogin(_Login):
    """Sign in through the user's normal web browser; for the app."""

    def sign_in(self):
        return self._finish(self.app.acquire_token_interactive(
            SCOPES, prompt="select_account", timeout=300,
            success_template="<h2>You're signed in.</h2><p>You can close this tab and go back "
                             "to the app.</p>",
        ))

    def __call__(self):
        token = self.silent()
        if not token:
            raise SignInExpired("your sign-in has expired")
        return token


def sign_out():
    (CONFIG_DIR / "login.json").unlink(missing_ok=True)


# --- client -------------------------------------------------------------------


def clean_name(name):
    """OneNote forbids some characters and names longer than 50."""
    cleaned = re.sub(r"[?*\\/:<>|&#'\"%~\x00-\x1f]", "-", name).strip()
    return cleaned[:50].strip() or "Untitled"


class OneNote:
    limits = {}  # pages.Options already has Graph's limits

    def __init__(self, get_token, session=None, sleep=time.sleep, show=print):
        self.get_token = get_token
        self.session = session or requests.Session()
        self.sleep = sleep
        self.show = show

    def _request(self, method, url, **kwargs):
        for attempt in range(6):
            headers = {"Authorization": f"Bearer {self.get_token()}"}
            try:
                r = self.session.request(method, url, headers=headers, timeout=120, **kwargs)
            except requests.RequestException as e:
                raise GraphError(f"could not reach Microsoft Graph: {e}") from e
            # Only retry when Graph says it did nothing. After a timeout the page
            # may exist already, and trying again would make a duplicate.
            if r.status_code not in (429, 503) or attempt == 5:
                break
            try:
                wait = float(r.headers.get("Retry-After", ""))
            except ValueError:
                wait = 5 * 2**attempt
            self.show(f"  OneNote is limiting requests; waiting {wait:.0f} s")
            self.sleep(wait)
        if r.status_code == 401:
            raise SignInExpired("Microsoft rejected the sign-in; it may have expired")
        if r.status_code >= 400:
            try:
                error = r.json()["error"]
                detail = f"{error.get('code')}: {error.get('message')}"
            except (ValueError, KeyError, TypeError, AttributeError):
                detail = r.text[:300]
            raise GraphError(f"OneNote answered {r.status_code} ({detail})")
        return r

    def _list(self, url, params):
        while url:
            body = self._request("GET", url, params=params).json()
            yield from body.get("value", [])
            url, params = body.get("@odata.nextLink"), None

    def _find_or_create(self, url, name):
        name = clean_name(name)
        for item in self._list(url, {"$select": "id,displayName"}):
            if (item.get("displayName") or "").casefold() == name.casefold():
                return item["id"]
        return self._request("POST", url, json={"displayName": name}).json()["id"]

    def notebook(self, name):
        return self._find_or_create(f"{API}/notebooks", name)

    def section(self, notebook_id, name):
        return self._find_or_create(f"{API}/notebooks/{notebook_id}/sections", name)

    def create_page(self, section_id, payload):
        files = [("Presentation", ("page.html", payload.html.encode(), "text/html"))]
        if payload.inkml:
            files.append((
                "presentation-onenote-inkml",
                ("ink.xml", payload.inkml.encode(), "application/inkml+xml"),
            ))
        files += [(name, (name, data, mime)) for name, mime, data in payload.parts]
        return self._request(
            "POST", f"{API}/sections/{section_id}/pages", files=files
        ).json()

    def notebooks(self):
        return list(self._list(f"{API}/notebooks", {"$select": "id,displayName"}))

    def sections(self, notebook_id):
        """Yield (names, id) for every section, including those in section groups."""
        pending = [((), f"{API}/notebooks/{notebook_id}")]
        while pending:
            path, url = pending.pop(0)
            for section in self._list(f"{url}/sections", {"$select": "id,displayName"}):
                yield (*path, section["displayName"]), section["id"]
            for group in self._list(f"{url}/sectionGroups", {"$select": "id,displayName"}):
                pending.append(
                    ((*path, group["displayName"]), f"{API}/sectionGroups/{group['id']}"))

    def pages(self, section_id):
        return list(self._list(
            f"{API}/sections/{section_id}/pages",
            {"$select": "id,title,lastModifiedDateTime", "$top": "100"},
        ))

    def page_content(self, page_id):
        """Return (body, content type): the page's HTML and its ink."""
        r = self._request(
            "GET", f"{API}/pages/{page_id}/content", params={"includeinkML": "true"})
        return r.content, r.headers.get("Content-Type", "")

    def read_page(self, title, page_id, check=lambda: None):
        page = onenote.parse_page(title, *self.page_content(page_id))
        for picture in page.pictures:
            check()
            try:
                picture.data = self.resource(picture.url)
            except SignInExpired:
                raise
            except GraphError as e:
                page.warn(f"a picture was left out: {e}")
        return page

    def page_exists(self, page_id):
        return True  # asking would use up OneNote's limit on requests

    def close(self):
        self.session.close()

    def resource(self, url):
        """Download a picture. The sign-in is only ever sent to Graph itself."""
        base, target = urlsplit(API), urlsplit(url)
        if (target.scheme, target.netloc) != (base.scheme, base.netloc):
            raise GraphError("the picture is stored outside OneNote")
        return self._request("GET", url).content

    def count_ink(self, page_id):
        """Number of strokes OneNote reports back for a page."""
        for delay in (3, 5, 10, 20):  # new pages take a moment to appear
            self.sleep(delay)
            try:
                r = self._request(
                    "GET", f"{API}/pages/{page_id}/content", params={"includeinkML": "true"}
                )
            except SignInExpired:
                raise
            except GraphError:
                continue
            return len(re.findall(rb"<(?:\w+:)?trace[\s>]", r.content))
        return None


# --- remembering what was uploaded ----------------------------------------------


class History:
    """Lets an interrupted run carry on without creating duplicate pages."""

    def __init__(self, path=None):
        self.path = path or CONFIG_DIR / "uploaded.json"
        try:
            self.pages = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.pages = {}

    def get(self, section_id, key, number):
        return self.pages.get(f"{section_id}|{key}|{number}")

    def put(self, section_id, key, number, digest, page_id):
        self.pages[f"{section_id}|{key}|{number}"] = {"digest": digest, "page": page_id}
        write_private(self.path, json.dumps(self.pages, indent=1))
