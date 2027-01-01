"""App pages: README, icon and labelled settings of an artifact, and what new versions keep of them."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.artifacts.app_page import AppPage
from app.artifacts.models import Artifact
from app.artifacts.registry_images import sync_registry_artifact
from app.audit.models import AuditEvent
from app.core.exceptions import ValidationAppError
from app.deployments.install import effective_spec, own_settings, with_new_variables
from tests.conftest import auth_header, create_org_with_owner, create_user
from tests.test_stacks import _save, _setup, fake_registry, stacks  # noqa: F401 (fixtures)

ICON = '<svg xmlns="http://www.w3.org/2000/svg"><circle r="4"/></svg>'
DATABASE = {
    "name": "database",
    "services": [
        {
            "name": "db",
            "image": "postgres:17",
            "environment": {"POSTGRES_PASSWORD": "${DB_PASSWORD}", "TZ": "${TIMEZONE}", "KEEP": "$${NOT_READ}"},
        }
    ],
}
PASSWORD = {"name": "DB_PASSWORD", "label": "Password", "type": "password", "required": True}
TIMEZONE = {"name": "TIMEZONE", "label": "Time zone", "default": "Europe/Berlin"}


def _file(path: str, text: str) -> dict[str, str]:
    return {"path": path, "content_base64": base64.b64encode(text.encode()).decode()}


def _page(client: TestClient, org, headers, artifact_id: str) -> dict[str, Any]:
    response = client.get(f"/api/v1/organizations/{org.id}/artifacts/{artifact_id}/page", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.usefixtures("stacks")
def test_readme_and_icon_of_the_folder_become_the_page_and_stay_for_the_next_version(
    client: TestClient, db_session: Session
) -> None:
    org, headers = _setup(client, db_session)
    files = [_file("README.md", "# Database"), _file("icon.svg", ICON)]
    page = {"settings": [PASSWORD, TIMEZONE], "web": {"port": 8080}}
    saved = _save(client, org.id, headers, DATABASE, files=files, page=page)
    assert saved.status_code == 201, saved.text
    artifact = saved.json()["artifact"]
    # Devices do not get them, and every Deploy must give the password.
    assert not artifact["spec"].get("files") and artifact["file_name"] != "stack.zip"
    assert not artifact["spec"].get("env")
    assert artifact["spec"]["secret_env"] == ["DB_PASSWORD"]
    assert saved.json()["warnings"] == []
    first = _page(client, org, headers, artifact["id"])
    assert (first["readme"], first["icon"]) == ("# Database", ICON)
    assert first["web"] == {"port": 8080, "service": "db"}
    assert [setting["name"] for setting in first["settings"]] == ["DB_PASSWORD", "TIMEZONE"]

    # The next version changes the README only, and no longer reads TIMEZONE.
    services = [{**DATABASE["services"][0], "environment": {"POSTGRES_PASSWORD": "${DB_PASSWORD}"}}]
    second = _save(client, org.id, headers, DATABASE, services=services, files=[_file("README.md", "# New")])
    assert second.status_code == 201, second.text
    assert [warning["code"] for warning in second.json()["warnings"]] == ["app_page"]
    assert second.json()["artifact"]["spec"]["secret_env"] == ["DB_PASSWORD"]
    page = _page(client, org, headers, second.json()["artifact"]["id"])
    assert (page["readme"], page["icon"]) == ("# New", ICON)
    assert [setting["name"] for setting in page["settings"]] == ["DB_PASSWORD"]


@pytest.mark.usefixtures("stacks")
def test_a_mounted_readme_still_reaches_the_device(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    services = [{"name": "web", "image": "nginx:1.27", "files": ["./README.md:/srv/README.md:ro"]}]
    saved = _save(client, org.id, headers, {"name": "web", "services": services, "files": [_file("README.md", "hi")]})
    assert saved.status_code == 201, saved.text
    assert [item["path"] for item in saved.json()["artifact"]["spec"]["files"]] == ["README.md"]
    assert _page(client, org, headers, saved.json()["artifact"]["id"])["readme"] == "hi"


@pytest.mark.usefixtures("stacks")
def test_an_unusable_icon_is_kept_as_a_file_with_a_warning(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    bad = _file("icon.svg", "<svg><script>alert(1)</script></svg>")
    saved = _save(client, org.id, headers, DATABASE, files=[bad])
    assert saved.status_code == 201, saved.text
    assert [warning["code"] for warning in saved.json()["warnings"]] == ["unused_file", "app_page"]
    assert _page(client, org, headers, saved.json()["artifact"]["id"])["icon"] is None


@pytest.mark.usefixtures("stacks")
@pytest.mark.parametrize(
    ("page", "message"),
    [
        ({"settings": [{"name": "NOT_READ", "label": "x"}]}, "no service uses ${NOT_READ}"),
        ({"settings": [{"name": "DB", "label": "x"}]}, "no service uses ${DB}"),
        ({"settings": [{**PASSWORD, "default": "x"}]}, "a password has no default"),
        ({"settings": [{**TIMEZONE, "type": "choice"}]}, "a choice needs options"),
        ({"settings": [{**TIMEZONE, "type": "number"}]}, "the default is not a number"),
        ({"settings": [TIMEZONE, TIMEZONE]}, "TIMEZONE is listed twice"),
        ({"web": {"port": 80, "service": "web"}}, "name the service it belongs to (db)"),
        ({"icon": "not an svg"}, "The icon must be an SVG"),
    ],
)
def test_a_page_that_does_not_fit_is_refused(
    client: TestClient, db_session: Session, page: dict[str, Any], message: str
) -> None:
    org, headers = _setup(client, db_session)
    response = _save(client, org.id, headers, DATABASE, page=page)
    assert response.status_code == 422 and message in response.text


@pytest.mark.usefixtures("stacks")
def test_the_page_changes_without_a_new_version(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    artifact = _save(client, org.id, headers, DATABASE, env={"TIMEZONE": "UTC"}).json()["artifact"]
    url = f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}/page"
    empty = client.get(url, headers=headers).json()
    assert empty == AppPage().model_dump()

    changed = {**empty, "summary": "  A\n database ", "readme": "Hello", "settings": [TIMEZONE]}
    response = client.put(url, headers=headers, json=changed)
    assert response.status_code == 200, response.text
    assert client.get(url, headers=headers).json()["summary"] == "A database"
    event = db_session.query(AuditEvent).filter_by(action="artifact.update").one()
    assert event.metadata_["app_page"] == ["readme", "settings", "summary"]
    after = client.get(f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}", headers=headers).json()
    assert after["spec"] == artifact["spec"]

    # A value everyone can read cannot become a password.
    secret = {**empty, "settings": [{"name": "TIMEZONE", "label": "x", "type": "password"}]}
    refused = client.put(url, headers=headers, json=secret)
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "invalid_app_page"

    stranger_owner = create_user(db_session, email="other@example.com")
    other, _ = create_org_with_owner(db_session, stranger_owner, slug="other")
    other_headers = auth_header(client, "other@example.com")
    stranger = f"/api/v1/organizations/{other.id}/artifacts/{artifact['id']}/page"
    assert client.get(stranger, headers=other_headers).status_code == 404
    assert client.put(stranger, headers=other_headers, json=changed).status_code == 404
    assert client.put(url, headers=other_headers, json=changed).status_code == 404


@pytest.mark.usefixtures("stacks")
def test_a_changed_default_or_type_is_used_by_the_next_deploy(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    env = {"TIMEZONE": "UTC"}
    saved = _save(client, org.id, headers, DATABASE, env=env, page={"settings": [TIMEZONE]}).json()["artifact"]
    row = db_session.get(Artifact, saved["id"])
    assert row is not None
    assert effective_spec(row, {}, [])["env"] == {"TIMEZONE": "Europe/Berlin"}
    # A Deploy's own env is all of it, and a secret is no default.
    assert not effective_spec(row, {"env": {}}, []).get("env")
    # The builder sends the env of the version before: a setting made a password drops the value.
    secret = {**TIMEZONE, "type": "password", "default": None}
    second = _save(client, org.id, headers, DATABASE, env=env, page={"settings": [secret]})
    assert second.status_code == 201, second.text
    assert not second.json()["artifact"]["spec"].get("env")


@pytest.mark.usefixtures("stacks")
def test_a_kept_readme_does_not_undo_an_edit(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    services = [{"name": "web", "image": "nginx:1.27", "files": ["./README.md:/srv/README.md:ro"]}]
    body = {"name": "web", "services": services}
    first = _save(client, org.id, headers, body, files=[_file("README.md", "old")]).json()["artifact"]
    url = f"/api/v1/organizations/{org.id}/artifacts/{first['id']}/page"
    assert client.put(url, headers=headers, json={"readme": "edited"}).status_code == 200
    kept = [{"path": "README.md", "keep": True}]
    second = _save(client, org.id, headers, body, files=kept, files_from=first["id"]).json()["artifact"]
    assert _page(client, org, headers, second["id"])["readme"] == "edited"


@pytest.mark.usefixtures("stacks")
def test_a_utf16_readme_is_left_out_with_a_warning(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    saved = _save(client, org.id, headers, DATABASE, files=[_file("README.md", "h\x00i\x00")])
    assert saved.status_code == 201, saved.text
    assert "app_page" in [warning["code"] for warning in saved.json()["warnings"]]
    url = f"/api/v1/organizations/{org.id}/artifacts/{saved.json()['artifact']['id']}/page"
    assert client.put(url, headers=headers, json={"summary": "a\x00"}).status_code == 422


def _push(db_session: Session, org, tag: str, digest: str) -> Artifact:
    artifact = sync_registry_artifact(
        db_session,
        organization_id=org.id,
        repository="web",
        tag=tag,
        image_ref=f"registry.test/acme/web:{tag}",
        digest="sha256:" + digest * 64,
        size_bytes=1,
        platforms=[],
    )
    assert artifact is not None
    db_session.commit()
    return artifact


def test_a_pushed_version_and_a_copy_keep_the_page(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    first = _push(db_session, org, "1.0", "a")
    page = {"readme": "Web", "settings": [{"name": "GREETING", "label": "Greeting"}], "web": {"port": 80}}
    base = f"/api/v1/organizations/{org.id}/artifacts"
    assert client.put(f"{base}/{first.id}/page", headers=headers, json=page).status_code == 200
    second = _push(db_session, org, "1.1", "b")
    assert _page(client, org, headers, str(second.id))["readme"] == "Web"
    assert _page(client, org, headers, str(second.id))["web"] == {"port": 80, "service": None}

    copy = client.post(f"{base}/{second.id}/versions", headers=headers, json={"version": "1.2"})
    assert copy.status_code == 201, copy.text
    assert _page(client, org, headers, copy.json()["id"])["settings"][0]["label"] == "Greeting"


@pytest.mark.usefixtures("stacks")
def test_a_password_made_required_or_optional_later_counts_for_the_next_deploy(
    client: TestClient, db_session: Session
) -> None:
    org, headers = _setup(client, db_session)
    optional = {**PASSWORD, "required": False}
    saved = _save(client, org.id, headers, DATABASE, page={"settings": [optional]}).json()["artifact"]
    url = f"/api/v1/organizations/{org.id}/artifacts/{saved['id']}/page"
    row = db_session.get(Artifact, saved["id"])
    assert row is not None
    assert "secret_env" not in effective_spec(row, {}, [])
    assert client.put(url, headers=headers, json={"settings": [PASSWORD]}).status_code == 200
    db_session.refresh(row)
    with pytest.raises(ValidationAppError, match="DB_PASSWORD"):
        effective_spec(row, {}, [])
    # And the other way, for a stack saved while it was required.
    second = _save(client, org.id, headers, DATABASE, page={"settings": [PASSWORD]}).json()["artifact"]
    url = f"/api/v1/organizations/{org.id}/artifacts/{second['id']}/page"
    assert client.put(url, headers=headers, json={"settings": [optional]}).status_code == 200
    row = db_session.get(Artifact, second["id"])
    assert row is not None
    db_session.refresh(row)
    assert "secret_env" not in effective_spec(row, {}, [])


@pytest.mark.usefixtures("stacks")
def test_values_equal_to_a_labelled_default_stay_own_settings(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    env = {"TIMEZONE": "UTC"}
    saved = _save(client, org.id, headers, DATABASE, env=env, page={"settings": [TIMEZONE]}).json()["artifact"]
    row = db_session.get(Artifact, saved["id"])
    assert row is not None
    # The label's default may have become this value only after somebody chose it.
    for chosen in ({"TIMEZONE": "Europe/Berlin"}, env, {}):
        assert own_settings(row, {"env": chosen}) == {"env": chosen}
    # Also when the label's default is the artifact's own value.
    same = _save(client, org.id, headers, DATABASE, env=env, page={"settings": [{**TIMEZONE, "default": "UTC"}]})
    second = db_session.get(Artifact, same.json()["artifact"]["id"])
    assert second is not None and own_settings(second, {"env": env}) == {"env": env}
    # Another version still brings the variables that are new in it, and no others.
    second.spec = {**second.spec, "env": {**env, "NEW_URL": "http://a", "PIN": "1"}}
    carried = with_new_variables({"env": {"OWN": "1"}}, row, second, {"PIN": "secret"})
    assert carried == {"env": {"OWN": "1", "NEW_URL": "http://a"}}
    # A setting without a default that the old version asked for already is not new.
    row.app_page = {**row.app_page, "settings": [*row.app_page["settings"], {"name": "NEW_URL", "label": "URL"}]}
    assert with_new_variables({"env": {"OWN": "1"}}, row, second, {"PIN": "secret"}) == {"env": {"OWN": "1"}}
    db_session.rollback()
    # An empty default is none, as in the Deploy form.
    url = f"/api/v1/organizations/{org.id}/artifacts/{saved['id']}/page"
    empty = {"settings": [{**TIMEZONE, "default": ""}]}
    assert client.put(url, headers=headers, json=empty).json()["settings"][0]["default"] is None
    db_session.refresh(row)
    assert effective_spec(row, {}, [])["env"] == env and own_settings(row, {"env": env}) == {}


@pytest.mark.usefixtures("stacks")
def test_a_moved_web_page_does_not_refuse_an_old_setting(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    _save(client, org.id, headers, DATABASE, page={"settings": [TIMEZONE]})
    services = [{"name": "site", "image": "nginx:1.27"}]
    web = {"web": {"port": 80, "service": "site"}}
    saved = _save(client, org.id, headers, DATABASE, services=services, page=web)
    assert saved.status_code == 201, saved.text
    assert any("TIMEZONE" in warning["message"] for warning in saved.json()["warnings"])
    page = _page(client, org, headers, saved.json()["artifact"]["id"])
    assert page["settings"] == [] and page["web"] == {"port": 80, "service": "site"}
    refused = _save(client, org.id, headers, DATABASE, services=services, page={"settings": [TIMEZONE]})
    assert refused.status_code == 422


@pytest.mark.usefixtures("stacks")
def test_a_kept_readme_that_is_no_longer_mounted_leaves_the_bundle(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    mounted = [{"name": "web", "image": "nginx:1.27", "files": ["./README.md:/srv/README.md:ro"]}]
    stack = {"name": "web", "services": mounted}
    first = _save(client, org.id, headers, stack, files=[_file("README.md", "hi")]).json()["artifact"]
    url = f"/api/v1/organizations/{org.id}/artifacts/{first['id']}/page"
    assert client.put(url, headers=headers, json={"readme": "edited"}).status_code == 200
    plain = [{"name": "web", "image": "nginx:1.27"}]
    kept = [{"path": "README.md", "keep": True}]
    second = _save(client, org.id, headers, stack, services=plain, files=kept, files_from=first["id"])
    assert second.status_code == 201, second.text
    assert not second.json()["artifact"]["spec"].get("files")
    assert _page(client, org, headers, second.json()["artifact"]["id"])["readme"] == "edited"


def test_a_container_needs_its_required_passwords_too() -> None:
    row = Artifact(name="shop", version="1", kind="docker", source="external_image", image_ref="acme/shop:1")
    row.spec = {"secret_env": ["LISTED"]}
    row.app_page = {"settings": [PASSWORD]}
    with pytest.raises(ValidationAppError, match="DB_PASSWORD"):
        effective_spec(row, {}, [])
    assert effective_spec(row, {}, ["DB_PASSWORD"])["secret_env"] == ["DB_PASSWORD"]
