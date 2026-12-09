from fastapi import APIRouter

from demetra.library.models import AppInfo
from demetra.services.persistence.status_bus import read_deploy_status
from demetra.services.runtime.version import read_app_version


router = APIRouter(prefix="/api/v1/deploy")


@router.get("/status", response_model=AppInfo)
async def get_deploy_status_endpoint() -> AppInfo:
    """Return the app version and the current worker rollout status.

    The payload is deployment metadata, not user data, so the endpoint is
    public like the chat templates: the badge renders before a user logs in.
    The status is the last snapshot the deployer published, and an unreachable
    broker degrades to an empty status rather than an error.

    Returns:
        AppInfo: The app version and the worker rollout status.
    """
    return AppInfo(version=read_app_version(), deploy=await read_deploy_status())
