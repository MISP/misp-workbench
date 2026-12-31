import json
from unittest.mock import MagicMock, patch

import pytest
from app.auth import auth
from app.models import module as module_models
from app.services.opensearch import get_opensearch_client
from app.tests.api_tester import ApiTester
from fastapi import status
from fastapi.testclient import TestClient


class TestModulesResource(ApiTester):
    @pytest.mark.parametrize("scopes", [["modules:read"]])
    def test_get_modules(
        self,
        client: TestClient,
        module_1_settings: module_models.ModuleSettings,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/modules/", headers={"Authorization": "Bearer " + auth_token}
        )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK

        for module in data:
            if module["name"] == module_1_settings.module_name:
                assert module["enabled"] == module_1_settings.enabled
                assert module["config"] == module_1_settings.config

    @pytest.mark.parametrize("scopes", [[]])
    def test_get_modules_unauthorized(self, client: TestClient, auth_token: auth.Token):
        response = client.get(
            "/modules/", headers={"Authorization": "Bearer " + auth_token}
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.parametrize("scopes", [["modules:update"]])
    def test_update_module_settings(
        self,
        client: TestClient,
        module_1_settings: module_models.ModuleSettings,
        auth_token: auth.Token,
    ):
        response = client.patch(
            f"/modules/{module_1_settings.module_name}",
            json={"enabled": True, "config": {"test": "test"}},
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_200_OK

    @pytest.mark.parametrize("scopes", [["modules:read"]])
    def test_update_module_settings_unauthorized(
        self,
        client: TestClient,
        auth_token: auth.Token,
        module_1_settings: module_models.ModuleSettings,
    ):
        response = client.patch(
            f"/modules/{module_1_settings.module_name}",
            json={"enabled": False},
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.parametrize("scopes", [["modules:query"]])
    def test_query_module(
        self,
        client: TestClient,
        module_1_settings: module_models.ModuleSettings,
        auth_token: auth.Token,
    ):
        mmdb_lookup_response = {
            "results": {
                "Attribute": [
                    {"type": "ip-dst", "value": "8.8.8.8"},
                ],
                "Object": [
                    {
                        "name": "geolocation",
                        "Attribute": [
                            {"type": "country-code", "value": "US"},
                        ],
                    },
                    {
                        "name": "geolocation",
                        "Attribute": [
                            {"type": "country-code", "value": "US"},
                        ],
                    },
                    {
                        "name": "asn",
                        "Attribute": [
                            {"type": "AS", "value": "AS15169"},
                        ],
                    },
                ],
            }
        }

        with patch("app.repositories.modules.requests.post") as mock_post:
            mock_post.return_value = MagicMock(
                json=MagicMock(return_value=mmdb_lookup_response),
                status_code=200,
            )

            response = client.post(
                "/modules/query",
                headers={"Authorization": "Bearer " + auth_token},
                json={
                    "module": module_1_settings.module_name,
                    "attribute": {"type": "ip-dst", "uuid": "", "value": "8.8.8.8"},
                },
            )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK
        assert data["results"]["Attribute"][0]["value"] == "8.8.8.8"
        assert data["results"]["Object"][0]["name"] == "geolocation"
        assert data["results"]["Object"][1]["name"] == "geolocation"
        assert data["results"]["Object"][2]["name"] == "asn"

    @pytest.mark.parametrize("scopes", [["modules:query"]])
    def test_query_module_not_enabled(self, client: TestClient, auth_token: auth.Token):
        response = client.post(
            "/modules/query",
            headers={"Authorization": "Bearer " + auth_token},
            json={"module": "nope", "attribute": {"type": "md5", "value": "x"}},
        )
        assert response.status_code == status.HTTP_409_CONFLICT
        assert "not enabled" in response.json()["detail"]

    @pytest.mark.parametrize(
        "scopes,with_file",
        [
            (["modules:query", "objects:read"], False),
            (["modules:query", "objects:read", "attachments:download"], True),
        ],
    )
    def test_enrich_object(
        self,
        client: TestClient,
        module_1_settings: module_models.ModuleSettings,
        object_1,
        auth_token: auth.Token,
        with_file: bool,
    ):
        os_client = get_opensearch_client()
        for i, (type_, deleted) in enumerate(
            [("attachment", False), ("ip-dst", False), ("md5", True)]
        ):
            uuid = f"0b1ec700-0000-4000-8000-{i:012d}"
            os_client.index(
                index="misp-attributes",
                id=uuid,
                body={
                    "uuid": uuid,
                    "event_uuid": str(object_1.event_uuid),
                    "object_uuid": str(object_1.uuid),
                    "object_relation": type_,
                    "category": "Other",
                    "type": type_,
                    "value": f"value {i}",
                    "deleted": deleted,
                    "timestamp": 1577836800,
                    "tags": [],
                },
                refresh=True,
            )
        answer = {"results": {"Object": [{"name": "found"}]}}
        headers = {"Authorization": "Bearer " + auth_token}
        url = f"/objects/{object_1.uuid}/enrich"
        with (
            patch("app.repositories.modules.requests.post") as mock_post,
            patch(
                "app.services.attachments.get_b64_attachment", return_value="ZmlsZQ=="
            ),
        ):
            mock_post.return_value = MagicMock(json=MagicMock(return_value=answer))
            body = {"module": module_1_settings.module_name}
            response = client.post(url, headers=headers, json=body)
            assert response.status_code == status.HTTP_200_OK, response.text
            assert response.json() == answer

            sent = json.loads(mock_post.call_args.args[1])
            missing = client.post(f"/objects/{uuid}/enrich", headers=headers, json=body)
            disabled = client.post(url, headers=headers, json={"module": "nope"})
        # Some modules go by which key is there.
        assert set(sent) == {"module", "object", "config"}
        assert sent["object"]["uuid"] == str(object_1.uuid)
        attributes = {a["type"]: a for a in sent["object"]["Attribute"]}
        assert set(attributes) == {"attachment", "ip-dst"}
        assert ("data" in attributes["attachment"]) is with_file
        assert missing.status_code == status.HTTP_404_NOT_FOUND
        assert disabled.status_code == status.HTTP_409_CONFLICT

    @pytest.mark.parametrize("scopes", [["modules:query"], ["objects:read"]])
    def test_enrich_object_unauthorized(
        self, client: TestClient, object_1, auth_token: auth.Token
    ):
        response = client.post(
            f"/objects/{object_1.uuid}/enrich",
            headers={"Authorization": "Bearer " + auth_token},
            json={"module": "mmdb_lookup"},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.parametrize("scopes", [["modules:query"]])
    def test_query_modules_unauthorized(
        self,
        client: TestClient,
        auth_token: auth.Token,
        module_1_settings: module_models.ModuleSettings,
    ):
        response = client.patch(
            "/modules/query",
            json={
                "module": module_1_settings.module_name,
                "attribute": {"type": "ip-dst", "uuid": "", "value": "8.8.8.8"},
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.parametrize("scopes", [["modules:query"]])
    def test_user_module_settings(
        self,
        client: TestClient,
        db,
        api_tester_user,
        user_1,
        module_1_settings: module_models.ModuleSettings,
        auth_token: auth.Token,
    ):
        name = module_1_settings.module_name
        url = f"/modules/{name}/user-settings"
        headers = {"Authorization": "Bearer " + auth_token}
        shared = {"username": "shared", "apikey": "shared", "url": "https://shared"}
        module_1_settings.config = shared
        # Another user's are neither listed nor used.
        db.add(
            module_models.UserModuleSettings(
                user_id=user_1.id, module_name=name, config={"apikey": "theirs"}
            )
        )
        db.commit()

        def sent_config():
            with patch("app.repositories.modules.requests.post") as mock_post:
                mock_post.return_value = MagicMock(json=MagicMock(return_value={}))
                response = client.post(
                    "/modules/query",
                    headers=headers,
                    json={"module": name, "attribute": {"type": "ip-dst"}},
                )
            assert response.status_code == status.HTTP_200_OK
            return json.loads(mock_post.call_args.args[1])["config"]

        assert client.get("/modules/user-settings", headers=headers).json() == []
        assert sent_config() == shared

        # None of the shared credentials are left, but the rest is.
        response = client.put(
            url, headers=headers, json={"config": {"token": "own", "apikey": ""}}
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.json() == {"module_name": name, "keys": ["token"]}
        assert sent_config() == {"token": "own", "url": "https://shared"}

        # Replaces what was there, and only names are told.
        client.put(url, headers=headers, json={"config": {"apikey": "own"}})
        assert sent_config() == {"apikey": "own", "url": "https://shared"}
        listed = client.get("/modules/user-settings", headers=headers)
        assert listed.json() == [{"module_name": name, "keys": ["apikey"]}]

        response = client.delete(url, headers=headers)
        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert sent_config() == shared
        assert (
            db.query(module_models.UserModuleSettings)
            .filter_by(user_id=user_1.id)
            .count()
            == 1
        )

    @pytest.mark.parametrize("scopes", [["modules:query"]])
    def test_set_user_module_settings_refused(
        self,
        client: TestClient,
        module_1_settings: module_models.ModuleSettings,
        auth_token: auth.Token,
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        empty = client.put(
            f"/modules/{module_1_settings.module_name}/user-settings",
            headers=headers,
            json={"config": {"apikey": " "}},
        )
        # What a module connects to is not a user's to choose.
        for key in ("url", "custom_API", "nameserver", "proxy_password", "region"):
            refused = client.put(
                f"/modules/{module_1_settings.module_name}/user-settings",
                headers=headers,
                json={"config": {"apikey": "own", key: "http://169.254.169.254"}},
            )
            assert refused.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
            assert key in refused.json()["detail"]
        listed = client.get("/modules/user-settings", headers=headers)
        assert listed.json() == []
        disabled = client.put(
            "/modules/nope/user-settings",
            headers=headers,
            json={"config": {"apikey": "own"}},
        )
        assert empty.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
        assert disabled.status_code == status.HTTP_409_CONFLICT

    @pytest.mark.parametrize("scopes", [["modules:read"]])
    @pytest.mark.parametrize(
        "method,path",
        [
            ("GET", "/modules/user-settings"),
            ("PUT", "/modules/mmdb_lookup/user-settings"),
            ("DELETE", "/modules/mmdb_lookup/user-settings"),
        ],
    )
    def test_user_module_settings_unauthorized(
        self, client: TestClient, auth_token: auth.Token, method: str, path: str
    ):
        response = client.request(
            method, path, headers={"Authorization": "Bearer " + auth_token}
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
