"""Auth routes. Routers validate, resolve dependencies and call one service method."""

from typing import Annotated, Final

from fastapi import APIRouter, Cookie, Depends, Response, status

from app.core.config import Settings, get_settings
from app.core.deps import AuthServiceDep, CurrentUserDep, SignupServiceDep
from app.schemas.auth import LoginIn, MeOut, SignupIn, SignupOut, TokenOut

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE_NAME: Final = "ei_refresh"
REFRESH_COOKIE_PATH: Final = "/api/v1/auth"


def set_refresh_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=token,
        max_age=settings.refresh_token_ttl_days * 86400,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


def clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


@router.post("/login", response_model=TokenOut)
async def login(
    body: LoginIn,
    response: Response,
    auth: AuthServiceDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenOut:
    result = await auth.login(body.email, body.password)
    set_refresh_cookie(response, result.refresh_token, settings)
    return TokenOut(access_token=result.access_token, expires_in=result.expires_in)


@router.post("/refresh", response_model=TokenOut)
async def refresh(
    response: Response,
    auth: AuthServiceDep,
    settings: Annotated[Settings, Depends(get_settings)],
    refresh_cookie: Annotated[str | None, Cookie(alias=REFRESH_COOKIE_NAME)] = None,
) -> TokenOut:
    result = await auth.refresh(refresh_cookie)
    set_refresh_cookie(response, result.refresh_token, settings)
    return TokenOut(access_token=result.access_token, expires_in=result.expires_in)


@router.get("/me", response_model=MeOut)
async def me(current: CurrentUserDep, auth: AuthServiceDep) -> MeOut:
    return await auth.me(current)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def logout(
    response: Response,
    current: CurrentUserDep,
    auth: AuthServiceDep,
    settings: Annotated[Settings, Depends(get_settings)],
    refresh_cookie: Annotated[str | None, Cookie(alias=REFRESH_COOKIE_NAME)] = None,
) -> None:
    await auth.logout(current.scope, refresh_cookie)
    clear_refresh_cookie(response, settings)


@router.post("/signup", status_code=status.HTTP_201_CREATED, response_model=SignupOut)
async def signup(body: SignupIn, service: SignupServiceDep) -> SignupOut:
    return await service.signup(body.invite_code, body.email, body.password)
