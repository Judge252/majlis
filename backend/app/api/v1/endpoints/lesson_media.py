from fastapi import APIRouter, HTTPException, status

from app.api.dependencies import (
    ConfirmRateLimitDep,
    CurrentUserDep,
    DbDep,
    StorageDep,
    TranscriptionQueueDep,
    UploadUrlRateLimitDep,
)
from app.api.v1.endpoints._errors import lesson_error_status
from app.schemas.lesson_media import ConfirmIn, PlayOut, UploadUrlIn, UploadUrlOut
from app.schemas.lessons import LessonOut, to_lesson_out
from app.services import storage as storage_service
from app.services.course_service import CourseForbidden, CourseNotFound
from app.services.storage import StorageError

router = APIRouter(tags=["lesson-media"])


@router.post(
    "/lessons/{lesson_id}/upload-url",
    status_code=status.HTTP_200_OK,
    response_model=UploadUrlOut,
)
async def get_upload_url(
    db: DbDep,
    user: CurrentUserDep,
    storage: StorageDep,
    _limit: UploadUrlRateLimitDep,
    lesson_id: str,
    data: UploadUrlIn,
) -> UploadUrlOut:
    try:
        out = await storage_service.request_upload_url(
            db, user, lesson_id, data.content_type, data.file_ext, storage
        )
    except (StorageError, CourseNotFound, CourseForbidden) as e:
        raise HTTPException(status_code=lesson_error_status(e), detail=e.message) from None
    return UploadUrlOut(**out)


@router.post("/lessons/{lesson_id}/confirm", response_model=LessonOut)
async def confirm_upload(
    db: DbDep,
    user: CurrentUserDep,
    storage: StorageDep,
    queue: TranscriptionQueueDep,
    _limit: ConfirmRateLimitDep,
    lesson_id: str,
    data: ConfirmIn,
) -> LessonOut:
    try:
        lesson = await storage_service.confirm_upload(
            db, user, lesson_id, data.object_key, storage, queue
        )
    except (StorageError, CourseNotFound, CourseForbidden) as e:
        raise HTTPException(status_code=lesson_error_status(e), detail=e.message) from None
    return to_lesson_out(lesson, can_manage=True)


@router.post("/lessons/{lesson_id}/transcription/retry", response_model=LessonOut)
async def retry_transcription(
    db: DbDep,
    user: CurrentUserDep,
    queue: TranscriptionQueueDep,
    _limit: ConfirmRateLimitDep,
    lesson_id: str,
) -> LessonOut:
    try:
        lesson = await storage_service.retry_transcription(db, user, lesson_id, queue)
    except (StorageError, CourseNotFound, CourseForbidden) as e:
        raise HTTPException(status_code=lesson_error_status(e), detail=e.message) from None
    return to_lesson_out(lesson, can_manage=True)


@router.get("/lessons/{lesson_id}/play", response_model=PlayOut)
async def get_playback_url(
    db: DbDep, user: CurrentUserDep, storage: StorageDep, lesson_id: str
) -> PlayOut:
    try:
        out = await storage_service.get_playback_url(db, user, lesson_id, storage)
    except (StorageError, CourseNotFound, CourseForbidden) as e:
        raise HTTPException(status_code=lesson_error_status(e), detail=e.message) from None
    return PlayOut(**out)
