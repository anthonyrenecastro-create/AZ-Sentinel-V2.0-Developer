"""FastAPI auth dependencies for AZ Sentinel multi-tenant auth.

Replaces the single-API-key `require_api_key` with tenant-scoped,
role-aware dependencies.

Usage:
    from gateway.core.auth_v2 import require_viewer, require_operator, require_admin

    @app.get("/v1/telemetry")
    def get_telemetry(ctx: AuthContext = Depends(require_viewer)):
        # ctx.tenant_id is the authenticated tenant — use it for isolation
        ...

Tenant isolation rule: every endpoint MUST scope its data access to
ctx.tenant_id. There is no cross-tenant access by design.
"""

from __future__ import annotations

from fastapi import Depends, Header, HTTPException

from gateway.core.tenants import AuthContext, AuthError, Role, get_tenant_store


def _authenticate(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> AuthContext:
    store = get_tenant_store()
    try:
        return store.authenticate(x_api_key)
    except AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))


def require_viewer(ctx: AuthContext = Depends(_authenticate)) -> AuthContext:
    """Require at least viewer role."""
    store = get_tenant_store()
    try:
        store.require_role(ctx, Role.VIEWER)
    except AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    return ctx


def require_operator(ctx: AuthContext = Depends(_authenticate)) -> AuthContext:
    """Require at least operator role."""
    store = get_tenant_store()
    try:
        store.require_role(ctx, Role.OPERATOR)
    except AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    return ctx


def require_admin(ctx: AuthContext = Depends(_authenticate)) -> AuthContext:
    """Require admin role."""
    store = get_tenant_store()
    try:
        store.require_role(ctx, Role.ADMIN)
    except AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    return ctx
