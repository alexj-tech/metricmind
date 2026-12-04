"""Authentication and role-based access.

Three modes (AUTH_MODE):

  xsuaa  On SAP BTP. The token is issued by the XSUAA service and checked with SAP's
         own library (sap-xssec), using the credentials of the bound XSUAA instance.
         Scopes are defined in xs-security.json: <xsappname>.Read and <xsappname>.Admin.
  local  For tests and local demos. Tokens are signed with a local RSA key and carry
         scopes in the same format as XSUAA, so the role checks are the same code.
  off    No checks (local development only). Every request gets all scopes.

Endpoints declare what they need with Depends(require_scope("Read")).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import Settings, bound_service, get_settings

bearer = HTTPBearer(auto_error=False)
SCOPES = ("Read", "Admin")


@dataclass
class User:
    name: str
    scopes: set[str] = field(default_factory=set)  # local scope names, e.g. {"Read"}

    def has(self, scope: str) -> bool:
        return scope in self.scopes


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def _local_scopes(scope_claim, xsappname: str) -> set[str]:
    """'metricmind.Read' -> 'Read'. Scopes of other apps are ignored."""
    prefix = f"{xsappname}."
    return {s[len(prefix) :] for s in (scope_claim or []) if s.startswith(prefix)}


def _user_from_local_token(token: str, settings: Settings) -> User:
    try:
        claims = jwt.decode(
            token,
            settings.local_jwt_public_key,
            algorithms=["RS256"],
            issuer=settings.local_jwt_issuer,
            audience=settings.xsappname,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise _unauthorized(f"invalid token: {exc}") from exc
    return User(name=claims["sub"], scopes=_local_scopes(claims.get("scope"), settings.xsappname))


def _user_from_xsuaa_token(token: str, settings: Settings) -> User:
    from sap.xssec import create_security_context  # SAP's official token validation library

    credentials = bound_service("xsuaa")
    if not credentials:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail="no XSUAA service is bound")
    try:
        context = create_security_context(token, credentials)
    except Exception as exc:  # noqa: BLE001 - the library raises several exception types
        raise _unauthorized("invalid or expired XSUAA token") from exc
    scopes = {s for s in SCOPES if context.check_local_scope(s)}
    return User(name=context.get_logon_name() or context.get_clientid(), scopes=scopes)


def current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    settings: Settings = Depends(get_settings),
) -> User:
    if settings.auth_mode == "off":
        return User(name="anonymous", scopes=set(SCOPES))
    if creds is None:
        raise _unauthorized("missing bearer token")
    if settings.auth_mode == "local":
        user = _user_from_local_token(creds.credentials, settings)
    elif settings.auth_mode == "xsuaa":
        user = _user_from_xsuaa_token(creds.credentials, settings)
    else:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"unknown AUTH_MODE {settings.auth_mode}")
    request.state.user = user.name  # for the access log
    return user


def require_scope(scope: str):
    def checker(user: User = Depends(current_user)) -> User:
        if not user.has(scope):
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail=f"this endpoint needs the '{scope}' scope")
        return user

    return checker
