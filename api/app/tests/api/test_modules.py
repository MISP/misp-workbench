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
