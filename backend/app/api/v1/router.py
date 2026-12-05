from fastapi import APIRouter

from app.api.v1.endpoints import (
    admin_llm_keys,
    attachments,
    attempts,
    auth,
    courses,
    dashboard,
    enrollments,
    exams,
    grading,
    invites,
    lesson_captions,
    lesson_media,
    lessons,
)

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(admin_llm_keys.router)
api_router.include_router(invites.router)
api_router.include_router(dashboard.router)
api_router.include_router(courses.router)
api_router.include_router(lessons.router)
api_router.include_router(lesson_media.router)
api_router.include_router(lesson_captions.router)
api_router.include_router(attachments.router)
api_router.include_router(enrollments.router)
api_router.include_router(exams.router)
api_router.include_router(attempts.router)
api_router.include_router(grading.router)
