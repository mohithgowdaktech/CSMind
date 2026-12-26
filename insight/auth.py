"""Cognito ID tokens in AWS, and a local role switcher for development."""
import hashlib
import os

from fastapi import HTTPException, Request

from insight import access, config


def developer(request):
    """Local only. The role comes from a header, so this must never run in AWS."""
    role = request.headers.get("x-demo-role", "executive")
    return access.principal(f"local-{role}", [role])


def cognito(request):
    import jwt
    from app.jobs import key_set      # the cached JWKS client the research API already uses
    pool, audience = os.getenv("COGNITO_USER_POOL_ID"), os.getenv("COGNITO_CLIENT_ID")
    if not pool or not audience:
        raise HTTPException(503, "Sign-in is not configured")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "Sign in first")
    issuer = f"https://cognito-idp.{os.getenv('AWS_REGION', 'ap-southeast-2')}.amazonaws.com/{pool}"
    try:
        key = key_set(issuer).get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=audience, issuer=issuer,
                            options={"require": ["sub", "exp", "token_use"]})
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "Invalid or expired token") from exc
    if claims["token_use"] != "id":
        raise HTTPException(401, "An ID token is required")
    # Groups are set by administrators. A user attribute could be edited by the user.
    return access.principal(hashlib.sha256(claims["sub"].encode()).hexdigest()[:24], claims.get("cognito:groups", []))


def current(request: Request) -> access.Principal:
    local = os.getenv("INSIGHT_AUTH") == "dev"
    if local and config.on_lambda():
        raise HTTPException(503, "Development sign-in is not allowed here")
    try:
        return developer(request) if local else cognito(request)
    except access.Denied as exc:
        raise HTTPException(403, str(exc)) from exc
