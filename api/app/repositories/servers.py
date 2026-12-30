import os
import logging
from types import SimpleNamespace
from typing import Union

from app.models import server as server_models
from app.models import user as user_models
from app.models.event import DistributionLevel
from app.schemas import event as event_schemas
from app.repositories import sync as sync_repository
from app.repositories import events as events_repository
from app.repositories import sharing_groups as sharing_groups_repository
from app.schemas import server as server_schemas
from app.schemas.secret_mask import SECRET_MASK
from app.services import ingest_runs, outbound
from app.settings import Settings
from fastapi import HTTPException, status
from pymisp import (
    MISPAttribute,
    MISPEvent,
    MISPObject,
    MISPSharingGroup,
    PyMISP,
)
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.worker import tasks

logger = logging.getLogger(__name__)

# (connect, read) seconds for requests to a remote MISP server.
REMOTE_MISP_TIMEOUT = (10, 300)


def get_servers(db: Session, skip: int = 0, limit: int = 100):
    return db.scalars(select(server_models.Server).offset(skip).limit(limit)).all()


def get_server_by_id(db: Session, server_id: int):
    return db.scalars(
        select(server_models.Server)
        .where(server_models.Server.id == server_id)
        .limit(1)
    ).first()


# Everything that decides who can read the authkey in transit: where it goes,
# and whether that host's certificate is verified.
AUTHKEY_BINDING_FIELDS = ("url", "self_signed")


def _keep_stored_authkey(db_server: server_models.Server, server_patch: dict) -> None:
    """Keep the stored authkey when the client sent it back masked, or not at all.

    Only while the connection settings stay the same: otherwise anyone allowed
    to edit a server could point it at their own host and receive the key.
    """
    if server_patch.get("authkey") not in (None, "", SECRET_MASK):
        return
    server_patch.pop("authkey", None)
    if any(
        field in server_patch and server_patch[field] != getattr(db_server, field)
        for field in AUTHKEY_BINDING_FIELDS
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="the connection settings changed: re-enter authkey to keep using it",
        )


def create_server(db: Session, server: server_schemas.ServerCreate):
    if server.authkey == SECRET_MASK:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="authkey is masked: enter its value",
        )
    db_server = server_models.Server(
        name=server.name,
        url=server.url,
        authkey=server.authkey,
        org_id=server.org_id,
        push=server.push,
        pull=server.pull,
        push_sightings=server.push_sightings,
        push_galaxy_clusters=server.push_galaxy_clusters,
        pull_galaxy_clusters=server.pull_galaxy_clusters,
        last_pulled_id=server.last_pulled_id,
        last_pushed_id=server.last_pushed_id,
        organisation=server.organisation,
        remote_org_id=server.remote_org_id,
        publish_without_email=server.publish_without_email,
        unpublish_event=server.unpublish_event,
        self_signed=server.self_signed,
        pull_rules=server.pull_rules,
        push_rules=server.push_rules,
        cert_file=server.cert_file,
        client_cert_file=server.client_cert_file,
        internal=server.internal,
        skip_proxy=server.skip_proxy,
        caching_enabled=server.caching_enabled,
        priority=server.priority,
        score_modifier=server.score_modifier,
        score_cap=server.score_cap,
    )

    db.add(db_server)
    db.commit()
    db.refresh(db_server)

    return db_server


class _GuardedPyMISP(PyMISP):
    """PyMISP whose every request goes through the outbound checks.

    PyMISP takes an adapter for https:// only, and sends its first requests
    (with the server's key) from its constructor. That first request reads
    ``recommended_pymisp_version``: the http:// adapter is mounted there,
    before anything is sent.
    """

    def _guard(self):
        session = self._PyMISP__session
        adapter = session.get_adapter("https://")
        if session.get_adapter("http://") is not adapter:
            session.mount("http://", adapter)

    @property
    def recommended_pymisp_version(self):
        self._guard()
        return super().recommended_pymisp_version


def get_remote_misp_connection(server: server_models.Server):
    verify_cert = not server.self_signed

    try:
        adapter = outbound.GuardedAdapter(outbound.SERVERS)
        # Before PyMISP connects, so a refused URL never gets the key; the
        # adapter checks every request (and redirect hop) after that.
        outbound.check_destination(server.url, outbound.SERVERS, adapter.hosts)
        remote_misp = _GuardedPyMISP(
            url=server.url,
            key=server.authkey,
            ssl=verify_cert,
            timeout=REMOTE_MISP_TIMEOUT,
            https_adapter=adapter,
            http_headers={
                "User-Agent": "misp-workbench/" + os.environ.get("APP_VERSION", "")
            },
        )
        remote_misp._guard()
        remote_misp_version = remote_misp.misp_instance_version
    except Exception as ex:
        raise Exception("Remote MISP instance not reachable: %s" % ex)
    # check sync permissions
    if not remote_misp_version["perm_sync"]:
        raise Exception("Not authorized to sync from remote MISP instance")

    return remote_misp


def pull_server_by_id(
    db: Session,
    server_id: int,
    user: user_models.User,
    technique: str = "full",
):
    """
    see: app/Model/Server.php::pull()
    """

    server = get_server_by_id(db, server_id)
    if server is None:
        raise Exception("Server not found")

    # get remote instance version
    remote_misp = get_remote_misp_connection(server)

    if technique == "pull_relevant_clusters":
        # TODO implement pull_relevant_clusters server pull technique
        raise Exception(
            "Server pull technique `pull_relevant_clusters` not implemented yet."
        )

    if technique == "update":
        # TODO implement update server pull technique
        raise Exception("Server pull technique `update` not implemented yet.")

    if technique == "full":
        return pull_server_by_id_full(db, server, remote_misp, user)

    raise Exception(
        "Unknown server pull technique `%s` not implemented yet." % technique
    )


def pull_server_by_id_full(
    db: Session,
    server: server_schemas.Server,
    remote_misp: PyMISP,
    user: user_models.User,
):

    # get a list of the event_uuids on the server
    event_uuids = get_event_uuids_from_server(server, remote_misp)

    # TODO apply MISP.enableEventBlocklisting / removeBlockedEvents
    # TODO apply MISP.enableOrgBlocklisting / removeBlockedEvents

    # The server's run (see services.ingest_runs) pulls them in batches.
    queued = tasks.start_ingest_drainers(
        "server",
        server.id,
        user.id,
        ingest_runs.add_events("server", server.id, event_uuids),
    )

    logger.info("server pull id=%s %s events queued.", server.id, queued)
    return {
        "result": "success",
        "message": "%s events of server id=%s queued to pull." % (queued, server.id),
    }


def get_event_uuids_from_server(server: server_schemas.Server, remote_misp: PyMISP):
    """
    see: app/Model/Server.php::getEventIndexFromServer()
    """

    # TODO: use restSearch and pagination

    timestamp = server.pull_rules.get("timestamp", None)

    events = remote_misp.search_index(minimal=True, published=True, timestamp=timestamp)
    event_uuids = [event["uuid"] for event in events]

    return event_uuids


def pull_event_by_uuid(
    db: Session,
    event_uuid: str,
    server: server_schemas.Server,
    user: user_models.User,
    settings: Settings,
) -> Union[event_schemas.Event, bool]:
    """
    see: app/Model/Server.php::__pullEvent()
    """

    remote_misp = get_remote_misp_connection(server)

    # fetch event from remote server
    data = {
        "deleted": [0, 1],
        "excludeGalaxy": 1,
        "includeAnalystData": 1,
        "includeEventCorrelations": 0,
        "includeFeedCorrelations": 0,
        "includeWarninglistHits": 0,
        "withAttachments": 1,
    }

    if server.internal:
        data["excludeLocalTags"] = 1

    try:
        response = remote_misp._prepare_request(
            "POST", f"events/view/{event_uuid}", data=data
        )
        event_raw = remote_misp._check_json_response(response)
        event = MISPEvent()
        event.load(event_raw)
    except Exception as ex:
        logger.error(
            "Failed downloading the event {} from remote server {}".format(
                event_uuid, server.id
            ),
            ex,
        )
        return False

    if event is None:
        logger.error(
            "Empty event returned from the event {} from remote server {}".format(
                event_uuid, server.id
            )
        )
        return False

    event = update_pulled_event_before_insert(db, settings, event, server, user)

    if not check_if_event_is_not_empty(event):
        logger.info("Event %s is empty, skipping" % event_uuid)
        return False

    db_event = create_or_update_pulled_event(db, event, server, user)

    if not db_event:
        return False

    # TODO: process cryptographic keys, see app/Model/Event.php::_add()

    # TODO: process sightings, see app/Model/Event.php::_add()

    # TODO: process tag collection, see app/Model/Event.php::_add()

    return db_event


def update_pulled_event_before_insert(
    db: Session,
    settings: Settings,
    event: MISPEvent,
    server: server_schemas.Server,
    user: user_models.User,
):
    """
    see: app/Model/Server.php::__updatePulledEventBeforeInsert()
    see: app/Model/Event.php::_add()
    """

    event.locked = True

    if (
        settings.MISP.host_org_id is None
        or not server.internal
        or settings.MISP.host_org_id != server.org_id
    ):
        # update event distribution level
        event.distribution = downgrade_distribution(event.distribution)

        # remove local tags obtained via pull
        event.tags = [tag for tag in event.tags if not tag.local]

        # process objects
        if event.objects:
            for object in event.objects:
                object = update_pulled_object_before_insert(object)

        # process attributes
        if event.attributes:
            for attribute in event.attributes:
                attribute = update_pulled_attribute_before_insert(attribute)

        # process event reports
        if event.event_reports:
            # TODO handle event reports
            for event_report in event.event_reports:
                downgrade_analyst_data_distribution(event_report)

        # process analyst data (notes, opinions, relationships) attached to
        # the event itself; the attribute and object ones are downgraded by
        # update_pulled_attribute_before_insert / _object_before_insert above
        downgrade_analyst_data_distribution(event)

    # these transformations come from app/Model/Event.php::_add()
    event.org_id = server.org_id

    if event.orgc_id is not None and event.orgc is not None:
        event.orgc_id = event.org_id

    if not user.can_create_pulled_event(event):
        logger.warning(
            "User {} is not authorized to create events in org {}".format(
                user.id, event.org_id
            )
        )

    event.id = None

    if not user.can_publish_event():
        event.published = False

    event.user_id = user.id

    return event


def update_pulled_attribute_before_insert(attribute: MISPAttribute) -> MISPAttribute:
    # TODO: handle MISP.enable_synchronisation_filtering_on_type / attributes pullRules

    attribute.distribution = downgrade_distribution(attribute.distribution)

    if attribute.object_id == "0":
        attribute.object_id = None

    # remove local tags obtained via pull
    attribute.tags = [tag for tag in attribute.tags if not tag.local]

    downgrade_analyst_data_distribution(attribute)

    return attribute


def update_pulled_object_before_insert(object: MISPObject) -> MISPObject:
    # TODO: handle MISP.enable_synchronisation_filtering_on_type / attributes pullRules

    object.distribution = downgrade_distribution(object.distribution)

    downgrade_analyst_data_distribution(object)

    for attribute in object.attributes:
        attribute = update_pulled_attribute_before_insert(attribute)

    return object


def downgrade_analyst_data_distribution(parent) -> None:
    """
    Downgrade the distribution of analyst data pulled from an external server,
    matching what is intended for the event, its attributes and its objects.

    pymisp flattens nested analyst data onto the top level list while keeping
    each item pointed at its real parent, so iterating the three lists reaches
    a whole thread. The recursion is kept for payloads that stay nested.
    """
    for attribute_name in ("notes", "opinions", "relationships"):
        for analyst_data in getattr(parent, attribute_name, None) or []:
            analyst_data.distribution = downgrade_distribution(
                getattr(analyst_data, "distribution", None)
            )
            downgrade_analyst_data_distribution(analyst_data)


# The only two levels a pull downgrades, keyed by the raw integer level.
# All communities, sharing group and inherit are passed through untouched.
# see: app/Model/Server.php::__updatePulledEventBeforeInsert()
_DISTRIBUTION_DOWNGRADE = {
    DistributionLevel.COMMUNITY_ONLY.value: DistributionLevel.ORGANISATION_ONLY.value,
    DistributionLevel.CONNECTED_COMMUNITIES.value: DistributionLevel.COMMUNITY_ONLY.value,
}


def distribution_is(distribution, level: DistributionLevel) -> bool:
    """
    Whether a distribution value is `level`.

    DistributionLevel is an IntEnum, so a member and an int now compare
    equal on their own. This still exists for the strings MISP's JSON
    carries -- "2" never equals 2 -- and to keep None and unreadable values
    from raising.
    """
    if distribution is None or distribution == "":
        return False

    try:
        return int(distribution) == level.value
    except (TypeError, ValueError):
        return False


def downgrade_distribution(distribution) -> int:
    """
    Downgrade a distribution level for data pulled from an external server:
    community only becomes organisation only, connected communities becomes
    community only. Every other level is left alone.

    Returns a plain int rather than a DistributionLevel member, since the
    result is assigned back onto pymisp objects and read out again downstream.

    The level is normalised first: DistributionLevel is an IntEnum, so members
    and ints are interchangeable, but MISP's JSON carries strings ("2"), which
    are not.
    """
    if distribution is None or distribution == "":
        # A missing level is taken as community only and not downgraded
        # further, which is the behaviour this function was written to have.
        return DistributionLevel.COMMUNITY_ONLY.value

    try:
        level = int(distribution)
    except (TypeError, ValueError):
        logger.warning(
            "unexpected distribution %r on pulled data, restricting it to %s",
            distribution,
            DistributionLevel.ORGANISATION_ONLY.name,
        )
        # Malformed input from a remote server: fail closed rather than
        # letting an unreadable level pass through as-is.
        return DistributionLevel.ORGANISATION_ONLY.value

    return _DISTRIBUTION_DOWNGRADE.get(level, level)


def check_if_event_is_not_empty(event: MISPEvent) -> bool:
    """
    see: app/Model/Server.php::__checkIfEventSaveAble()
    """

    def is_live(entity) -> bool:
        return not getattr(entity, "deleted", False)

    if any(attribute for attribute in event.attributes if is_live(attribute)):
        return True

    if any(
        misp_object
        for misp_object in event.objects
        if is_live(misp_object)
        and any(attribute for attribute in misp_object.attributes if is_live(attribute))
    ):
        return True

    if any(
        event_report for event_report in event.event_reports if is_live(event_report)
    ):
        return True

    # Analyst data is content too: an event carrying only a note would
    # otherwise be skipped and the note lost. pymisp flattens nested analyst
    # data onto these lists, so this sees replies as well.
    if any(
        getattr(event, attribute_name, None)
        for attribute_name in ("notes", "opinions", "relationships")
    ):
        return True

    return False


def create_or_update_pulled_event(
    db: Session, event: MISPEvent, server: server_schemas.Server, user: user_models.User
) -> Union[MISPEvent, bool]:
    """
    see: app/Model/Server.php::__checkIfPulledEventExistsAndAddOrUpdate()
    """
    existing_event = events_repository.get_event_by_uuid(db, event_uuid=event.uuid)

    if existing_event is None:
        # create event

        # TODO: handle protected event

        if event.sharing_group_id > 0:
            event.sharing_group_id = create_pulled_event_sharing_group(
                db, event.SharingGroup, server, user
            )
        else:
            event.sharing_group_id = None

        created = events_repository.create_event_from_pulled_event(
            event,
            source=events_repository.event_source("server", server.id, server.name),
        )
        if created:
            sync_repository.create_pulled_event_tags(db, created, event.tags, user)

            sync_repository.create_pulled_event_reports(
                db, created.uuid, event.event_reports, user
            )
            sync_repository.create_pulled_event_objects(
                db, str(created.uuid), event.objects, user
            )
            sync_repository.create_pulled_event_attributes(
                db, str(created.uuid), event.attributes, user
            )
            # after the attributes and objects, so the analyst data captured
            # for them lands once the objects it annotates exist locally
            sync_repository.create_pulled_analyst_data(db, event, created.uuid, user)

            events_repository.sync_event_counts(str(created.uuid))

            logger.info(f"Event {event.uuid} created")
            return created
    else:
        # update event
        if not existing_event.locked and not server.internal:
            logger.warning(
                "Blocked an edit to an event that was created locally. This can happen if a synchronised event that was created on this instance was modified by an administrator on the remote side."
            )
            return False

        # TODO: handle protected event

        # see app/Model/Event::_edit
        # `existing_event` is a Pydantic model with use_enum_values, so its
        # distribution is a plain int
        if distribution_is(
            existing_event.distribution, DistributionLevel.SHARING_GROUP
        ):
            if existing_event.sharing_group is None:
                logger.error(
                    "Event could not be saved: Sharing group chosen as the distribution level, but no sharing group specified. Make sure that the event includes a valid sharing_group_id or change to a different distribution level."
                )
                return False

            sharing_group_id = sharing_groups_repository.capture_sharing_group(
                db, existing_event.sharing_group, user, server
            )

            if sharing_group_id > 0:
                event.sharing_group_id = sharing_group_id
            else:
                event.sharing_group_id = None

        if event.timestamp.timestamp() <= existing_event.timestamp:
            return

        updated = events_repository.update_event_from_pulled_event(
            existing_event,
            event,
            source=events_repository.event_source("server", server.id, server.name),
        )
        if updated:
            sync_repository.create_pulled_event_tags(db, updated, event.tags, user)
            sync_repository.create_pulled_event_reports(
                db, updated.uuid, event.event_reports, user
            )
            sync_repository.update_pulled_event_objects(
                db, str(updated.uuid), event.objects, user
            )
            sync_repository.update_pulled_event_attributes(
                db, str(updated.uuid), event.attributes, user
            )
            sync_repository.create_pulled_analyst_data(db, event, updated.uuid, user)

            events_repository.sync_event_counts(str(updated.uuid))

            # TODO: publish event update to ZMQ
            logger.info("Updated event %s" % event.uuid)
            return updated

    return False


def create_pulled_event_sharing_group(
    db: Session,
    sharing_group: MISPSharingGroup,
    server: server_schemas.Server,
    user: user_models.User,
) -> Union[int, None]:
    """
    see: app/Model/Event.php::__captureObjects()
    """
    sharing_group_id = sharing_groups_repository.capture_sharing_group(
        db, sharing_group, user, server
    )

    if sharing_group_id > 0:
        return sharing_group_id

    return None


def update_server(
    db: Session,
    server_id: int,
    server: server_schemas.ServerUpdate,
) -> server_models.Server:
    # TODO: app/Model/Server.php::beforeValidate() && app/Model/Server.php::$validate
    db_server = get_server_by_id(db, server_id=server_id)

    if db_server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Server not found"
        )

    server_patch = server.model_dump(exclude_unset=True)
    _keep_stored_authkey(db_server, server_patch)
    trust_before = (db_server.score_modifier, db_server.score_cap)
    for key, value in server_patch.items():
        setattr(db_server, key, value)

    db.add(db_server)
    db.commit()
    # A source's trust is part of the score of everything it reports.
    if (db_server.score_modifier, db_server.score_cap) != trust_before:
        from app.repositories import indicators as indicators_repository

        indicators_repository.request_rebuild()
    db.refresh(db_server)

    return db_server


def delete_server(db: Session, server_id: int) -> None:
    db_server = get_server_by_id(db, server_id=server_id)

    if db_server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Server not found"
        )

    db.delete(db_server)
    db.commit()


def test_server_connection(db: Session, server_id: int) -> None:
    db_server = get_server_by_id(db, server_id=server_id)

    if db_server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Server not found"
        )

    # get remote instance version
    try:
        remote_misp = get_remote_misp_connection(db_server)

        return server_schemas.TestServerConnectionResponse(
            status="ok",
            version=remote_misp.version.get("version"),
        )

    except Exception as ex:
        return server_schemas.TestServerConnectionResponse(
            status="error",
            error=ex.detail,
        )


def preview_pull_server(
    request: server_schemas.PreviewPullRequest,
) -> server_schemas.PreviewPullResponse:
    temp_server = SimpleNamespace(
        url=request.url,
        authkey=request.authkey,
        self_signed=request.self_signed,
    )

    try:
        remote_misp = get_remote_misp_connection(temp_server)
    except Exception as ex:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ex))

    pull_rules = request.pull_rules or {}
    timestamp = pull_rules.get("timestamp")
    required_tags = pull_rules.get("tags") or []
    required_orgs = pull_rules.get("orgs") or []

    if isinstance(required_tags, str):
        required_tags = [required_tags]
    if isinstance(required_orgs, str):
        required_orgs = [required_orgs]

    try:
        filtered_events = remote_misp.search_index(
            published=True, timestamp=timestamp, minimal=True
        )
        all_events = remote_misp.search_index(published=True, minimal=True)
    except Exception as ex:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to fetch events from remote server: %s" % ex,
        )

    total = len(all_events)
    filtered = list(filtered_events)

    if required_tags:

        def event_has_tag(event, tag_name):
            for tag_entry in event.get("EventTag", []):
                tag = tag_entry.get("Tag", tag_entry)
                name = tag.get("name", "") if isinstance(tag, dict) else ""
                if name == tag_name:
                    return True
            return False

        filtered = [
            e for e in filtered if any(event_has_tag(e, t) for t in required_tags)
        ]

    if required_orgs:
        filtered = [
            e for e in filtered if e.get("Orgc", {}).get("name", "") in required_orgs
        ]

    total_filtered = len(filtered)

    return server_schemas.PreviewPullResponse(
        total=total,
        total_filtered=total_filtered,
        message="%d of %d events would be pulled" % (total_filtered, total),
    )


def get_remote_events_index(
    db: Session,
    server_id: int,
    limit: int,
    page: int,
    event_info: str = None,
    attribute_value: str = None,
    event_uuid: str = None,
    organisation: str = None,
    tags: str = None,
    threat_level: str = None,
    analysis_level: str = None,
    timestamp_from: str = None,
    timestamp_to: str = None,
):
    db_server = get_server_by_id(db, server_id=server_id)

    if db_server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Server not found"
        )

    try:
        remote_misp = get_remote_misp_connection(db_server)

        timestamp = (
            (timestamp_from, timestamp_to)
            if timestamp_from and timestamp_to
            else timestamp_from or timestamp_to
        )

        return remote_misp.search_index(
            published=True,
            limit=limit,
            page=page,
            attribute=attribute_value or None,
            eventinfo=event_info or None,
            timestamp=timestamp or None,
            eventid=event_uuid or None,
            org=organisation or None,
            tags=tags or None,
            threatlevel=threat_level or None,
            analysis=analysis_level or None,
        )
    except Exception as ex:
        raise HTTPException(
            status_code=500, detail="Remote MISP instance not reachable: %s" % ex
        )


def get_remote_event_attributes(
    db: Session, server_id: int, event_uuid: str, limit: int, page: int
):

    db_server = get_server_by_id(db, server_id=server_id)

    if db_server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Server not found"
        )

    try:
        remote_misp = get_remote_misp_connection(db_server)
    except Exception as ex:
        raise HTTPException(
            status_code=500, detail="Remote MISP instance not reachable: %s" % ex
        )

    return remote_misp.search(
        controller="attributes",
        eventid=event_uuid,
        with_attachments=True,
        deleted=["0"],
        limit=limit,
        page=page,
    )


def get_remote_event_objects(
    db: Session, server_id: int, event_uuid: str, limit: int, page: int
):

    db_server = get_server_by_id(db, server_id=server_id)

    if db_server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Server not found"
        )

    try:
        remote_misp = get_remote_misp_connection(db_server)
    except Exception as ex:
        raise HTTPException(
            status_code=500, detail="Remote MISP instance not reachable: %s" % ex
        )

    return remote_misp.search(
        controller="objects",
        eventid=event_uuid,
        with_attachments=True,
        deleted=["0"],
        limit=limit,
        page=page,
    )


def get_remote_event_reports(db: Session, server_id: int, event_uuid: str):

    db_server = get_server_by_id(db, server_id=server_id)

    if db_server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Server not found"
        )

    try:
        remote_misp = get_remote_misp_connection(db_server)
    except Exception as ex:
        raise HTTPException(
            status_code=500, detail="Remote MISP instance not reachable: %s" % ex
        )

    return remote_misp.get_event_reports(event_uuid)


def push_event_by_uuid(
    db: Session,
    event_uuid: str,
    server: server_schemas.Server,
    user: user_models.User,
    settings: Settings,
) -> dict:

    db_event = events_repository.get_event_by_uuid(db, event_uuid=event_uuid, full=True)
    if db_event is None:
        logger.error(
            "Event {} not found on local instance, cannot push to remote server {}".format(
                event_uuid, server.id
            )
        )
        return {
            "status": 404,
            "message": "Event not found on local instance.",
        }

    if not db_event.published:
        logger.info("Event {} is not published, skipping.".format(event_uuid))
        return {
            "status": 400,
            "message": "Event is not published, skipping.",
        }

    remote_misp = get_remote_misp_connection(server)

    # fetch event from remote server
    data = {
        "deleted": [0, 1],
        "minimal": 1,
    }

    if server.internal:
        data["excludeLocalTags"] = 1

    try:
        response = remote_misp._prepare_request(
            "POST", f"events/view/{event_uuid}", data=data
        )

        if response.status_code == 200:
            event_raw = remote_misp._check_json_response(response)
            remote_event = MISPEvent()
            remote_event.load(event_raw)

        if response.status_code == 404:
            remote_event = None
        elif response.status_code != 200:
            logger.error(
                "Failed fetching the event {} from remote server {}, status code: {}".format(
                    event_uuid, server.id, response.status_code
                )
            )
            return {
                "status": response.status_code,
                "message": "Failed fetching the event.",
                "response": response.json(),
            }

    except Exception as ex:
        logger.exception(
            "Failed downloading the event {} from remote server {}".format(
                event_uuid, server.id
            )
        )
        return {
            "status": 502,
            "message": "Failed downloading the event: %s" % ex,
        }

    # if remote_event and remote_event.timestamp.timestamp() >= db_event.timestamp:
    #     logger.info(
    #         "Local event %s is not newer than remote, skipping push" % event_uuid
    #     )
    #     return {
    #         "status": "info",
    #         "message": "Local event is not newer than remote, skipping push",
    #         "response": response.json(),
    #     }

    try:
        event_json = db_event.to_misp_format()

        if db_event.published and not db_event.attributes and not db_event.objects:
            return {
                "status": 400,
                "message": "Cannot push a published event with no attributes or objects.",
            }

        if remote_event is None:
            response = remote_misp._prepare_request(
                "POST", f"events/add/{event_uuid}", data=event_json
            )
        else:
            response = remote_misp._prepare_request(
                "POST", f"events/edit/{event_uuid}", data=event_json
            )

        if response.status_code == 200:
            return {
                "status": response.status_code,
                "message": "Event pushed successfully.",
            }
        else:
            remote_response = response.json()
            remote_errors = remote_response.get("errors", {})
            remote_message = (
                remote_errors.get("Event")
                or remote_response.get("message")
                or "Failed pushing the event."
            )
            logger.error(
                "Failed pushing the event {} to remote server {}, status code: {}: {}".format(
                    event_uuid, server.id, response.status_code, remote_message
                )
            )
            return {
                "status": response.status_code,
                "message": remote_message,
            }

    except Exception as ex:
        logger.exception(
            "Failed pushing the event {} to remote server {}".format(
                event_uuid, server.id
            )
        )

        return {
            "status": 500,
            "message": "Failed pushing the event due to an internal error.",
        }


def push_server_by_id_full(
    db: Session,
    server: server_schemas.Server,
    user: user_models.User,
):

    # get a list of the event UUIDs eligible to be pushed to the server
    from app.services.opensearch import get_opensearch_client as _get_os_client

    _os = _get_os_client()
    _resp = _os.search(
        index="misp-events",
        body={
            "query": {
                "bool": {
                    "must": [
                        {"term": {"published": True}},
                        {
                            "terms": {
                                "distribution": [
                                    DistributionLevel.CONNECTED_COMMUNITIES.value,
                                    DistributionLevel.ALL_COMMUNITIES.value,
                                ]
                            }
                        },
                    ]
                }
            },
            "_source": ["uuid"],
            "size": 10000,
        },
    )
    event_uuids = [h["_source"]["uuid"] for h in _resp["hits"]["hits"]]

    # push each of the events in different tasks
    for event_uuid in event_uuids:
        tasks.push_event_by_uuid.delay(str(event_uuid), server.id, user.id)

    logger.info("server push id=%s all event fetch tasks enqueued.", server.id)
    return {
        "result": "success",
        "message": "All server id=%s events to push enqueued." % server.id,
    }


def push_server_by_id(
    db: Session,
    server_id: int,
    user: user_models.User,
    technique: str = "full",
):
    server = get_server_by_id(db, server_id)
    if server is None:
        raise Exception("Server not found")

    if technique == "update":
        # TODO implement update server push technique
        raise Exception("Server push technique `update` not implemented yet.")

    if technique == "full":
        return push_server_by_id_full(db, server, user)

    raise Exception(
        "Unknown server push technique `%s` not implemented yet." % technique
    )
