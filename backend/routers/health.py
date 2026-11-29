from fastapi import APIRouter

from ..schemas import Health

router = APIRouter(prefix="/api")


@router.get("/health")
def health() -> Health:
    return Health()
