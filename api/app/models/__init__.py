from app.models.alert_receiver import AlertReceiver  # noqa
from app.models.api_key import ApiKey  # noqa
from app.models.audit_log import AuditLog  # noqa
from app.models.detection_profile import DetectionProfile  # noqa
from app.models.edl import Edl, EdlToken  # noqa
from app.models.export import Export, ExportDelta, ExportToken  # noqa
from app.models.flowintel import FlowintelCase  # noqa
from app.models.hunt import Hunt  # noqa
from app.models.indicator_review import IndicatorReview  # noqa
from app.models.indicator_tag import IndicatorTag  # noqa
from app.models.lab import LabExecution, LabFolder, LabNotebook  # noqa
from app.models.module import ModuleSettings, UserModuleSettings  # noqa
from app.models.organisation import Organisation  # noqa
from app.models.profile_release import ProfileRelease  # noqa
from app.models.reactor import ReactorRun, ReactorScript  # noqa
from app.models.role import Role  # noqa
from app.models.server import Server  # noqa
from app.models.servo import Servo, ServoRun  # noqa
from app.models.sharing_groups import (  # noqa
    SharingGroup,
    SharingGroupOrganisation,
    SharingGroupServer,
)
from app.models.sink import Sink  # noqa
from app.models.tag import Tag  # noqa
from app.models.taxii import TaxiiCollection, TaxiiObject  # noqa
from app.models.upgrade_job import UpgradeJob  # noqa
from app.models.user import User  # noqa
from app.models.user_setting import UserSetting  # noqa
from app.models.warninglist import Warninglist, WarninglistEntry  # noqa

# fixes: sqlalchemy.exc.InvalidRequestError: When initializing mapper mapped class AAA->bbb, expression 'XXXX' failed to locate a name ('XXXX'). If this is a class name, consider adding this relationship() to the <class 'app.models.bbb.AAAA'> class after both dependent classes have been defined.
