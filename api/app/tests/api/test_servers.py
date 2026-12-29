import pytest
from app.auth import auth
from app.models import organisation as organisation_models
from app.models import server as server_models
from app.schemas.secret_mask import SECRET_MASK
from app.tests.api_tester import ApiTester
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session


class TestServersResource(ApiTester):
    @pytest.mark.parametrize("scopes", [["servers:read"]])
    def test_get_servers(
        self,
        client: TestClient,
        server_1: server_models.Server,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/servers/", headers={"Authorization": "Bearer " + auth_token}
        )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK

        assert len(data) == 1
        assert data[0]["id"] == server_1.id
        assert data[0]["name"] == server_1.name
        assert data[0]["url"] == server_1.url
        assert data[0]["org_id"] == server_1.org_id
        assert data[0]["remote_org_id"] == server_1.remote_org_id
        assert data[0]["push"] == server_1.push
        assert data[0]["pull"] == server_1.pull
        assert data[0]["push_sightings"] == server_1.push_sightings
        assert data[0]["push_galaxy_clusters"] == server_1.push_galaxy_clusters
        assert data[0]["pull_galaxy_clusters"] == server_1.pull_galaxy_clusters
        assert data[0]["publish_without_email"] == server_1.publish_without_email
        assert data[0]["self_signed"] == server_1.self_signed
        assert data[0]["internal"] == server_1.internal
        assert data[0]["unpublish_event"] == server_1.unpublish_event
        assert data[0]["skip_proxy"] == server_1.skip_proxy
        assert data[0]["caching_enabled"] == server_1.caching_enabled
        assert data[0]["priority"] == server_1.priority

    @pytest.mark.parametrize("scopes", [[]])
    def test_get_servers_unauthorized(self, client: TestClient, auth_token: auth.Token):
        response = client.get(
            "/servers/", headers={"Authorization": "Bearer " + auth_token}
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.parametrize("scopes", [["servers:create"]])
    def test_create_server(
        self,
        client: TestClient,
        organisation_1: organisation_models.Organisation,
        auth_token: auth.Token,
    ):
        response = client.post(
            "/servers/",
            json={
                "name": "test",
                "url": "http://localhost",
                "authkey": "JOvupq7Y96531wkWZBrIgbaxqaZIQqaYs9izZJ0g",
                "org_id": organisation_1.id,
                "remote_org_id": 1,
                "push": False,
                "pull": True,
                "push_sightings": False,
                "push_galaxy_clusters": False,
                "pull_galaxy_clusters": False,
                "publish_without_email": True,
                "self_signed": True,
                "internal": True,
                "unpublish_event": False,
                "skip_proxy": False,
                "caching_enabled": False,
                "priority": 0,
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_201_CREATED
        assert data["id"] is not None
        assert data["name"] == "test"
        assert data["url"] == "http://localhost"
        assert data["org_id"] == organisation_1.id
        assert data["remote_org_id"] == 1
        assert data["push"] is False
        assert data["pull"] is True
        assert data["push_sightings"] is False
        assert data["push_galaxy_clusters"] is False
        assert data["pull_galaxy_clusters"] is False
        assert data["publish_without_email"] is True
        assert data["self_signed"] is True
        assert data["internal"] is True
        assert data["unpublish_event"] is False
        assert data["skip_proxy"] is False
        assert data["caching_enabled"] is False
        assert data["priority"] == 0

    @pytest.mark.parametrize("scopes", [["servers:read"]])
    def test_create_server_unauthorized(
        self, client: TestClient, auth_token: auth.Token
    ):
        response = client.post(
            "/servers/",
            json={
                "name": "test",
                "url": "http://localhost",
                "authkey": "JOvupq7Y96531wkWZBrIgbaxqaZIQqaYs9izZJ0g",
                "org_id": 1,
                "remote_org_id": 1,
                "push": False,
                "pull": True,
                "push_sightings": False,
                "push_galaxy_clusters": False,
                "pull_galaxy_clusters": False,
                "publish_without_email": True,
                "self_signed": True,
                "internal": True,
                "unpublish_event": False,
                "skip_proxy": False,
                "caching_enabled": False,
                "priority": 0,
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.parametrize("scopes", [["servers:create"]])
    def test_create_server_incomplete(self, client: TestClient, auth_token: auth.Token):
        # missing value
        response = client.post(
            "/servers/",
            json={
                "name": "foobar",
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    @pytest.mark.parametrize("scopes", [["servers:update"]])
    def test_update_server(
        self,
        client: TestClient,
        server_1: server_models.Server,
        auth_token: auth.Token,
    ):
        response = client.patch(
            f"/servers/{server_1.id}",
            json={
                "name": "updated via API",
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK
        assert data["name"] == "updated via API"

    @pytest.mark.parametrize("scopes", [["servers:delete"]])
    def test_delete_server(
        self,
        client: TestClient,
        server_1: server_models.Server,
        auth_token: auth.Token,
    ):
        response = client.delete(
            f"/servers/{server_1.id}",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT


class TestServerDestinations(ApiTester):
    """MISP servers connect only to allowed hosts, never to loopback or cloud
    metadata addresses (app.services.outbound)."""

    def _server(self, url):
        return {
            "name": "probe",
            "url": url,
            "authkey": "JOvupq7Y96531wkWZBrIgbaxqaZIQqaYs9izZJ0g",
            "org_id": 1,
            "remote_org_id": 1,
            "push": False,
            "pull": True,
            "push_sightings": False,
            "push_galaxy_clusters": False,
            "pull_galaxy_clusters": False,
            "publish_without_email": True,
            "self_signed": True,
            "internal": True,
            "unpublish_event": False,
            "skip_proxy": False,
            "caching_enabled": False,
            "priority": 0,
        }

    @pytest.mark.parametrize("scopes", [["servers:create"]])
    def test_url_checked_on_save(
        self,
        client: TestClient,
        organisation_1: organisation_models.Organisation,
        auth_token: auth.Token,
        monkeypatch,
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        monkeypatch.setattr("app.services.outbound.allowed_hosts", lambda kind: [])
        metadata = client.post(
            "/servers/",
            json={**self._server("http://169.254.169.254/"), "org_id": organisation_1.id},
            headers=headers,
        )
        assert metadata.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

        monkeypatch.setattr(
            "app.services.outbound.allowed_hosts", lambda kind: ["misp.partner.example"]
        )
        refused = client.post(
            "/servers/",
            json={**self._server("https://other.example/"), "org_id": organisation_1.id},
            headers=headers,
        )
        assert refused.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
        assert "servers.source_hosts" in refused.json()["detail"]
        allowed = client.post(
            "/servers/",
            json={
                **self._server("https://misp.partner.example/"),
                "org_id": organisation_1.id,
            },
            headers=headers,
        )
        assert allowed.status_code == status.HTTP_201_CREATED, allowed.text

    def test_connection_checked_before_the_key_is_sent(self, monkeypatch):
        from app.repositories import servers as servers_repository

        monkeypatch.setattr("app.services.outbound.allowed_hosts", lambda kind: [])
        for url in ("http://127.0.0.1:8080", "http://169.254.169.254"):
            server = server_models.Server(url=url, authkey="k" * 40, self_signed=True)
            with pytest.raises(Exception, match="never fetch"):
                servers_repository.get_remote_misp_connection(server)

    @pytest.mark.parametrize("scopes", [["servers:read"]])
    def test_sources(self, client: TestClient, auth_token: auth.Token, monkeypatch):
        monkeypatch.setattr(
            "app.services.outbound.allowed_hosts", lambda kind: ["misp.partner.example"]
        )
        response = client.get(
            "/servers/sources", headers={"Authorization": "Bearer " + auth_token}
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {"hosts": ["misp.partner.example"]}


class TestServerAuthkey(ApiTester):
    """The authkey is write-only, and never follows a server to a new host."""

    KEY = "JOvupq7Y96531wkWZBrIgbaxqaZIQqaYs9izZJ0g"

    @pytest.mark.parametrize("scopes", [["servers:read"]])
    def test_masked_on_read(
        self,
        client: TestClient,
        server_1: server_models.Server,
        auth_token: auth.Token,
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        for path in ("/servers/", f"/servers/{server_1.id}"):
            response = client.get(path, headers=headers)
            assert response.status_code == status.HTTP_200_OK
            assert self.KEY not in response.text
            assert SECRET_MASK in response.text

    @pytest.mark.parametrize("scopes", [["servers:create"]])
    def test_create(
        self,
        client: TestClient,
        db: Session,
        organisation_1: organisation_models.Organisation,
        auth_token: auth.Token,
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        payload = {
            "name": "created",
            "url": "https://misp.partner.example",
            "authkey": self.KEY,
            "org_id": organisation_1.id,
            "remote_org_id": 1,
            "push": False,
            "pull": True,
            "push_sightings": False,
            "push_galaxy_clusters": False,
            "pull_galaxy_clusters": False,
            "publish_without_email": True,
            "self_signed": False,
            "internal": False,
            "unpublish_event": False,
            "skip_proxy": False,
            "caching_enabled": False,
            "priority": 0,
        }
        created = client.post("/servers/", json=payload, headers=headers)
        assert created.status_code == status.HTTP_201_CREATED, created.text
        assert created.json()["authkey"] == SECRET_MASK
        # What is stored is the key itself.
        assert db.get(server_models.Server, created.json()["id"]).authkey == self.KEY

        masked = client.post(
            "/servers/", json={**payload, "authkey": SECRET_MASK}, headers=headers
        )
        assert masked.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    @pytest.mark.parametrize("scopes", [["servers:read", "servers:update"]])
    def test_update(
        self,
        client: TestClient,
        db: Session,
        server_1: server_models.Server,
        auth_token: auth.Token,
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        path = f"/servers/{server_1.id}"

        def patch(payload):
            response = client.patch(path, json=payload, headers=headers)
            db.refresh(server_1)
            return response

        # Sending the whole masked server back, as the edit form does.
        server = client.get(path, headers=headers).json()
        response = patch({**server, "name": "renamed"})
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json()["authkey"] == SECRET_MASK
        assert server_1.name == "renamed"
        assert server_1.authkey == self.KEY

        # A new destination, or weaker verification, needs the key again.
        for change in ({"url": "https://attacker.example"}, {"self_signed": False}):
            for authkey in ({}, *({"authkey": v} for v in (SECRET_MASK, "", None))):
                response = patch({**change, **authkey})
                assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
                assert "authkey" in response.json()["detail"]
                assert self.KEY not in response.text
        assert server_1.url == "http://localhost"
        assert server_1.self_signed is True
        assert server_1.authkey == self.KEY

        response = patch({"url": "https://new.example", "authkey": "n" * 40})
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json()["authkey"] == SECRET_MASK
        assert server_1.url == "https://new.example"
        assert server_1.authkey == "n" * 40
