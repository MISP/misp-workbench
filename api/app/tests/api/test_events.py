from unittest.mock import MagicMock, patch

import pytest
from app.auth import auth
from app.models import organisation as organisation_models
from app.models import tag as tag_models
from app.models import user as user_models
from app.tests.api_tester import ApiTester
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

OPENSEARCH_PATCH = "app.repositories.events.get_opensearch_client"

MOCK_HISTOGRAM_RESPONSE = {
    "aggregations": {
        "events_over_time": {
            "buckets": [
                {
                    "key_as_string": "2024-01-01T00:00:00.000Z",
                    "key": 1704067200000,
                    "doc_count": 5,
                },
                {
                    "key_as_string": "2024-01-02T00:00:00.000Z",
                    "key": 1704153600000,
                    "doc_count": 2,
                },
            ]
        }
    }
}


MOCK_ATTRIBUTE_MATCH_RESPONSE = {
    "aggregations": {
        "events": {
            "buckets": [{"key": "e-1", "doc_count": 2}],
            "sum_other_doc_count": 0,
        }
    }
}


def make_opensearch_mock(search_return=None):
    mock = MagicMock()
    mock.search.return_value = search_return or MOCK_HISTOGRAM_RESPONSE
    return mock


class TestEventsResource(ApiTester):
    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_events(
        self,
        client: TestClient,
        user_1: user_models.User,
        event_1: object,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/events/", headers={"Authorization": "Bearer " + auth_token}
        )
        data = response.json()["items"]

        assert response.status_code == status.HTTP_200_OK

        assert len(data) == 1
        assert data[0]["info"] == event_1.info
        assert data[0]["org_id"] == event_1.org_id
        assert data[0]["orgc_id"] == event_1.orgc_id
        assert data[0]["user_id"] == user_1.id

    @pytest.mark.parametrize("scopes", [[]])
    def test_get_events_unauthorized(
        self, client: TestClient, user_1: user_models.User, auth_token: auth.Token
    ):
        response = client.get(
            "/events/", headers={"Authorization": "Bearer " + auth_token}
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.parametrize("scopes", [["events:create"]])
    def test_create_event(
        self,
        client: TestClient,
        api_tester_user: user_models.User,
        auth_token: auth.Token,
    ):
        response = client.post(
            "/events/",
            json={
                "info": "test create event",
                "date": "2020-01-01",
                "analysis": 1,
                "distribution": 0,
                "threat_level": 1,
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_201_CREATED
        assert data["uuid"] is not None
        assert data["info"] == "test create event"
        assert data["user_id"] == api_tester_user.id
        assert data["org_id"] == api_tester_user.org_id

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_create_event_unauthorized(
        self,
        client: TestClient,
        organisation_1: organisation_models.Organisation,
        user_1: user_models.User,
        auth_token: auth.Token,
    ):
        response = client.post(
            "/events/",
            json={
                "info": "test create event",
                "user_id": user_1.id,
                "orgc_id": 1,
                "org_id": organisation_1.id,
                "date": "2020-01-01",
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.parametrize("scopes", [["events:create"]])
    def test_create_event_incomplete(self, client: TestClient, auth_token: auth.Token):
        # missing info
        response = client.post(
            "/events/",
            json={"user_id": 1, "orgc_id": 1, "org_id": 1, "date": "2020-01-01"},
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    @pytest.mark.parametrize("scopes", [["events:create"]])
    def test_create_event_invalid_exists(
        self, client: TestClient, event_1: object, auth_token: auth.Token
    ):
        # event with duplicated info
        response = client.post(
            "/events/",
            json={
                "info": event_1.info,
                "user_id": event_1.user_id,
                "org_id": event_1.org_id,
                "orgc_id": event_1.orgc_id,
                "date": "2020-01-01",
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert data["detail"] == "An event with this info already exists"

    @pytest.mark.parametrize("scopes", [["events:create", "events:delete"]])
    def test_create_event_info_of_deleted_event(
        self, client: TestClient, event_1: object, auth_token: auth.Token
    ):
        # a deleted event stays indexed as a tombstone, but frees its info
        response = client.delete(
            f"/events/{event_1.uuid}",
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_204_NO_CONTENT

        response = client.post(
            "/events/",
            json={
                "info": event_1.info,
                "date": "2020-01-01",
                "analysis": 1,
                "distribution": 0,
                "threat_level": 1,
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_201_CREATED
        assert data["info"] == event_1.info
        assert data["uuid"] != str(event_1.uuid)

    @pytest.mark.parametrize("scopes", [["events:update"]])
    def test_update_event(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        response = client.patch(
            f"/events/{event_1.uuid}",
            json={
                "info": "updated via API",
                "published": False,
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK
        assert data["info"] == "updated via API"
        assert data["published"] is False

    @pytest.mark.parametrize("scopes", [["events:delete"]])
    def test_delete_event(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        response = client.delete(
            f"/events/{event_1.uuid}",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT

    @pytest.mark.parametrize("scopes", [["events:update"]])
    def test_tag_event(
        self,
        client: TestClient,
        event_1: object,
        tlp_white_tag: tag_models.Tag,
        auth_token: auth.Token,
        db: Session,
    ):
        response = client.post(
            f"/events/{event_1.uuid}/tag/{tlp_white_tag.name}",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_201_CREATED

        from app.services.opensearch import get_opensearch_client

        os_client = get_opensearch_client()
        os_event = os_client.get(index="misp-events", id=str(event_1.uuid))
        tag_names = [t.get("name") for t in os_event["_source"].get("tags", [])]
        assert tlp_white_tag.name in tag_names

    @pytest.mark.parametrize("scopes", [["events:update"]])
    def test_untag_event(
        self,
        client: TestClient,
        event_1: object,
        tlp_white_tag: tag_models.Tag,
        auth_token: auth.Token,
        db: Session,
    ):
        response = client.delete(
            f"/events/{event_1.uuid}/tag/{tlp_white_tag.name}",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT

        from app.services.opensearch import get_opensearch_client

        os_client = get_opensearch_client()
        os_event = os_client.get(index="misp-events", id=str(event_1.uuid))
        tag_names = [t.get("name") for t in os_event["_source"].get("tags", [])]
        assert tlp_white_tag.name not in tag_names

    @pytest.fixture(scope="class")
    def event_2(
        self,
        db: Session,
        organisation_1: organisation_models.Organisation,
        user_1: user_models.User,
    ):
        """A second event used for force-delete and other destructive tests."""
        from datetime import datetime
        from uuid import UUID
        from app.repositories import events as events_repository
        from app.schemas import event as event_schemas

        event_create = event_schemas.EventCreate(
            info="test event 2 for force delete",
            user_id=user_1.id,
            orgc_id=1,
            org_id=organisation_1.id,
            date=datetime(2020, 1, 1),
            uuid=UUID("d8a2b0c1-aaaa-bbbb-cccc-ef1234567890"),
            timestamp=1577836800,
        )
        yield events_repository.create_event(db=db, event=event_create)

    @pytest.fixture(scope="class")
    def event_for_filter(
        self,
        db: Session,
        organisation_1: organisation_models.Organisation,
        user_1: user_models.User,
    ):
        """A stable event used for filter/search tests that won't be mutated."""
        from datetime import datetime
        from uuid import UUID
        from app.repositories import events as events_repository
        from app.schemas import event as event_schemas

        event_create = event_schemas.EventCreate(
            info="stable filter test event",
            user_id=user_1.id,
            orgc_id=1,
            org_id=organisation_1.id,
            date=datetime(2020, 1, 1),
            uuid=UUID("f1f7e2a3-0000-0000-0000-000000000001"),
            timestamp=1577836800,
        )
        yield events_repository.create_event(db=db, event=event_create)

    # ---- GET /events/{event_uuid} ----

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_event_by_uuid(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        response = client.get(
            f"/events/{event_1.uuid}",
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK
        assert data["uuid"] == str(event_1.uuid)

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_event_misp_json(
        self,
        client: TestClient,
        event_1: object,
        attribute_1: object,
        object_1: object,
        object_reference_1: object,
        auth_token: auth.Token,
    ):
        response = client.get(
            f"/events/{event_1.uuid}/misp-json",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_200_OK

        data = response.json()

        # MISP's own event API nests under "Event" and capitalizes the
        # collections - the shape pivotick-graph-transformer detects on.
        assert set(data) == {"Event"}
        event = data["Event"]
        assert event["uuid"] == str(event_1.uuid)
        # Other tests in this class mutate the class-scoped event, so only its
        # identity is pinned here - membership, not equality, throughout.
        assert event["info"]

        # Full pull: the graph needs the whole event, not just its header.
        assert str(attribute_1.uuid) in [attr["uuid"] for attr in event["Attribute"]]

        objects_by_uuid = {obj["uuid"]: obj for obj in event["Object"]}
        assert str(object_1.uuid) in objects_by_uuid
        # MISP hyphenates this one key; the importer reads it by that name.
        assert "meta-category" in objects_by_uuid[str(object_1.uuid)]

        # References live in their own index and have to be joined back onto
        # the object they point from - without that the graph draws every
        # object unrelated to every other.
        references = objects_by_uuid[str(object_1.uuid)]["ObjectReference"]
        assert [
            (ref["referenced_uuid"], ref["relationship_type"], ref["referenced_type"])
            for ref in references
        ] == [(str(attribute_1.uuid), "mentions", "0")]

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_event_misp_json_not_found(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/events/00000000-0000-0000-0000-000000000000/misp-json",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.parametrize("scopes", [[]])
    def test_get_event_misp_json_unauthorized(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        response = client.get(
            f"/events/{event_1.uuid}/misp-json",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_event_not_found(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/events/00000000-0000-0000-0000-000000000000",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.json()["detail"] == "Event not found"

    # ---- GET /events/ with filters ----

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_events_filter_by_info(
        self,
        client: TestClient,
        event_for_filter: object,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/events/",
            params={"info": "stable filter"},
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()["items"]

        assert response.status_code == status.HTTP_200_OK
        assert len(data) == 1
        assert data[0]["uuid"] == str(event_for_filter.uuid)

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_events_filter_by_info_no_results(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/events/",
            params={"info": "xyzzy_nonexistent_event_string_99999"},
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()["items"]

        assert response.status_code == status.HTTP_200_OK
        assert len(data) == 0

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_events_filter_by_uuid(
        self,
        client: TestClient,
        event_for_filter: object,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/events/",
            params={"uuid": str(event_for_filter.uuid)},
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()["items"]

        assert response.status_code == status.HTTP_200_OK
        assert len(data) == 1
        assert data[0]["uuid"] == str(event_for_filter.uuid)

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_events_filter_by_deleted_true(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        # event_1 was soft-deleted by test_delete_event
        response = client.get(
            "/events/",
            params={"deleted": True},
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()["items"]

        assert response.status_code == status.HTTP_200_OK
        assert any(item["uuid"] == str(event_1.uuid) for item in data)

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_events_filter_by_deleted_false(
        self,
        client: TestClient,
        event_1: object,
        event_for_filter: object,
        auth_token: auth.Token,
    ):
        # event_1 was soft-deleted; event_for_filter was not
        response = client.get(
            "/events/",
            params={"deleted": False},
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()["items"]

        assert response.status_code == status.HTTP_200_OK
        uuids = [item["uuid"] for item in data]
        assert str(event_1.uuid) not in uuids
        assert str(event_for_filter.uuid) in uuids

    # ---- DELETE /events/{event_id} force ----

    @pytest.mark.parametrize("scopes", [["events:delete"]])
    def test_delete_event_force(
        self,
        client: TestClient,
        event_2: object,
        db: Session,
        auth_token: auth.Token,
    ):
        response = client.delete(
            f"/events/{event_2.uuid}",
            params={"force": True},
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT

        from app.services.opensearch import get_opensearch_client

        os_client = get_opensearch_client()
        response_os = os_client.search(
            index="misp-events",
            body={"query": {"term": {"uuid.keyword": str(event_2.uuid)}}},
        )
        assert response_os["hits"]["total"]["value"] == 0

    # ---- Tag/untag 404 cases ----

    @pytest.mark.parametrize("scopes", [["events:update"]])
    def test_tag_event_event_not_found(
        self,
        client: TestClient,
        tlp_white_tag: tag_models.Tag,
        auth_token: auth.Token,
    ):
        response = client.post(
            f"/events/00000000-0000-0000-0000-000000000000/tag/{tlp_white_tag.name}",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.json()["detail"] == "Event not found"

    @pytest.mark.parametrize("scopes", [["events:update"]])
    def test_untag_event_event_not_found(
        self,
        client: TestClient,
        tlp_white_tag: tag_models.Tag,
        auth_token: auth.Token,
    ):
        response = client.delete(
            f"/events/00000000-0000-0000-0000-000000000000/tag/{tlp_white_tag.name}",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.json()["detail"] == "Event not found"

    # ---- POST /events/{uuid}/publish ----

    @pytest.mark.parametrize("scopes", [["events:publish"]])
    def test_publish_event(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        # event_1 has published=False after test_update_event
        response = client.post(
            f"/events/{event_1.uuid}/publish",
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK
        assert str(event_1.uuid) in data["message"]

    @pytest.mark.parametrize("scopes", [["events:publish"]])
    def test_publish_event_not_found(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.post(
            "/events/00000000-0000-0000-0000-000000000000/publish",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.json()["detail"] == "Event not found"

    # ---- POST /events/{uuid}/unpublish ----

    @pytest.mark.parametrize("scopes", [["events:publish"]])
    def test_unpublish_event(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        # event_1 was published by test_publish_event
        response = client.post(
            f"/events/{event_1.uuid}/unpublish",
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK
        assert str(event_1.uuid) in data["message"]

    @pytest.mark.parametrize("scopes", [["events:publish"]])
    def test_unpublish_event_not_found(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.post(
            "/events/00000000-0000-0000-0000-000000000000/unpublish",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.json()["detail"] == "Event not found"

    # ---- POST /events/{uuid}/toggle-correlation ----

    @pytest.mark.parametrize("scopes", [["events:update"]])
    def test_toggle_correlation(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        response = client.post(
            f"/events/{event_1.uuid}/toggle-correlation",
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK
        assert "disable_correlation" in data["message"]

    @pytest.mark.parametrize("scopes", [["events:update"]])
    def test_toggle_correlation_not_found(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.post(
            "/events/00000000-0000-0000-0000-000000000000/toggle-correlation",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.json()["detail"] == "Event not found"

    # ---- POST /events/{uuid}/import ----

    @pytest.mark.parametrize("scopes", [["events:import"]])
    def test_import_data(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        response = client.post(
            f"/events/{event_1.uuid}/import",
            json={
                "attributes": [
                    {
                        "type": "ip-dst",
                        "value": "192.168.1.100",
                        "category": "Network activity",
                    },
                    {
                        "type": "domain",
                        "value": "example-import.com",
                        "category": "Network activity",
                    },
                ]
            },
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_202_ACCEPTED
        assert data["imported_attributes"] == 2
        assert data["total_attributes"] == 2
        assert data["failed_attributes"] == 0
        assert data["event_uuid"] == str(event_1.uuid)

    @pytest.mark.parametrize("scopes", [["events:import"]])
    def test_import_data_not_found(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.post(
            "/events/00000000-0000-0000-0000-000000000000/import",
            json={"attributes": []},
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.json()["detail"] == "Event not found"

    # ---- POST /events/force-index ----

    @pytest.mark.parametrize("scopes", [["events:update"]])
    def test_force_index_by_uuid(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        response = client.post(
            "/events/force-index",
            params={"uuid": str(event_1.uuid)},
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_202_ACCEPTED
        assert str(event_1.uuid) in data["message"]

    @pytest.mark.parametrize("scopes", [["events:update"]])
    def test_force_index_all_events(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        response = client.post(
            "/events/force-index",
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_202_ACCEPTED
        assert "all events" in data["message"]

    # ---- GET /events/{uuid}/attachments ----

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_event_attachments(
        self,
        client: TestClient,
        event_1: object,
        auth_token: auth.Token,
    ):
        response = client.get(
            f"/events/{event_1.uuid}/attachments",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_200_OK
        assert "items" in response.json()

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_event_attachments_not_found(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/events/00000000-0000-0000-0000-000000000000/attachments",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.json()["detail"] == "Event not found"

    # ---- GET /events/histogram ----

    # ---- GET /events/retention/preview ----

    @pytest.mark.parametrize("scopes", [["settings:read"]])
    def test_retention_preview(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        mock_os = MagicMock()
        mock_os.count.return_value = {"count": 42}
        with patch(OPENSEARCH_PATCH, return_value=mock_os):
            response = client.get(
                "/events/retention/preview",
                params={"period_days": 1},
                headers={"Authorization": "Bearer " + auth_token},
            )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK
        assert data["count"] == 42
        assert data["period_days"] == 1

    @pytest.mark.parametrize("scopes", [[]])
    def test_retention_preview_unauthorized(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/events/retention/preview",
            params={"period_days": 1},
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    # ---- GET /events/retention/status ----

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_retention_status(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/events/retention/status",
            headers={"Authorization": "Bearer " + auth_token},
        )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK
        assert data["enabled"] is False
        assert data["period_days"] == 365
        assert data["warning_days"] == 30
        assert data["exempt_tags"] == ["retention:exempt"]

    @pytest.mark.parametrize("scopes", [[]])
    def test_retention_status_unauthorized(
        self,
        client: TestClient,
        auth_token: auth.Token,
    ):
        response = client.get(
            "/events/retention/status",
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    # ---- GET /events/histogram ----

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_events_histogram(self, client: TestClient, auth_token: auth.Token):
        mock_os = make_opensearch_mock(MOCK_HISTOGRAM_RESPONSE)
        with patch(OPENSEARCH_PATCH, return_value=mock_os):
            response = client.get(
                "/events/histogram",
                params={"query": ""},
                headers={"Authorization": "Bearer " + auth_token},
            )
        data = response.json()

        assert response.status_code == status.HTTP_200_OK
        assert "buckets" in data
        assert len(data["buckets"]) == 2
        assert data["buckets"][0]["doc_count"] == 5
        assert data["buckets"][1]["doc_count"] == 2

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_events_histogram_with_query(
        self, client: TestClient, auth_token: auth.Token
    ):
        mock_os = MagicMock()
        mock_os.search.side_effect = [
            MOCK_ATTRIBUTE_MATCH_RESPONSE,
            MOCK_HISTOGRAM_RESPONSE,
        ]
        with patch(OPENSEARCH_PATCH, return_value=mock_os):
            response = client.get(
                "/events/histogram",
                params={"query": "malware", "interval": "1d"},
                headers={"Authorization": "Bearer " + auth_token},
            )

        assert response.status_code == status.HTTP_200_OK
        # The attributes are searched first, for the events that hold a match.
        attributes_call, events_call = mock_os.search.call_args_list
        assert attributes_call.kwargs["index"] == "misp-attributes"
        assert events_call.kwargs["index"] == "misp-events"
        call_body = events_call.kwargs["body"]
        assert (
            call_body["aggs"]["events_over_time"]["date_histogram"]["calendar_interval"]
            == "1d"
        )
        should = call_body["query"]["bool"]["should"]
        assert should[0]["query_string"]["query"] == "malware"
        assert should[1]["constant_score"]["filter"]["terms"]["uuid.keyword"] == [
            "e-1"
        ]

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_events_histogram_without_attribute_match(
        self, client: TestClient, auth_token: auth.Token
    ):
        mock_os = make_opensearch_mock(MOCK_HISTOGRAM_RESPONSE)
        with patch(OPENSEARCH_PATCH, return_value=mock_os):
            response = client.get(
                "/events/histogram",
                params={"query": "malware", "match_attributes": False},
                headers={"Authorization": "Bearer " + auth_token},
            )

        assert response.status_code == status.HTTP_200_OK
        mock_os.search.assert_called_once()
        call_body = mock_os.search.call_args.kwargs["body"]
        assert call_body["query"]["bool"]["must"]["query_string"]["query"] == "malware"

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_get_events_histogram_invalid_interval(
        self, client: TestClient, auth_token: auth.Token
    ):
        response = client.get(
            "/events/histogram",
            params={"query": "", "interval": "invalid"},
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    @pytest.mark.parametrize("scopes", [[]])
    def test_get_events_histogram_unauthorized(
        self, client: TestClient, auth_token: auth.Token
    ):
        response = client.get(
            "/events/histogram",
            params={"query": ""},
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED


class TestDeleteEventContents(ApiTester):
    """A deleted event takes its attributes and objects with it."""

    @pytest.mark.parametrize("scopes", [["events:delete"]])
    def test_delete_event_marks_contents_deleted(
        self,
        client: TestClient,
        event_1: object,
        attribute_1: object,
        object_1: object,
        auth_token: auth.Token,
    ):
        from app.repositories import indicators as indicators_repository
        from app.services.opensearch import get_opensearch_client
        from app.services.redis import get_redis_client

        response = client.delete(
            f"/events/{event_1.uuid}",
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_204_NO_CONTENT

        os_client = get_opensearch_client()
        for index, uuid in (
            ("misp-attributes", attribute_1.uuid),
            ("misp-objects", object_1.uuid),
        ):
            # Searches and exports filter on the document's own flag.
            doc = os_client.get(index=index, id=str(uuid))["_source"]
            assert doc["deleted"] is True, index

        # Queued for the next indicators sync.
        assert get_redis_client().sismember(
            indicators_repository.DIRTY_EVENTS_KEY, str(event_1.uuid)
        )


class TestSearchEventsByAttributes(ApiTester):
    """
    Searching events also finds the events that hold a matching attribute
    (#456), and says why each one matched.
    """

    IP = "185.220.101.42"

    @pytest.fixture(scope="class")
    def dataset(
        self,
        db: Session,
        organisation_1: organisation_models.Organisation,
        user_1: user_models.User,
    ):
        from datetime import datetime
        from uuid import UUID

        from app.repositories import attributes as attributes_repository
        from app.repositories import events as events_repository
        from app.schemas import attribute as attribute_schemas
        from app.schemas import event as event_schemas
        from app.services.opensearch import get_opensearch_client

        def event(uuid, info):
            return events_repository.create_event(
                db=db,
                event=event_schemas.EventCreate(
                    info=info,
                    user_id=user_1.id,
                    orgc_id=1,
                    org_id=organisation_1.id,
                    date=datetime(2020, 1, 1),
                    uuid=UUID(uuid),
                    timestamp=1577836800,
                ),
            )

        def attribute(event_uuid, value, type="ip-dst", deleted=False):
            attributes_repository.create_attribute(
                db,
                attribute_schemas.AttributeCreate(
                    category="Network activity",
                    type=type,
                    value=value,
                    event_uuid=event_uuid,
                    deleted=deleted,
                    to_ids=False,
                    disable_correlation=False,
                ),
            )

        events = {
            "one_ip": event("0a560000-0000-4000-8000-000000000001", "first report"),
            "two_ips": event("0a560000-0000-4000-8000-000000000002", "second report"),
            "title_only": event(
                "0a560000-0000-4000-8000-000000000003", "nightjar operation"
            ),
            "both": event(
                "0a560000-0000-4000-8000-000000000004", "kestrelwing report"
            ),
            "deleted_attribute": event(
                "0a560000-0000-4000-8000-000000000005", "third report"
            ),
            "deleted_event": event(
                "0a560000-0000-4000-8000-000000000006", "fourth report"
            ),
        }
        attribute(events["one_ip"].uuid, self.IP)
        attribute(events["two_ips"].uuid, self.IP)
        attribute(events["two_ips"].uuid, self.IP, type="ip-src")
        attribute(events["both"].uuid, "kestrelwing", type="text")
        attribute(events["deleted_attribute"].uuid, self.IP, deleted=True)
        attribute(events["deleted_event"].uuid, self.IP)

        os_client = get_opensearch_client()
        os_client.update(
            index="misp-events",
            id=str(events["deleted_event"].uuid),
            body={"doc": {"deleted": True}},
        )
        os_client.indices.refresh(index="misp-events,misp-attributes")
        yield {name: str(e.uuid) for name, e in events.items()}

    def search(self, client, auth_token, **params):
        response = client.get(
            "/events/search",
            params={"size": 100, **params},
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        data = response.json()
        return data, {hit["_source"]["uuid"]: hit for hit in data["results"]}

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_value_only_in_attributes(self, client, auth_token, dataset):
        data, hits = self.search(client, auth_token, query=self.IP)

        # Neither the event whose only match is deleted, nor the deleted event.
        assert set(hits) == {dataset["one_ip"], dataset["two_ips"]}
        assert data["total"] == 2
        assert data["attribute_match"]["enabled"] is True
        assert data["attribute_match"]["capped"] is False

        two = hits[dataset["two_ips"]]["match"]
        assert two["event_fields"] is False
        assert two["attribute_count"] == 2
        assert {a["value"] for a in two["attribute_values"]} == {self.IP}
        assert hits[dataset["one_ip"]]["match"]["attribute_count"] == 1

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_more_matching_attributes_rank_higher(self, client, auth_token, dataset):
        data, _ = self.search(client, auth_token, query=self.IP, sort_by="_score")

        assert [hit["_source"]["uuid"] for hit in data["results"]] == [
            dataset["two_ips"],
            dataset["one_ip"],
        ]

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_term_only_in_event_title(self, client, auth_token, dataset):
        _, hits = self.search(client, auth_token, query="nightjar")

        assert set(hits) == {dataset["title_only"]}
        assert hits[dataset["title_only"]]["match"] == {
            "event_fields": True,
            "attribute_count": 0,
            "attribute_values": [],
        }

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_term_in_title_and_attributes(self, client, auth_token, dataset):
        _, hits = self.search(client, auth_token, query="kestrelwing")

        assert set(hits) == {dataset["both"]}
        match = hits[dataset["both"]]["match"]
        assert match["event_fields"] is True
        assert match["attribute_count"] == 1
        assert match["attribute_values"] == [{"value": "kestrelwing", "type": "text"}]

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_include_deleted(self, client, auth_token, dataset):
        _, hits = self.search(client, auth_token, query=self.IP, include_deleted=True)

        assert set(hits) == {
            dataset["one_ip"],
            dataset["two_ips"],
            dataset["deleted_attribute"],
            dataset["deleted_event"],
        }

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_opt_out_searches_event_fields_only(self, client, auth_token, dataset):
        data, hits = self.search(
            client, auth_token, query=self.IP, match_attributes=False
        )

        assert hits == {}
        assert data["attribute_match"]["enabled"] is False
        _, hits = self.search(
            client, auth_token, query="nightjar", match_attributes=False
        )
        assert set(hits) == {dataset["title_only"]}
        assert "match" not in hits[dataset["title_only"]]

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_broad_query_is_capped(self, client, auth_token, dataset):
        from app.repositories import events as events_repository

        with patch.object(events_repository, "ATTRIBUTE_MATCH_EVENT_CAP", 1):
            data, hits = self.search(client, auth_token, query=self.IP)

        # Only the event with the most matching attributes is brought in.
        assert set(hits) == {dataset["two_ips"]}
        assert data["attribute_match"] == {
            "enabled": True,
            "events": 1,
            "capped": True,
            "cap": 1,
        }

    @pytest.mark.parametrize("scopes", [["events:read"]])
    def test_histogram_agrees_with_list(self, client, auth_token, dataset):
        response = client.get(
            "/events/histogram",
            params={"query": self.IP, "interval": "1M"},
            headers={"Authorization": "Bearer " + auth_token},
        )

        assert response.status_code == status.HTTP_200_OK
        assert sum(b["doc_count"] for b in response.json()["buckets"]) == 2
