from fastapi import APIRouter

router = APIRouter(
    prefix="/auth",
    tags=["Authentication"],
)


@router.get("/health")
def auth_health():
    return {"status": "auth router working"}

#can check with curl <url> (curl sends GET req to the mentioned url)