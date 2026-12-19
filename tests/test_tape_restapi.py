"""R9: the TS7700 RESTful API of the tape library console (SG24-8464 chapter 17):
tokens, GET endpoints, filter, sort, pagination, CSV, the description document
and errors."""
import csv
import io
import urllib.request

from tests.helpers import PASSWORD, Client


def rest(c, path, token="", method="GET", body=None, ok=(200,), ctype="application/json"):
    cl = Client(c.url, token)
    return cl(method, path, body=body, ok=ok, headers={"Content-Type": ctype})


def test_token_and_endpoints(consoles):
    c = consoles("tape")
    a = c.setup_admin()
    a.post("/api/volumes/insert", {"first": "R00000", "count": 5, "category": "0002"})
    a.put("/api/categories/C001", {"name": "EXPIRE", "scratch": True, "private": "000F", "expire_hours": 24, "expire_hold": True})
    a.put("/api/constructs/dc/WORMDC", {"desc": "write once", "worm": True})
    a.put("/api/constructs/dc/PLAIN", {"desc": "plain"})
    a.post("/api/volumes/constructs", {"volsers": ["R00001"], "constructs": {"dc": "WORMDC"}})

    # no token, a bad password
    assert rest(c, "/api/v1/clusters", ok=(401,)) == {"message": "The token has expired, is invalid or missing.", "statusCode": 401}
    assert rest(c, "/api/v1/token", method="POST", body={"username": "admin", "password": "wrong"}, ok=(401,))["statusCode"] == 401
    # a user who must change the password first
    a.post("/api/users", {"name": "robot", "password": "Robot123x", "role": "monitor"})
    assert rest(c, "/api/v1/token", method="POST", body={"username": "robot", "password": "Robot123x"}, ok=(403,))["statusCode"] == 403

    r = rest(c, "/api/v1/token", method="POST", body={"username": "admin", "password": PASSWORD})
    assert r["metadata"]["resources"] == 1 and r["metadata"]["request"].startswith("POST ")
    tok = r["data"][0]["token"]
    assert r["data"][0]["expireTime"].endswith("Z")
    renewed = rest(c, "/api/v1/token", tok, method="POST")["data"][0]["token"]
    assert renewed != tok

    cl = rest(c, "/api/v1/clusters", tok)["data"][0]
    assert cl["product"] == "TS7760" and cl["licensedVirtualDrives"] == 256 and cl["state"] == "online"

    cats = rest(c, "/api/v1/categories?type=scratch&category=0002", tok)
    assert cats["metadata"]["resources"] == 1 and cats["data"][0]["virtualVolumes"] == 5
    held = rest(c, "/api/v1/categories?expireTime=24&expireHold=true", tok)["data"]
    assert [x["category"] for x in held] == ["C001"]
    assert rest(c, "/api/v1/categories?owningClusters.virtualVolumes=5", tok)["data"][0]["category"] == "0002"

    dcs = rest(c, "/api/v2/dataClasses?sort=-name", tok)["data"]
    assert [x["name"] for x in dcs] == ["WORMDC", "PLAIN"] and dcs[0]["logicalWorm"] and dcs[0]["virtualVolumes"] == 1
    page = rest(c, "/api/v1/virtualVolumes?sort=volser&limit=2&offset=1", tok)["data"]
    assert [x["volser"] for x in page] == ["R00001", "R00002"] and page[0]["dataClass"] == "WORMDC"
    assert rest(c, "/api/v1/virtualVolumes?limit=2", tok, ok=(400,))["statusCode"] == 400
    assert rest(c, "/api/v1/virtualVolumes?colour=red", tok, ok=(400,))["statusCode"] == 400
    assert len(rest(c, "/api/v1/virtualDrives?state=ready", tok)["data"]) == 256

    out = rest(c, "/api/v1/virtualVolumes?category=0002", tok, ctype="text/csv")
    rows = list(csv.DictReader(io.StringIO(out.decode())))
    assert len(rows) == 5 and rows[0]["volser"] == "R00000" and rows[0]["mounted"] == "false"

    doc = rest(c, "/api/docs", tok).decode()
    assert doc.startswith("openapi:") and "/v1/categories:" in doc and "expireHold" in doc

    # GET only
    req = urllib.request.Request(c.url + "/api/v1/categories", method="DELETE", headers={"Authorization": "Bearer " + tok})
    try:
        urllib.request.urlopen(req)
        raise AssertionError("DELETE was accepted")
    except urllib.error.HTTPError as e:
        assert e.code == 405
    events = rest(c, "/api/v1/events", tok)["data"]
    assert any("RESTful API token created for admin" in e["text"] for e in events)
    assert any("Failed RESTful API logon for admin" in e["text"] for e in events)


def test_token_expires_with_the_session_timeout(tmp_path):
    from types import SimpleNamespace

    from hmcse.common import ConfigFile
    from hmcse.tape.model import Library
    from hmcse.tape.restapi import RestAPI, query
    lib = Library(ConfigFile(str(tmp_path / "c.json"), {}), str(tmp_path / "data"))
    lib.d["logout_minutes"] = 45
    api = RestAPI(SimpleNamespace(lib=lib))
    tok, expires = api._issue("admin")
    assert 44 * 60 < expires - __import__("time").time() <= 45 * 60
    req = SimpleNamespace(headers={"Authorization": "Bearer " + tok})
    assert api._user(req) == "admin"
    api.tokens[tok]["expires"] -= 46 * 60
    assert api._user(req) is None and tok not in api.tokens
    tok, _ = api._issue("admin")
    lib.d["users"]["admin"]["state"] = "locked"                # a locked user's tokens stop working
    assert api._user(SimpleNamespace(headers={"Authorization": "Bearer " + tok})) is None
    # nested filters match any child; sort keeps rows without the attribute last
    rows = [{"a": 2, "k": [{"c": 1}, {"c": 3}]}, {"a": None, "k": []}, {"a": 1, "k": [{"c": 3}]}]
    attrs = {"a": "integer", "k": "array"}
    assert query(rows, {"k.c": "3"}, attrs) == [rows[0], rows[2]]
    assert query(rows, {"sort": "a"}, attrs) == [rows[2], rows[0], rows[1]]
    assert query(rows, {"sort": "-a"}, attrs) == [rows[0], rows[2], rows[1]]
