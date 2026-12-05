"""One exception -> HTTP status map for lesson media and caption endpoints.

The two endpoints answer with the same domain errors (course/lesson missing,
forbidden, conflict). Keeping the map here stops them from drifting apart when
a new conflict is added.
"""

from app.services.course_service import CourseForbidden, CourseNotFound
from app.services.storage import StorageConflict, StorageError, StorageForbidden, StorageNotFound


def lesson_error_status(
    e: Exception, *, conflicts: tuple[type[Exception], ...] = (StorageConflict,)
) -> int:
    if isinstance(e, (StorageNotFound, CourseNotFound)):
        return 404
    if isinstance(e, (StorageForbidden, CourseForbidden)):
        return 403
    if isinstance(e, conflicts):
        return 409
    if isinstance(e, StorageError):
        return 400
    return 400
