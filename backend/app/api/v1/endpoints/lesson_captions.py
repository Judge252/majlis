from fastapi import APIRouter, HTTPException, Response

from app.api.dependencies import CaptionsCacheDep, CurrentUserDep, DbDep
from app.api.v1.endpoints._errors import lesson_error_status
from app.schemas.captions import CaptionsEditIn, CaptionsOut
from app.services import captions as captions_service
from app.services.captions import CaptionsError, CaptionsNotReady
from app.services.course_service import CourseForbidden, CourseNotFound
from app.services.storage import StorageConflict, StorageError

router = APIRouter(tags=["lesson-captions"])


@router.get("/lessons/{lesson_id}/captions", response_model=CaptionsOut)
async def get_captions(
    db: DbDep, user: CurrentUserDep, cache: CaptionsCacheDep, lesson_id: str
) -> CaptionsOut:
    try:
        return await captions_service.get_captions_json(db, user, lesson_id, cache)
    except (CaptionsError, StorageError, CourseNotFound, CourseForbidden) as e:
        raise HTTPException(
            status_code=lesson_error_status(e, conflicts=(StorageConflict, CaptionsNotReady)),
            detail=e.message,
        ) from None


@router.get("/lessons/{lesson_id}/captions.vtt")
async def get_captions_vtt(
    db: DbDep, user: CurrentUserDep, cache: CaptionsCacheDep, lesson_id: str
) -> Response:
    try:
        vtt = await captions_service.get_captions_vtt(db, user, lesson_id, cache)
    except (CaptionsError, StorageError, CourseNotFound, CourseForbidden) as e:
        raise HTTPException(
            status_code=lesson_error_status(e, conflicts=(StorageConflict, CaptionsNotReady)),
            detail=e.message,
        ) from None
    return Response(content=vtt, media_type="text/vtt")


@router.put("/lessons/{lesson_id}/captions", response_model=CaptionsOut)
async def edit_captions(
    db: DbDep,
    user: CurrentUserDep,
    cache: CaptionsCacheDep,
    lesson_id: str,
    data: CaptionsEditIn,
) -> CaptionsOut:
    try:
        return await captions_service.edit_captions(
            db, user, lesson_id, data.segments, cache
        )
    except (CaptionsError, StorageError, CourseNotFound, CourseForbidden) as e:
        raise HTTPException(
            status_code=lesson_error_status(e, conflicts=(StorageConflict, CaptionsNotReady)),
            detail=e.message,
        ) from None
